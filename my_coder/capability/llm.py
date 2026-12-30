"""能力层：LLM 客户端——OpenAI 兼容流式 + 可脚本化假模型。

LlmError 是结构化的模型失败（code + message），循环的 request_error
钩子按它决定 retry 或放弃——错误策略与循环本体解耦。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx


class LlmError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True)
class LlmRequest:
    provider: str = ''
    model: str = ''
    system: str = ''
    messages: tuple = ()
    tools: tuple = ()
    max_tokens: int | None = None
    thinking: bool | None = None  # None=默认（v4 模型默认开）；False=显式关（标题等短请求别浪费 thinking）


@dataclass(frozen=True)
class ToolCallDelta:
    index: int
    id: str | None = None
    name: str | None = None
    arguments: str = ''


@dataclass(frozen=True)
class StreamChunk:
    """一次流增量：text 增量 / 思维链增量 / 工具调用片段 / 结束原因 / usage。"""
    text: str = ''
    reasoning: str = ''
    tool_calls: tuple[ToolCallDelta, ...] = ()
    finish_reason: str | None = None
    usage: dict | None = None


class OpenAiCompatibleLlm:
    """httpx 直连 /chat/completions 的 SSE 流式客户端（DeepSeek 官方 API 兼容）。"""

    def __init__(self, base_url: str, api_key: str, model: str, provider: str = 'openai-compatible',
                 *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip('/')
        self._api_key = api_key
        self.model = model
        self.provider = provider
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0), transport=transport)

    def _provider_error(self, detail: object, status: int | None = None) -> LlmError:
        """兼容 HTTP 错误与流中途返回的 error 帧。不要把回显的密钥写进日志。"""
        if isinstance(detail, dict):
            # SSE 已经用 HTTP 200 打开，后续限流等状态只能从错误体取得。
            # 外层已有失败状态时以它为准，供应商自定义的字符串错误码不当作 HTTP 状态。
            if status is None:
                for field in ('status', 'status_code', 'code'):
                    value = detail.get(field)
                    if isinstance(value, str) and len(value) == 3 and value.isdecimal():
                        value = int(value)
                    if isinstance(value, int) and 400 <= value <= 599:
                        status = value
                        break
            detail = detail.get('message') or detail.get('code')
        text = str(detail or '模型服务未返回错误详情')
        if self._api_key:
            text = text.replace(self._api_key, '***')
        prefix = f'{status}: ' if status else ''
        return LlmError('HTTP_ERROR', prefix + text[:500], http_status=status)

    async def stream(self, request: LlmRequest, signal=None) -> AsyncIterator[StreamChunk]:
        payload = build_payload(request, self.model)
        try:
            async with self._client.stream(
                'POST',
                f'{self._base_url}/chat/completions',
                headers={'Authorization': f'Bearer {self._api_key}'},
                json=payload,
            ) as response:
                if response.status_code >= 300:
                    body = (await response.aread()).decode(errors='replace')
                    try:
                        parsed = json.loads(body)
                    except ValueError:
                        parsed = None
                    detail = parsed.get('error', parsed) if isinstance(parsed, dict) else body
                    raise self._provider_error(detail, response.status_code)
                calls_by_index: dict[int, tuple[str, str]] = {}
                finish_reason = None
                done = False
                has_text = False
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith('data:'):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == '[DONE]':
                        done = True
                        break
                    try:
                        frame = json.loads(data)
                    except json.JSONDecodeError as error:
                        # 丢掉坏帧可能把半截工具参数拼成另一条合法指令。整次尝试失败更安全。
                        raise LlmError('INVALID_STREAM', '模型返回了无法解析的流式数据。') from error
                    if not isinstance(frame, dict):
                        raise LlmError('INVALID_STREAM', '模型返回的流式数据格式不正确。')
                    if frame.get('error') is not None:
                        raise self._provider_error(frame['error'])
                    choices = frame.get('choices', [])
                    if not isinstance(choices, list):
                        raise LlmError('INVALID_STREAM', '模型返回的 choices 格式不正确。')
                    if not choices:
                        # 有的兼容接口把用量单独放在最后一个空 choices 帧里。
                        # 忽略它会让账本和压缩阈值判断都丢掉这次请求的真实测量。
                        if isinstance(frame.get('usage'), dict) and frame['usage']:
                            yield StreamChunk(usage=frame['usage'])
                        continue
                    if not isinstance(choices[0], dict):
                        raise LlmError('INVALID_STREAM', '模型返回的 choices 格式不正确。')
                    delta = choices[0].get('delta')
                    if delta is None:
                        delta = {}
                    if not isinstance(delta, dict) or (
                        delta.get('content') is not None and not isinstance(delta['content'], str)
                    ):
                        raise LlmError('INVALID_STREAM', '模型返回的增量格式不正确。')
                    text = delta.get('content') or ''
                    calls = tuple(_tool_call_deltas(delta.get('tool_calls'), calls_by_index))
                    reason = choices[0].get('finish_reason')
                    # 先判定终止原因再交给消费者。遇到异常收尾，哪怕已经拼出了完整
                    # JSON 参数，也不能派发此前收到的调用或把未完成的答复当成摘要。
                    if reason == 'content_filter':
                        raise LlmError('CONTENT_FILTER', '模型服务的内容过滤中止了本次回复。')
                    if reason == 'insufficient_system_resource':
                        raise LlmError('INSUFFICIENT_SYSTEM_RESOURCE', '模型服务资源不足，请稍后重试。')
                    if reason not in (None, 'stop', 'tool_calls', 'length'):
                        raise LlmError('INVALID_STREAM', '模型返回了无法识别的结束原因。')
                    if finish_reason is not None and (text or calls or reason is not None):
                        raise LlmError('INVALID_STREAM', '模型在结束后又返回了内容或结束原因。')
                    if reason is not None:
                        finish_reason = reason
                    if text:
                        has_text = True
                    yield StreamChunk(text=text, reasoning=_delta_reasoning(delta), tool_calls=calls,
                                      finish_reason=reason, usage=frame.get('usage'))
                # 部分兼容服务只发 finish_reason 或 [DONE] 其中之一。两者都没有时，
                # 正常 EOF 也可能是代理截断，不能按成功结算，更不能执行已经收到的工具调用。
                if not done and finish_reason is None:
                    raise LlmError('INCOMPLETE_STREAM', '模型连接提前结束，未收到完整回复。')
                if finish_reason == 'length':
                    # 截断可能发生在第一个工具片段，循环会丢弃本次所有待拼接的调用。
                    return
                if finish_reason == 'tool_calls' and not calls_by_index:
                    raise LlmError('INVALID_STREAM', '模型声明了工具调用，但未返回调用内容。')
                if not has_text and not calls_by_index:
                    raise LlmError('EMPTY_RESPONSE', '模型没有返回正文或工具调用。')
                seen: set[str] = set()
                for call_id, name in calls_by_index.values():
                    if not call_id.strip() or not name.strip() or call_id in seen:
                        raise LlmError('INVALID_STREAM', '工具调用缺少标识、名称或使用了重复标识。')
                    seen.add(call_id)
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError) as error:
            # 协议异常可能把整个 Authorization 请求头带进异常正文和异常链。
            raise LlmError('TRANSPORT', f'模型请求失败（{type(error).__name__}）。') from None

    async def aclose(self) -> None:
        await self._client.aclose()


def build_payload(request: LlmRequest, default_model: str) -> dict:
    """纯函数构造 wire payload——OpenAI/DeepSeek 的 tools 需要 function 包装格式。"""
    payload = {
        'model': request.model or default_model,
        'messages': _to_wire_messages(request.system, request.messages),
        'stream': True,
    }
    if request.tools:
        payload['tools'] = [
            {
                'type': 'function',
                'function': {
                    'name': tool['name'],
                    'description': tool['description'],
                    'parameters': tool['parameters'],
                },
            }
            for tool in request.tools
        ]
        payload['tool_choice'] = 'auto'
    if request.max_tokens:
        payload['max_tokens'] = request.max_tokens
    if request.thinking is not None:
        # DeepSeek v4 默认 thinking=enabled：显式关/开都要传 thinking 参数
        payload['thinking'] = {'type': 'enabled' if request.thinking else 'disabled'}
    return payload


def _delta_reasoning(delta: dict) -> str:
    """统一提取各家流式接口里的思维链字段。

    目前兼容三种常见命名：
    - reasoning_content（DeepSeek 等）
    - reasoning（部分 OpenAI 兼容服务）
    - thinking（部分模型/代理使用）
    """
    for key in ('reasoning_content', 'reasoning', 'thinking'):
        value = delta.get(key)
        if isinstance(value, str) and value:
            return value
    return ''


def _tool_call_deltas(fragments, calls_by_index: dict[int, tuple[str, str]]) -> list[ToolCallDelta]:
    if fragments is None:
        return []
    if not isinstance(fragments, list):
        raise LlmError('INVALID_STREAM', '模型返回的工具调用列表格式不正确。')
    out = []
    for fragment in fragments:
        if not isinstance(fragment, dict):
            raise LlmError('INVALID_STREAM', '模型返回的工具调用片段格式不正确。')
        index = fragment.get('index', 0)
        function = fragment.get('function')
        if function is None:
            function = {}
        if type(index) is not int or index < 0 or not isinstance(function, dict):
            raise LlmError('INVALID_STREAM', '模型返回的工具调用参数格式不正确。')
        call_id, name, arguments = fragment.get('id'), function.get('name'), function.get('arguments')
        if any(value is not None and not isinstance(value, str) for value in (call_id, name, arguments)):
            raise LlmError('INVALID_STREAM', '模型返回的工具调用字段格式不正确。')
        # 标识和名称可以分帧出现，但同一编号不应拼接两个不同调用的参数。
        prev_id, prev_name = calls_by_index.get(index, ('', ''))
        if (call_id and prev_id and call_id != prev_id) or (name and prev_name and name != prev_name):
            raise LlmError('INVALID_STREAM', '同一工具调用的标识或名称发生了变化。')
        calls_by_index[index] = (call_id or prev_id, name or prev_name)
        out.append(ToolCallDelta(index=index, id=call_id or prev_id or None, name=name, arguments=arguments or ''))
    return out


def _text_of(message) -> str:
    return ''.join(block.text for block in message.content if block.type == 'text')


def _assistant_to_wire(message) -> dict:
    tool_calls = [block for block in message.content if block.type == 'tool-call']
    if tool_calls:
        return {
            'role': 'assistant',
            'content': None,
            'tool_calls': [
                {'id': block.id, 'type': 'function', 'function': {'name': block.name, 'arguments': block.arguments}}
                for block in tool_calls
            ],
        }
    return {'role': 'assistant', 'content': _text_of(message)}


def _user_to_wire(message) -> list[dict]:
    results = [block for block in message.content if block.type == 'tool-result']
    if results and len(results) == len(message.content):
        return [
            {'role': 'tool', 'tool_call_id': block.tool_call_id, 'content': block.content}
            for block in results
        ]
    return [{'role': 'user', 'content': _text_of(message)}]


def _to_wire_messages(system: str, messages) -> list[dict]:
    wire: list[dict] = []
    if system:
        wire.append({'role': 'system', 'content': system})
    for message in messages:
        if message.role == 'assistant':
            wire.append(_assistant_to_wire(message))
        elif message.role == 'user':
            wire.extend(_user_to_wire(message))
        else:
            wire.append({'role': message.role, 'content': _text_of(message)})
    return wire


class FakeLlm:
    """按脚本逐次应答：每次 stream 调用消费一个脚本步，离线演示架构。"""

    def __init__(self, script: list[dict], provider: str = 'fake', model: str = 'fake-model') -> None:
        self.set_script(script)
        self.provider = provider
        self.model = model

    def set_script(self, script: list[dict]) -> None:
        """由宿主显式换一份脚本。没换时仍然只消费一次，便于测试控制请求次数。"""
        self._script = list(script)

    async def stream(self, request: LlmRequest, signal=None) -> AsyncIterator[StreamChunk]:
        step: dict = self._script.pop(0) if self._script else {'text': '', 'finish_reason': 'stop'}
        if 'error' in step:
            error = step['error']
            raise LlmError(error['code'], error['message'])
        reasoning = step.get('reasoning', '')
        if reasoning:
            mid = len(reasoning) // 2 or 1
            yield StreamChunk(reasoning=reasoning[:mid])
            yield StreamChunk(reasoning=reasoning[mid:])
        text = step.get('text', '')
        if text:
            mid = len(text) // 2 or 1
            yield StreamChunk(text=text[:mid])
            yield StreamChunk(text=text[mid:])
        for index, call in enumerate(step.get('tool_calls', [])):
            yield StreamChunk(tool_calls=(ToolCallDelta(
                index=index,
                id=call['id'],
                name=call['name'],
                arguments=call['arguments'],
            ),))
        yield StreamChunk(finish_reason=step.get('finish_reason', 'stop'))

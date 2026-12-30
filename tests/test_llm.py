"""llm 层：wire 双向翻译 + FakeLlm + 思维链（痕迹，不进模型记忆）。

（2026-09 从单文件 tests/test_demo.py 按关注点拆出：**断言与用例体一字未改**；
唯一差异是 26 处函数内冗余 import 被 ruff 的 F401/F811 删掉——那是拆分暴露出来的旧问题。）
"""
from __future__ import annotations

import json

import httpx
import pytest
from conftest import make_agent

from my_coder.capability.llm import (
    FakeLlm,
    LlmError,
    LlmRequest,
    OpenAiCompatibleLlm,
    _delta_reasoning,
    build_payload,
)
from my_coder.values.messages import (
    TextBlock,
    ToolCallBlock,
    create_assistant_message,
    create_tool_result_message,
    create_user_message,
)


def _client(response: httpx.Response) -> OpenAiCompatibleLlm:
    """走真实流式解析路径，只把网络传输换成可控的响应。"""
    return OpenAiCompatibleLlm('https://local.invalid', 'test-secret', 'test-model',
                               transport=httpx.MockTransport(lambda _: response))


def _frame(delta: dict, reason: object = None) -> str:
    choice = {'delta': delta, 'finish_reason': reason}
    return 'data: ' + json.dumps({'choices': [choice]}) + '\n\n'


@pytest.mark.parametrize('ending', [
    'data: [DONE]\n\n',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
])
async def test_stream_accepts_either_ending_and_keeps_usage(ending):
    llm = _client(httpx.Response(200, text=(
        ': keep-alive\n\ndata: {"choices":[{"delta":{"content":"你好"}}]}\n\n'
        'data: {"choices":[],"usage":{"completion_tokens":2}}\n\n' + ending
    )))
    try:
        chunks = [chunk async for chunk in llm.stream(LlmRequest())]
    finally:
        await llm.aclose()
    assert ''.join(chunk.text for chunk in chunks) == '你好'
    assert chunks[1].usage == {'completion_tokens': 2}


@pytest.mark.parametrize(('body', 'code'), [
    ('data: {"error":{"message":"service unavailable"}}\n\n', 'HTTP_ERROR'),
    ('data: {"choices": [\n\ndata: [DONE]\n\n', 'INVALID_STREAM'),
    ('data: {"choices":[{"delta":{"tool_calls":[null]}}]}\n\n', 'INVALID_STREAM'),
    ('data: [DONE]\n\n', 'EMPTY_RESPONSE'),
    ('data: {"choices":[{"delta":{"content":"半句话"}}]}\n\n', 'INCOMPLETE_STREAM'),
])
async def test_bad_stream_never_reports_success(body, code):
    llm = _client(httpx.Response(200, text=body))
    try:
        with pytest.raises(LlmError) as error:
            _ = [chunk async for chunk in llm.stream(LlmRequest())]
        assert error.value.code == code
    finally:
        await llm.aclose()


@pytest.mark.parametrize(('ending', 'code'), [
    ('', 'INCOMPLETE_STREAM'),
    (_frame({}, 'content_filter'), 'CONTENT_FILTER'),
    (_frame({}, 'insufficient_system_resource'), 'INSUFFICIENT_SYSTEM_RESOURCE'),
    (_frame({}, 'unknown') + 'data: [DONE]\n\n', 'INVALID_STREAM'),
    (_frame({}, True), 'INVALID_STREAM'),
    (_frame({}, 'length') + _frame({}, 'stop'), 'INVALID_STREAM'),
])
async def test_interrupted_tool_call_is_never_dispatched(ending, code):
    """哪怕工具参数刚好是完整 JSON，连接半途结束也没有授权把它当成功请求。"""
    agent, session = make_agent([])
    agent.llm = _client(httpx.Response(200, text=(
        'data: {"choices":[{"delta":{"tool_calls":[{"id":"a","index":0,'
        '"function":{"name":"peek","arguments":"{}"}}]}}]}\n\n' + ending
    )))
    try:
        agent.followup('查看目录')
        await agent.when_idle()
    finally:
        await agent.llm.aclose()
    assert session.events[-1].data['reason'] == 'error'
    assert session.events[-1].data['code'] == code
    assert not any(e.type in ('assistant/message', 'tool/call') for e in session.events)
    assert [e.data['outcome'] for e in session.events if e.type == 'assistant/attempt'] == ['throw']


@pytest.mark.parametrize('calls', [
    [{'index': 0, 'function': {'name': 'peek'}}],
    [{'index': 0, 'id': 'a', 'function': {'name': ' '}}],
    [{'index': 0, 'id': 'a', 'function': {'name': 'peek'}}, {'index': 0, 'id': 'b'}],
    [{'index': 0, 'id': 'a', 'function': {'name': 'peek'}}, {'index': 0, 'function': {'name': 'edit'}}],
    [{'index': n, 'id': 'a', 'function': {'name': 'peek'}} for n in (0, 1)],
])
async def test_missing_or_conflicting_call_identity_rejects_the_whole_batch(calls):
    body = ''.join(_frame({'tool_calls': [call]}) for call in calls) + 'data: [DONE]\n\n'
    llm = _client(httpx.Response(200, text=body))
    try:
        with pytest.raises(LlmError) as error:
            _ = [chunk async for chunk in llm.stream(LlmRequest())]
        assert error.value.code == 'INVALID_STREAM'
    finally:
        await llm.aclose()


@pytest.mark.parametrize('finish', ['data: [DONE]\n\n', _frame({}, 'tool_calls')])
async def test_split_tool_identity_can_arrive_over_several_frames(finish):
    body = (
        _frame({'tool_calls': [{'index': 0, 'id': 'a'}]})
        + _frame({'tool_calls': [{'index': 0, 'function': {'name': 'peek', 'arguments': '{'}}]})
        + _frame({'tool_calls': [{'index': 0, 'function': {'arguments': '}'}}]})
        + finish
    )
    llm = _client(httpx.Response(200, text=body))
    try:
        calls = [call async for chunk in llm.stream(LlmRequest()) for call in chunk.tool_calls]
    finally:
        await llm.aclose()
    assert [call.id for call in calls] == ['a', 'a', 'a']
    assert calls[1].name == 'peek'
    assert ''.join(call.arguments for call in calls) == '{}'


async def test_length_keeps_text_and_usage_without_orphaning_calls_in_the_next_request():
    """模型截断于一批调用的中间。首个调用参数完整也不能执行，下一轮仍能继续。"""
    calls = [
        {'index': 0, 'id': 'a', 'function': {'name': 'peek', 'arguments': '{}'}},
        {'index': 1, 'function': {'arguments': '{'}},
    ]
    bodies = iter([
        _frame({'content': '先查目录', 'tool_calls': calls}, 'length')
        + 'data: {"choices":[],"usage":{"prompt_tokens":21,"completion_tokens":9}}\n\n',
        _frame({'content': '继续回答'}, 'stop'),
    ])
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, text=next(bodies))

    agent, session = make_agent([])
    agent.llm = OpenAiCompatibleLlm('https://local.invalid', 'test-secret', 'test-model',
                                    transport=httpx.MockTransport(respond))
    try:
        agent.followup('开始')
        await agent.when_idle()
        assert session.events[-1].data['reason'] == 'max-tokens'
        assert session.last_prompt_usage() == {'prompt_tokens': 21, 'completion_tokens': 9}
        assert not session.events_of_type('tool/call')
        agent.followup('继续')
        await agent.when_idle()
    finally:
        await agent.llm.aclose()
    assert session.events[-1].data['reason'] == 'completed'
    assert len(sent) == 2
    assert sent[1]['messages'] == [
        {'role': 'user', 'content': '开始'},
        {'role': 'assistant', 'content': '先查目录'},
        {'role': 'user', 'content': '继续'},
    ]


@pytest.mark.parametrize(('http_status', 'field', 'status', 'expected'), [
    (401, 'code', '500', 401),
    (200, 'code', '429', 429),
    (200, 'status', 402, 402),
    (200, 'status_code', 503, 503),
    (200, 'code', 'BAD_REQUEST', None),
])
async def test_provider_status_reaches_web_without_echoing_key(http_status, field, status, expected, caplog):
    from my_coder.web.payload import event_to_payload

    agent, session = make_agent([])
    body = {'error': {'message': 'Invalid key test-secret', field: status}}
    if http_status == 200:
        response = httpx.Response(200, text='data: ' + json.dumps(body) + '\n\n')
    else:
        response = httpx.Response(http_status, json=body)
    agent.llm = _client(response)
    try:
        agent.followup('开始')
        await agent.when_idle()
    finally:
        await agent.llm.aclose()
    assert 'test-secret' not in str(session.events)
    assert 'test-secret' not in caplog.text
    payload = event_to_payload(session.events[-1])
    assert payload['reason'] == 'error'
    assert payload.get('http_status') == expected
    assert payload['code'] == 'HTTP_ERROR'


async def test_transport_header_is_not_logged_in_events_or_traceback(caplog):
    def broken(request):
        raise httpx.LocalProtocolError('Illegal header value ' + request.headers['Authorization'])

    agent, session = make_agent([])
    agent.llm = OpenAiCompatibleLlm('https://local.invalid', 'test-secret', 'test-model',
                                    transport=httpx.MockTransport(broken))
    try:
        agent.followup('测试网络错误')
        await agent.when_idle()
    finally:
        await agent.llm.aclose()
    assert session.events[-1].data['code'] == 'TRANSPORT'
    assert 'LocalProtocolError' in session.events[-1].data['message']
    assert 'test-secret' not in str(session.events)
    assert 'test-secret' not in caplog.text


def test_wire_payload_uses_openai_function_wrapper():
    user = create_user_message([TextBlock(text='hi')])
    assistant = create_assistant_message(
        [ToolCallBlock(id='c1', name='read_file', arguments='{"file_path":"a.txt"}')],
        provider='deepseek', model='deepseek-chat',
    )
    result = create_tool_result_message('c1', 'content', False)
    request = LlmRequest(
        provider='deepseek',
        model='deepseek-chat',
        system='sys',
        messages=(user, assistant, result),
        tools=({'name': 'read_file', 'description': 'd', 'parameters': {'type': 'object'}},),
    )
    payload = build_payload(request, 'fallback')
    assert payload['tools'] == [{
        'type': 'function',
        'function': {'name': 'read_file', 'description': 'd', 'parameters': {'type': 'object'}},
    }]
    assert payload['tool_choice'] == 'auto'
    wire = payload['messages']
    assert wire[0] == {'role': 'system', 'content': 'sys'}
    assert wire[1] == {'role': 'user', 'content': 'hi'}
    assert wire[2]['role'] == 'assistant'
    assert wire[2]['tool_calls'][0]['function']['name'] == 'read_file'
    assert wire[3] == {'role': 'tool', 'tool_call_id': 'c1', 'content': 'content'}


def test_delta_reasoning_unifies_common_fields():
    assert _delta_reasoning({'reasoning_content': 'a'}) == 'a'
    assert _delta_reasoning({'reasoning': 'b'}) == 'b'
    assert _delta_reasoning({'thinking': 'c'}) == 'c'
    assert _delta_reasoning({'content': 'not reasoning'}) == ''
    assert _delta_reasoning({'reasoning': '', 'thinking': 'd'}) == 'd'


@pytest.mark.asyncio
async def test_fake_llm_yields_reasoning():
    llm = FakeLlm([{'reasoning': '先思考', 'text': '再回答', 'finish_reason': 'stop'}])
    chunks = [chunk async for chunk in llm.stream(LlmRequest())]
    assert ''.join(chunk.reasoning for chunk in chunks) == '先思考'
    assert ''.join(chunk.text for chunk in chunks) == '再回答'


@pytest.mark.asyncio
async def test_reasoning_is_trace_only_not_in_model_memory():
    agent, session = make_agent([
        {
            'reasoning': '这是内部思考，不应该进入模型记忆。',
            'text': '这是正式回答。',
            'finish_reason': 'stop',
        },
    ])
    agent.followup('请思考后回答')
    await agent.when_idle()

    types = [e.type for e in session.events]
    # 思维链**全文**仍以痕迹数据留档（`assistant/reasoning`）；但逐帧的
    # `assistant/reasoning/chunk` 不再落日志（issue #51：98.9% 的行是帧，
    # 而内容的完整性由全文事件与 `assistant/message` 保证），只留一条汇总。
    assert 'assistant/reasoning' in types
    assert 'assistant/reasoning/chunk' not in types
    assert 'assistant/stream' in types
    # 思维链事件不是 surface 事件，不会出现在 derive_messages 里
    derived_texts = []
    for message in session.derive_messages():
        for block in message.content:
            if block.type == 'text':
                derived_texts.append(block.text)
    assert '这是内部思考，不应该进入模型记忆。' not in derived_texts
    assert '这是正式回答。' in derived_texts
    # 日志中完整思维链确实被记录下来
    reasoning_events = [e for e in session.events if e.type == 'assistant/reasoning']
    assert reasoning_events and reasoning_events[-1].data['reasoning'] == '这是内部思考，不应该进入模型记忆。'

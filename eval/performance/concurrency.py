"""离线并发压测。通过进程内 ASGI 请求走完整 Web 回合，固定模型等待时间。"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.performance.common import MODEL_PHASES, environment, report, summary
from my_coder.capability.llm import LlmRequest, StreamChunk
from my_coder.state.session import Session
from my_coder.values.messages import TextBlock
from my_coder.web import app, init_web, sessions, titles
from my_coder.web.state import WebState


class _DelayedModel:
    """每个席位只知道自己的身份。带上收到的输入回显，能发现请求或回复被路由到别处。"""

    def __init__(self, sid: str, delay_ms: int, counts: Counter) -> None:
        self.sid = sid
        self.delay_s = delay_ms / 1000
        self.counts = counts
        self.waits: dict[str, tuple[float, float]] = {}

    async def stream(self, request: LlmRequest, signal=None):
        # 运行时状态也可能是末尾的 user 消息，只有实际提交带 rpc_id。
        user = next(m for m in reversed(request.messages) if getattr(m.source, 'rpc_id', ''))
        self.counts['active'] += 1
        self.counts['peak'] = max(self.counts['peak'], self.counts['active'])
        # 定时器与事件循环调度会使实测等待偏离配置值。保留同一请求的两个边界，
        # 后面逐请求扣除实际等待，不能用总耗时的 p95 直接减固定延迟。
        started = time.perf_counter()
        try:
            await asyncio.sleep(self.delay_s)
        finally:
            self.waits[user.source.rpc_id] = (started, time.perf_counter())
            self.counts['active'] -= 1
        yield StreamChunk(text=f'{self.sid}/{user.content[0].text}', finish_reason='stop')


def _outcome(response: httpx.Response, sid: str, token: str) -> str:
    """只有完整终帧、提交身份和内容都正确才算成功；HTTP 200 也可能是失败回合。"""
    if response.status_code != 200:
        return 'failed'
    try:
        frames = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith('data:')]
        ends = [f['reason'] for f in frames if f['type'] == 'turn_end']
        users = [(f['rpc_id'], f['text']) for f in frames if f['type'] == 'user_message']
        answer = ''.join(f['text'] for f in frames if f['type'] == 'chunk')
    except (ValueError, TypeError, KeyError):
        return 'failed'
    if ends != ['completed']:
        return 'failed'
    return 'completed' if users == [(token, token)] and answer == f'{sid}/{token}' else 'isolation_errors'


async def _post(client: httpx.AsyncClient, model: _DelayedModel, index: int) -> tuple[str, dict[str, float]]:
    sid = model.sid
    token = f'{sid}-{index}'
    body = {'sid': sid, 'message': token, 'request_id': token, 'require_existing': True}
    start = time.perf_counter()
    response = await client.post('/chat', json=body)
    end = time.perf_counter()
    outcome = _outcome(response, sid, token)
    wait = model.waits.pop(token, None)
    if outcome != 'completed':
        return outcome, {}
    if wait is None or not start <= wait[0] <= wait[1] <= end:
        raise RuntimeError('成功请求缺少可配对的模型等待时间')
    before = (wait[0] - start) * 1000
    after = (end - wait[1]) * 1000
    return outcome, {
        'total_ms': (end - start) * 1000, 'model_wait_ms': (wait[1] - wait[0]) * 1000,
        'before_model_ms': before, 'after_model_ms': after, 'outside_model_ms': before + after,
    }


def _matches_log(directory: Path, sid: str, iterations: int) -> bool:
    """计时区外重放每一份真实日志，防止 SSE 看似正常、落盘却串会话。"""
    messages = Session.from_path(directory / f'{sid}.jsonl', sid).derive_messages()
    actual = [(m.role, m.content, getattr(m.source, 'rpc_id', '')) for m in messages]
    expected = []
    for index in range(iterations + 1):
        token = f'{sid}-{index}'
        expected.append(('user', (TextBlock(text=token),), token))
        expected.append(('assistant', (TextBlock(text=f'{sid}/{token}'),), ''))
    return actual == expected


async def _level(root: Path, size: int, iterations: int, delay_ms: int) -> dict:
    directory = root / '.sessions'
    host = WebState()
    counts: Counter[str] = Counter()
    ids = [f'seat-{n}' for n in range(size)]
    # 三个入口引用同一宿主。替换引用而不是重置已有宿主，避免测试误清其他席位。
    with (patch('my_coder.web.app.state', host), patch.object(sessions, 'state', host),
          patch.object(titles, 'state', host)):
        init_web(root, sid=ids[0], sessions_dir=directory, fake=True)
        models = []
        for sid in ids:
            seat = sessions.open_session_seat(sid, allow_missing=True)
            assert seat.agent is not None
            model = _DelayedModel(sid, delay_ms, counts)
            seat.agent.llm = model
            models.append(model)
        samples: dict[str, list[float]] = {key: [] for key in ('total_ms', *MODEL_PHASES)}
        elapsed = 0.0
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url='http://local') as client:
            for index in range(iterations + 1):
                start = time.perf_counter()
                batch = await asyncio.gather(*(_post(client, model, index) for model in models))
                if index == 0:
                    if any(status != 'completed' for status, _ in batch):
                        raise RuntimeError(f'{size} 个并发会话预热失败')
                    counts.clear()
                    continue
                elapsed += time.perf_counter() - start
                for status, timings in batch:
                    counts[status] += 1
                    for key, value in timings.items():
                        samples[key].append(value)
        total = size * iterations
        return {
            'total': total, 'completed': counts['completed'], 'completion_rate': counts['completed'] / total,
            'isolation_errors': counts['isolation_errors'], 'failed': counts['failed'],
            'log_mismatches': sum(not _matches_log(directory, sid, iterations) for sid in ids),
            'peak_model_concurrency': counts['peak'], 'turns_per_minute': 60 * counts['completed'] / elapsed,
            **{key: summary(values) for key, values in samples.items()},
        }


async def run_concurrency(iterations: int, delay_ms: int) -> dict:
    if iterations < 1 or delay_ms < 0:
        raise ValueError('采样次数必须为正，模拟延迟不能为负')
    levels = {}
    for size in (1, 2, 3):
        with TemporaryDirectory() as tmp:
            levels[str(size)] = await _level(Path(tmp), size, iterations, delay_ms)
    return {
        'schema': 1, 'kind': 'concurrency', 'environment': environment(),
        'parameters': {'iterations': iterations, 'delay_ms': delay_ms, 'warmup_batches': 1, 'phase_timing': True},
        'levels': levels,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description='离线测量 1、2、3 个并发 Web 会话')
    parser.add_argument('--iterations', type=int, default=20, help='每档采样批数，不含一批预热')
    parser.add_argument('--delay-ms', type=int, default=50, help='本地模拟模型的固定等待毫秒数')
    parser.add_argument('--json', type=Path, help='输出 .json 报告，省略时打印到终端')
    args = parser.parse_args()
    try:
        data = asyncio.run(run_concurrency(args.iterations, args.delay_ms))
        report(data, args.json)
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    if any(level['completed'] != level['total'] or level['log_mismatches'] for level in data['levels'].values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()

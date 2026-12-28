"""只读重放会话日志。按请求尝试配对，区分客户端流、框架工作和工具等待。"""
from __future__ import annotations

import argparse
import math
import sys
from collections import Counter, defaultdict, deque
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.performance.common import report, summary
from my_coder.app.compaction import cache_hit_rate
from my_coder.state.session import Session


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 0 <= value < math.inf:
            return float(value)
    return None


def _elapsed(start: float, end: float) -> float | None:
    return _number((end - start) * 1000)


def summarize_session(session: Session) -> dict:
    counts: Counter = Counter()
    samples: dict[str, list[float]] = defaultdict(list)
    pending: dict[tuple, deque] = defaultdict(deque)
    settled: dict[tuple, deque] = defaultdict(deque)
    streams: dict[tuple, deque] = defaultdict(deque)
    stream_values_by_key: dict[tuple, deque] = defaultdict(deque)
    totals_by_key: dict[tuple, deque] = defaultdict(deque)
    tools: dict[str, deque] = defaultdict(deque)
    turns: dict[int, float] = {}
    reasons: Counter = Counter()
    providers: set[tuple[str, str]] = set()
    output_tokens = stream_seconds = 0.0

    def sample(name: str, value: float | None) -> None:
        if value is not None:
            samples[name].append(value)

    for event in session.events:
        data = event.data if isinstance(event.data, dict) else {}
        kind = event.type
        turn, step = data.get('turn'), data.get('step')
        key = (turn, step)
        if kind == 'turn/start' and isinstance(turn, int):
            turns[turn] = event.time
        elif kind == 'turn/end' and turn in turns:
            reasons[str(data.get('reason', 'unknown'))] += 1
            sample('turn', _elapsed(turns.pop(turn), event.time))
        elif kind == 'request/header':
            counts['count'] += 1
            providers.add((str(data.get('provider', '')), str(data.get('model', ''))))
            if isinstance(turn, int) and isinstance(step, int):
                pending[key].append(event.time)
        elif kind == 'assistant/attempt' and pending.get(key):
            pending[key].popleft()
            outcome = {'retry': 'retried', 'cancelled': 'cancelled'}.get(data.get('outcome'), 'failed')
            counts[outcome] += 1
        elif kind == 'assistant/message' and pending.get(key):
            counts['completed'] += 1
            total = _elapsed(pending[key].popleft(), event.time)
            sample('header_to_message', total)
            if total is not None:
                totals_by_key[key].append(total)
            usage = data.get('usage')
            completion = _number(usage.get('completion_tokens')) if isinstance(usage, dict) else None
            settled[key].append(completion)
            if streams.get(key):
                stream = streams[key].popleft()
                if completion is not None and stream:
                    output_tokens += completion
                    stream_seconds += stream / 1000
        elif kind == 'assistant/stream':
            raw_stream = _number(data.get('stream_ms'))
            legacy_stream = _number(data.get('ms')) if raw_stream is None else None
            stream = raw_stream if raw_stream is not None else legacy_stream
            first = _number(data.get('ttft_ms'))
            prepare = _number(data.get('prepare_ms'))
            work = _number(data.get('frame_work_ms'))
            finalize = _number(data.get('finalize_ms'))
            streams[key].append(stream)
            if stream is not None:
                stream_values_by_key[key].append(stream)
            if settled.get(key):
                completion = settled[key].popleft()
                streams[key].popleft()
                if completion is not None and stream:
                    output_tokens += completion
                    stream_seconds += stream / 1000
            sample('stream', stream)
            if legacy_stream is not None:
                sample('legacy_stream_and_finalize', legacy_stream)
            if first is not None and (stream is None or first <= stream):
                sample('ttft', first)
            sample('prepare', prepare)
            sample('finalize', finalize)
            if stream is not None and work is not None and work <= stream:
                sample('frame_work', work)
                sample('client_wait', stream - work)
                if prepare is not None and finalize is not None:
                    sample('framework', prepare + work + finalize)
                    sample('measured', prepare + stream + finalize)
        elif kind == 'tool/call':
            counts['calls'] += 1
            call_id = data.get('call_id')
            if isinstance(call_id, str) and call_id:
                tools[call_id].append(event.time)
        elif kind == 'tool/result':
            call_id = getattr(getattr(event.data, 'source', None), 'call_id', None)
            if call_id in tools and tools[call_id]:
                counts['results'] += 1
                sample('tool', _elapsed(tools[call_id].popleft(), event.time))
                if any(getattr(block, 'is_error', False) for block in event.data.content):
                    counts['tool_errors'] += 1

    n = counts['count']
    errors = counts['failed'] + counts['retried']
    measured = sum(samples['measured'])
    usage_totals = session.usage_totals()
    overhead_samples: list[float] = []
    for key, request_totals in totals_by_key.items():
        for total, stream in zip(request_totals, stream_values_by_key.get(key, ()), strict=False):
            overhead_samples.append(max(0.0, total - stream))
    total_samples = samples['header_to_message']
    return {
        'session': session.id, 'models': [{'provider': p, 'model': m} for p, m in sorted(providers)],
        'turns': {'outcomes': dict(reasons), 'unfinished': len(turns), 'total_ms': summary(samples['turn'])},
        'requests': {
            **{k: counts[k] for k in ('count', 'completed', 'retried', 'failed', 'cancelled')},
            'unfinished': n - counts['completed'] - errors - counts['cancelled'],
            'completion_rate': counts['completed'] / n if n else None,
            'error_rate': errors / n if n else None,
            'framework_share': sum(samples['framework']) / measured if measured else None,
            'output_tokens_per_second': output_tokens / stream_seconds if stream_seconds else None,
            'total_ms': summary(total_samples),
            'infrastructure_overhead_ms': summary(overhead_samples),
            **{f'{k}_ms': summary(samples[k]) for k in (
                'prepare', 'ttft', 'stream', 'frame_work', 'client_wait', 'finalize', 'framework',
                'header_to_message', 'legacy_stream_and_finalize',
            )},
        },
        'tools': {'calls': counts['calls'], 'completed': counts['results'], 'errors': counts['tool_errors'],
                  'wait_ms': summary(samples['tool'])},
            'tokens': {**usage_totals, 'cache_hit_rate': cache_hit_rate(session)} if usage_totals else None,
    }


def summarize_events(events) -> dict:
    """兼容单元测试和嵌入式评测，按同一重放路径计算指标。"""
    session = Session(id='metrics')
    for event in events:
        session.adopt(event)
    return summarize_session(session)


def main() -> None:
    parser = argparse.ArgumentParser(description='从已有 JSONL 提取各会话的性能指标，不调用模型')
    parser.add_argument('path', type=Path, nargs='?', default=Path('.sessions'))
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    paths = tuple(sorted(args.path.glob('*.jsonl'))) if args.path.is_dir() else (args.path,)
    if not paths:
        parser.error('所选目录没有 JSONL 会话日志')
    try:
        sessions = [summarize_session(Session.from_path(path)) for path in paths]
        report({'schema': 1, 'kind': 'logs', 'sessions': sessions}, args.json, sources=paths)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()

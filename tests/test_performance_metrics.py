"""性能指标脚本的纯内存口径测试。"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from eval.performance.compare import compare_results
from eval.performance.log_metrics import summarize_events
from my_coder.state.session import Session
from my_coder.values.messages import TextBlock, create_assistant_message, create_tool_result_message


def test_log_metrics_separates_api_stream_and_tool_wait() -> None:
    session = Session(id='metrics')
    header = session.append('request/header', {'turn': 1, 'step': 1})
    call = session.append('tool/call', {
        'turn': 1, 'step': 1, 'call_id': 'call-1', 'name': 'peek', 'arguments': '{}',
    })
    stream = session.append('assistant/stream', {
        'turn': 1, 'step': 1, 'ms': 40, 'ttft_ms': 12,
        'frames': 2, 'reasoning_frames': 0, 'text_chars': 2, 'reasoning_chars': 0,
    }, ignorable=True)
    result = session.append('tool/result', create_tool_result_message('call-1', 'ok', False),
                            surface_op='append')
    session.append('assistant/message', {
        'turn': 1, 'step': 1,
        'message': create_assistant_message([TextBlock(text='done')]),
        'usage': {
            'prompt_tokens': 100, 'completion_tokens': 20,
            'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': 20,
        },
    }, surface_op='append')

    events = [
        replace(header, time=100.000),
        replace(call, time=100.010),
        replace(stream, time=100.100),
        replace(result, time=100.250),
        replace(session.events[-1], time=100.300),
    ]
    metrics = summarize_events(events)

    assert metrics['requests']['count'] == 1
    assert metrics['requests']['completed'] == 1
    assert metrics['requests']['total_ms']['p50_ms'] == pytest.approx(300.0)
    assert metrics['requests']['stream_ms']['p50_ms'] == pytest.approx(40.0)
    assert metrics['requests']['ttft_ms']['p50_ms'] == pytest.approx(12.0)
    assert metrics['requests']['infrastructure_overhead_ms']['p50_ms'] == pytest.approx(260.0)
    assert metrics['tools']['completed'] == 1
    assert metrics['tools']['wait_ms']['p50_ms'] == pytest.approx(240.0)
    assert metrics['tokens']['cache_hit_rate'] == 0.8


def test_compare_results_marks_latency_regressions() -> None:
    metrics = {'avg_ms': 1, 'p50_ms': 1, 'p95_ms': 1, 'samples': 1}
    baseline = {
        'schema': 1, 'kind': 'micro', 'parameters': {},
        'metrics': {name: dict(metrics) for name in (
            'projection_hot', 'append_then_projection', 'usage_totals_hot',
            'in_memory_append', 'runtime_status', 'stream_assembly',
        )},
    }
    candidate = json.loads(json.dumps(baseline))
    candidate['metrics']['projection_hot'].update(avg_ms=1.2, p95_ms=1.3)
    result = compare_results(baseline, candidate, max_regression=0.10)
    assert result['passed'] is False
    assert 'projection_hot.avg_ms' in result['regressions']
    assert 'projection_hot.p95_ms' in result['regressions']

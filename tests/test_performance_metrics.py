"""性能指标脚本的统计口径与离线验收。"""
from __future__ import annotations

import argparse
import json
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest

from eval.performance.compare import compare_results, compare_runs
from eval.performance.concurrency import _outcome, run_concurrency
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


def test_web_benchmark_is_isolated_and_checks_both_metrics():
    from eval.performance.benchmark import run_benchmark
    from my_coder.web import sessions, state, titles

    baseline = run_benchmark(5, 3, web_sessions=2)
    assert sessions.state is titles.state is state
    assert baseline['parameters']['web_sessions'] == 2
    assert baseline['parameters']['short_batch'] == 32
    old = deepcopy(baseline)
    del old['parameters']['short_batch']
    with pytest.raises(ValueError, match='参数'):
        compare_results(old, baseline)
    for name in ('web_append_title_check', 'web_session_list_hot', 'request_messages'):
        assert baseline['metrics'][name]['samples'] == 3
        candidate = deepcopy(baseline)
        del candidate['metrics'][name]
        with pytest.raises(ValueError, match=name):
            compare_results(baseline, candidate)
    assert compare_results(baseline, baseline)['passed']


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
    runs = [(baseline, candidate), (baseline, baseline), (baseline, baseline)]
    summary = compare_runs(runs)
    assert summary['passed']
    assert summary['metrics']['projection_hot.p95_ms']['baseline_worst'] == 1
    assert summary['metrics']['projection_hot.p95_ms']['candidate_worst'] == 1.3
    with pytest.raises(ValueError, match='有限'):
        compare_results(baseline, candidate, float('nan'))
    candidate['metrics']['projection_hot']['samples'] = 3
    with pytest.raises(ValueError, match='样本'):
        compare_runs(runs)


async def test_concurrency_benchmark_counts_completed_turns_and_restores_host() -> None:
    """只核对独立请求和日志，避免把系统调度抖动写成不稳定的时间断言。"""
    from my_coder.web import sessions, state, titles

    original = (state.sessions_dir, state.current_sid, state.session)
    result = await run_concurrency(iterations=2, delay_ms=0)
    assert sessions.state is titles.state is state
    assert (state.sessions_dir, state.current_sid, state.session) == original
    assert set(result['levels']) == {'1', '2', '3'}
    for size, level in result['levels'].items():
        assert level['completed'] == level['total'] == level['total_ms']['samples'] == int(size) * 2
        assert level['completion_rate'] == 1
        assert level['isolation_errors'] == level['failed'] == level['log_mismatches'] == 0
        assert 1 <= level['peak_model_concurrency'] <= int(size)
        assert level['turns_per_minute'] > 0
        assert level['total_ms']['avg_ms'] == pytest.approx(
            level['outside_model_ms']['avg_ms'] + level['model_wait_ms']['avg_ms'])
        assert level['outside_model_ms']['avg_ms'] == pytest.approx(
            level['before_model_ms']['avg_ms'] + level['after_model_ms']['avg_ms'])
    faster = deepcopy(result)
    faster['levels']['2']['turns_per_minute'] *= 1.5
    summary = compare_runs([(result, faster), (result, faster)])
    assert summary['passed']
    assert summary['checks']['candidate']['completed'] == 24
    assert summary['checks']['baseline']['min_peak_by_level'] == {
        n: row['peak_model_concurrency'] for n, row in result['levels'].items()
    }
    broken = deepcopy(result)
    broken['levels']['2']['peak_model_concurrency'] = 3
    with pytest.raises(ValueError, match='并发峰值'):
        compare_results(result, broken)
    broken = deepcopy(result)
    broken['levels']['2']['turns_per_minute'] = 0
    with pytest.raises(ValueError, match='吞吐'):
        compare_results(result, broken)
    broken = deepcopy(result)
    broken['levels']['1']['model_wait_ms']['avg_ms'] += 1
    with pytest.raises(ValueError, match='分段耗时'):
        compare_results(result, broken)
    assert compare_results(faster, result)['regressions'] == ['2.turns_per_minute']
    faster['levels']['3']['log_mismatches'] = 1
    with pytest.raises(ValueError, match='隔离'):
        compare_runs([(result, result), (result, faster), (result, result)])
    with pytest.raises(ValueError):
        await run_concurrency(0, 1)
    with pytest.raises(ValueError):
        await run_concurrency(1, -1)


async def test_revision_comparison_alternates_and_reports_failures(tmp_path, monkeypatch) -> None:
    """用小样本验证轮次、Markdown 报告和拒绝覆盖。测试不依赖外部仓库或网络。"""
    from eval.performance import compare_revisions
    from eval.performance.benchmark import run_benchmark

    micro = run_benchmark(5, 2, web_sessions=2)
    concurrent = await run_concurrency(1, 0)
    calls = []

    def measure(root, script, options, output, revision):
        calls.append((script, revision))
        if script == 'concurrency':
            return concurrent
        sample = deepcopy(micro)
        sample['metrics']['request_messages']['p95_ms'] = 1.0 if revision else 1.2
        return sample

    monkeypatch.setattr(compare_revisions, '_baseline', lambda ref, folder: 'base')
    monkeypatch.setattr(compare_revisions, '_measure', measure)
    args = argparse.Namespace(runs=2, web_sessions=2, iterations=2, messages=5, batches=1,
                              baseline='base', delay_ms=0, out=tmp_path / 'out', max_regression=float('nan'))
    with pytest.raises(ValueError, match='阈值'):
        compare_revisions.run(args)
    assert not args.out.exists()
    args.max_regression = 0.1
    result = compare_revisions.run(args)
    assert not result['passed']
    assert [rev for job, rev in calls if job == 'benchmark'] == ['base', None, None, 'base']
    assert json.loads((args.out / 'comparison.json').read_text(encoding='utf-8')) == result
    doc = (args.out / 'comparison.md').read_text(encoding='utf-8')
    assert all(text in doc for text in ('未通过', 'request_messages.p95_ms', '+20.00%', '12/12', '**超线**', '实测等待'))
    with pytest.raises(FileExistsError):
        compare_revisions.run(args)


def test_concurrency_benchmark_detects_crossed_and_incomplete_streams() -> None:
    """同一批次中，拿到另一席位的完整回复也算隔离错误。"""
    data = ('data: {"type":"user_message","rpc_id":"id","text":"id"}\n\n'
            'data: {"type":"chunk","text":"b/id"}\n\n')
    assert _outcome(httpx.Response(200, text=data), 'b', 'id') == 'failed'
    response = httpx.Response(200, text=data + 'data: {"type":"turn_end","reason":"completed"}\n\n')
    assert _outcome(response, 'b', 'id') == 'completed'
    assert _outcome(response, 'a', 'id') == 'isolation_errors'
    assert _outcome(response, 'b', 'other') == 'isolation_errors'
    assert _outcome(httpx.Response(409), 'b', 'id') == 'failed'

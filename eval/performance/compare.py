"""比较两份同参数的离线基准，防止缺字段或错误的报告假通过。"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.performance.common import MODEL_PHASES, report

METRICS = ('projection_hot', 'append_then_projection', 'usage_totals_hot',
           'in_memory_append', 'runtime_status', 'stream_assembly')
STATS = ('avg_ms', 'p50_ms', 'p95_ms')


def _finite(value: object) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError('指标必须是有限数字')
    if value < 0:
        raise ValueError('指标不能为负数')
    return float(value)


def _metrics(data: dict) -> dict[str, float]:
    """先核对每一轮的完整性。缺测、串会话和日志不匹配都不能被中位数掩盖。"""
    if not isinstance(data, dict) or data.get('schema') != 1 or not isinstance(data.get('parameters'), dict):
        raise ValueError('报告必须带有 schema 1 和基准参数')
    values: dict[str, float] = {}
    iterations = data['parameters'].get('iterations')

    def timing(name: str, row: dict, expected: int | None, *, diagnostic: bool = False) -> None:
        if not isinstance(row, dict):
            raise ValueError(f'缺少指标: {name}')
        count = row.get('samples')
        if type(count) is not int or count < 1 or (expected is not None and count != expected):
            raise ValueError(f'指标样本数不一致: {name}')
        for stat in STATS:
            value = _finite(row.get(stat))
            if not diagnostic:
                values[f'{name}.{stat}'] = value

    if data.get('kind') == 'micro':
        if not isinstance(data.get('metrics'), dict):
            raise ValueError('报告缺少 metrics')
        names = METRICS
        if data['parameters'].get('request_snapshot'):
            names += ('request_messages',)
        if data['parameters'].get('web_sessions'):
            names += ('web_append_title_check', 'web_session_list_hot')
        for metric in names:
            timing(metric, data.get('metrics', {}).get(metric), iterations)
    elif data.get('kind') == 'concurrency' and type(iterations) is int and iterations > 0:
        if not isinstance(data.get('levels'), dict):
            raise ValueError('报告缺少 levels')
        for size in (1, 2, 3):
            level = data.get('levels', {}).get(str(size))
            total = size * iterations
            if (not isinstance(level, dict) or level.get('completed') != total or level.get('total') != total
                    or level.get('completion_rate') != 1 or level.get('failed') != 0
                    or level.get('isolation_errors') != 0 or level.get('log_mismatches') != 0):
                raise ValueError(f'{size} 会话压测未全部成功或隔离检查失败')
            peak = level.get('peak_model_concurrency')
            if type(peak) is not int or not 1 <= peak <= size:
                raise ValueError(f'{size} 会话压测的模型并发峰值无效')
            timing(f'{size}.total_ms', level.get('total_ms'), total)
            if data['parameters'].get('phase_timing'):
                for phase in MODEL_PHASES:
                    timing(f'{size}.{phase}', level.get(phase), total, diagnostic=True)
                # 同一样本集合的平均值可以相加，分位数则不能。
                before, wait, after, outside = (level[key]['avg_ms'] for key in MODEL_PHASES)
                if (not math.isclose(before + after, outside, abs_tol=1e-9)
                        or not math.isclose(outside + wait, level['total_ms']['avg_ms'], abs_tol=1e-9)):
                    raise ValueError(f'{size} 会话的分段耗时与总耗时不一致')
            throughput = _finite(level.get('turns_per_minute'))
            if not throughput:
                raise ValueError(f'{size} 会话全部完成时吞吐必须为正')
            values[f'{size}.turns_per_minute'] = throughput
    else:
        raise ValueError('仅支持 micro 和 concurrency 基准')
    return values


def compare_runs(pairs: list[tuple[dict, dict]], max_regression: float = 0.10) -> dict:
    """按版本对多轮统计量取中位数。p95 的中位数与合并所有请求重算的 p95 含义不同。"""
    threshold = _finite(max_regression)
    if not pairs:
        raise ValueError('至少需要一对报告')
    reference = pairs[0][0]
    runs = []
    for pair in pairs:
        for data in pair:
            values = _metrics(data)
            if data['kind'] != reference['kind'] or data['parameters'] != reference['parameters']:
                raise ValueError('基线和候选的类型、参数必须完全相同')
            if data['kind'] == 'micro':
                for key in values:
                    metric = key.partition('.')[0]
                    if data['metrics'][metric]['samples'] != reference['metrics'][metric]['samples']:
                        raise ValueError(f'指标样本数不一致: {metric}')
            if not isinstance(data.get('environment', {}), dict):
                raise ValueError('报告的 environment 必须是字典')
            for name in ('python', 'system', 'machine'):
                if data.get('environment', {}).get(name) != reference.get('environment', {}).get(name):
                    raise ValueError(f'基线和候选的环境不同: {name}')
            runs.append(values)
    changes = {}
    regressions = []
    for name in runs[0]:
        before = statistics.median(row[name] for row in runs[::2])
        after = statistics.median(row[name] for row in runs[1::2])
        # 以零为基线时没有相对百分比，非零增量单独判定，避免报告虚假的 100%。
        change = (after - before) / before if before else (None if after else 0.0)
        higher_is_better = name.endswith('.turns_per_minute')
        changes[name] = {'baseline': before, 'candidate': after, 'relative_change': change}
        if name.endswith('.p95_ms'):
            changes[name].update(baseline_worst=max(row[name] for row in runs[::2]),
                                 candidate_worst=max(row[name] for row in runs[1::2]))
        if change is None:
            worse = not higher_is_better
        else:
            worse = (-change if higher_is_better else change) > threshold
        if worse:
            regressions.append(name)
    result = {'kind': reference['kind'], 'parameters': reference['parameters'], 'pairs': len(pairs),
              'max_regression': threshold, 'passed': not regressions, 'regressions': regressions, 'metrics': changes}
    if reference['kind'] == 'concurrency':
        # 每轮都通过完整性检查后再合计。最小峰值能暴露只在部分轮次出现的串行执行。
        checks = {}
        for index, label in enumerate(('baseline', 'candidate')):
            levels = [pair[index]['levels'] for pair in pairs]
            checks[label] = {
                key: sum(row[size][key] for row in levels for size in ('1', '2', '3'))
                for key in ('total', 'completed', 'failed', 'isolation_errors', 'log_mismatches')
            }
            checks[label]['min_peak_by_level'] = {
                size: min(row[size]['peak_model_concurrency'] for row in levels) for size in ('1', '2', '3')
            }
            if reference['parameters'].get('phase_timing'):
                checks[label]['phase_p95'] = {
                    size: {key: statistics.median(row[size][key]['p95_ms'] for row in levels)
                           for key in MODEL_PHASES}
                    for size in ('1', '2', '3')
                }
        result['checks'] = checks
    return result


def compare_results(baseline: dict, candidate: dict, max_regression: float = 0.10) -> dict:
    return compare_runs([(baseline, candidate)], max_regression)


def main() -> None:
    parser = argparse.ArgumentParser(description='比较 MyCoder 性能基准')
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--pair', nargs=2, action='append', type=Path, default=[],
                        help='追加一对基线和候选报告，可重复指定')
    parser.add_argument('--json', type=Path, help='写入对比报告，不覆盖输入样本')
    parser.add_argument('--max-regression', type=float, default=0.10)
    args = parser.parse_args()
    if args.max_regression < 0:
        parser.error('--max-regression 不能小于 0')
    try:
        paths = [(args.baseline, args.candidate), *args.pair]
        pairs = [(json.loads(old.read_text(encoding='utf-8')), json.loads(new.read_text(encoding='utf-8')))
                 for old, new in paths]
        result = compare_runs(pairs, args.max_regression)
        report(result, args.json, sources=tuple(path for pair in paths for path in pair))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    if not result['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

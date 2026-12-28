"""比较两份同参数的离线基准，防止缺字段或错误的报告假通过。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

METRICS = ('projection_hot', 'append_then_projection', 'usage_totals_hot',
           'in_memory_append', 'runtime_status', 'stream_assembly')
STATS = ('avg_ms', 'p50_ms', 'p95_ms')


def _finite(value: object) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError('指标必须是有限数字')
    if value < 0:
        raise ValueError('指标不能为负数')
    return float(value)


def compare_results(baseline: dict, candidate: dict, max_regression: float = 0.10) -> dict:
    if (baseline.get('schema') != 1 or candidate.get('schema') != 1
            or baseline.get('kind') != 'micro' or candidate.get('kind') != 'micro'):
        raise ValueError('两份报告必须来自同一 schema 的 micro 基准')
    if baseline.get('parameters') != candidate.get('parameters'):
        raise ValueError('基线和候选的参数必须完全相同')
    changes = {}
    regressions = []
    for metric in METRICS:
        old = baseline.get('metrics', {}).get(metric)
        new = candidate.get('metrics', {}).get(metric)
        if not isinstance(old, dict) or not isinstance(new, dict):
            raise ValueError(f'缺少指标: {metric}')
        if old.get('samples') != new.get('samples') or not isinstance(old.get('samples'), int):
            raise ValueError(f'指标样本数不一致: {metric}')
        if old['samples'] < 1:
            raise ValueError(f'指标没有样本: {metric}')
        for stat in STATS:
            before, after = _finite(old.get(stat)), _finite(new.get(stat))
            change = 0.0 if before == 0 and after == 0 else (
                1.0 if before == 0 else (after - before) / before)
            name = f'{metric}.{stat}'
            changes[name] = {'baseline': before, 'candidate': after, 'relative_change': change}
            if change > max_regression:
                regressions.append(name)
    return {'max_regression': max_regression, 'passed': not regressions,
            'regressions': regressions, 'metrics': changes}


def main() -> None:
    parser = argparse.ArgumentParser(description='比较 MyCoder 性能基准')
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--max-regression', type=float, default=0.10)
    args = parser.parse_args()
    if args.max_regression < 0:
        parser.error('--max-regression 不能小于 0')
    try:
        result = compare_results(json.loads(args.baseline.read_text(encoding='utf-8')),
                                 json.loads(args.candidate.read_text(encoding='utf-8')),
                                 args.max_regression)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

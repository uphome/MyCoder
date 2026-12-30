"""用同一份评测脚本交替测量本地可信提交和当前工作区，不切分支，不读取真实会话。"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.performance.common import MODEL_PHASES, environment, report
from eval.performance.compare import compare_runs

ROOT = Path(__file__).resolve().parents[2]


def _baseline(ref: str, folder: Path) -> str:
    """只展开运行时和静态挂载目录。旧提交也用现版本的评测口径，消除换尺子造成的偏差。"""
    revision = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}'], cwd=ROOT, text=True,
    ).strip()
    archive = folder / 'base.zip'
    subprocess.run(['git', 'archive', '--format=zip', f'--output={archive}', revision, 'my_coder', 'web/vendor'],
                   cwd=ROOT, check=True)
    with ZipFile(archive) as source:
        source.extractall(folder)
    harness = folder / 'eval' / 'performance'
    harness.mkdir(parents=True)
    for script in (ROOT / 'eval' / 'performance').glob('*.py'):
        shutil.copyfile(script, harness / script.name)
    return revision


def _measure(root: Path, script: str, options: list[str], output: Path, revision: str | None) -> dict:
    # 分进程隔离模块缓存、全局席位与日志索引。源码根目录由各脚本自行放到导入路径最前。
    env = {key: value for key, value in os.environ.items()
           if key not in ('DEEPSEEK_API_KEY', 'DEEPSEEK_BASE_URL', 'PYTHONPATH')}
    subprocess.run([sys.executable, f'eval/performance/{script}.py', *options, '--json', str(output)],
                   cwd=root, env=env, check=True)
    result = json.loads(output.read_text(encoding='utf-8'))
    if revision:
        result['environment']['revision'] = revision
        report(result, output)
    return result


def markdown(result: dict) -> str:
    """展示与 JSON 门禁完全相同的数据，尤其保留不通过的项和最差一轮。"""
    candidate = result['candidate']
    micro = result['benchmark']['parameters']
    concurrent = result['concurrency']['parameters']
    verdict = '通过' if result['passed'] else '未通过'
    lines = [
        f'# 离线性能对照 · {verdict}',
        '',
        f"基线 `{result['baseline'][:12]}`，候选 `{candidate['revision'] or '未知'}`。"
        f"环境为 {candidate['system']} {candidate['machine']}，Python {candidate['python']}。",
        f"共 {result['runs']} 轮，每轮从 {micro['messages']} 条消息开始，每项采样 {micro['iterations']} 次，"
        f"列表含 {micro['web_sessions']} 个会话。模拟模型等待 {concurrent['delay_ms']} 毫秒，"
        f"每档预热 {concurrent['warmup_batches']} 批，再测 {concurrent['iterations']} 批。",
        f"总账读取、状态生成和内存追加每个样本取 {micro['short_batch']} 次操作的平均值。",
        '',
        '每项报告各轮统计值的中位数。耗时单位为毫秒，越低越好。吞吐单位为回合/分钟，越高越好。'
        '变化按候选相对基线计算。最差列给出各轮 p95 的最大值。模拟结果不代表真实 API 速度。',
    ]
    for name, title in (('benchmark', '微基准'), ('concurrency', '多会话')):
        section = result[name]
        failures = section['regressions']
        lines.extend(['', f'## {title}', '', f"回退阈值为 {section['max_regression']:.2%}。"
                      + (f"超线项为 {', '.join(failures)}。" if failures else '没有超线项。'), ''])
        if name == 'concurrency':
            lines.extend(['以下是诊断用的各段 p95，门槛按完整响应耗时和吞吐判定。'
                          '等待段包含定时器和事件循环重新调度。等待外耗时先逐请求相加再求 p95。', '',
                          '| 版本 | 并发 | 等待前 | 实测等待 | 等待后 | 等待外耗时 |',
                          '|---|---:|---:|---:|---:|---:|'])
            for label, version in (('基线', 'baseline'), ('候选', 'candidate')):
                for size, phases in section['checks'][version]['phase_p95'].items():
                    values = ' | '.join(f'{phases[key]:.3f}' for key in MODEL_PHASES)
                    lines.append(f'| {label} | {size} | {values} |')
            lines.append('')
            for label, version in (('基线', 'baseline'), ('候选', 'candidate')):
                check = section['checks'][version]
                peaks = '、'.join(str(check['min_peak_by_level'][str(n)]) for n in (1, 2, 3))
                lines.append(f"- {label}完成 {check['completed']}/{check['total']}，失败 {check['failed']}，"
                             f"串会话 {check['isolation_errors']}，日志不匹配 {check['log_mismatches']}。"
                             f"并发 1、2、3 档各轮最低模型峰值为 {peaks}。")
            lines.append('')
        lines.extend(['| 指标 | 基线 | 候选 | 变化 | 基线最差 | 候选最差 | 结果 |',
                      '|---|---:|---:|---:|---:|---:|---|'])
        for metric, data in section['metrics'].items():
            delta = data['relative_change']
            change = f'{delta:+.2%}' if delta is not None else '基线为零'
            worst = (f"{data['baseline_worst']:.6f} | {data['candidate_worst']:.6f}"
                     if 'baseline_worst' in data else '— | —')
            status = '**超线**' if metric in failures else '通过'
            lines.append(f"| `{metric}` | {data['baseline']:.6f} | {data['candidate']:.6f} | "
                         f"{change} | {worst} | {status} |")
    return '\n'.join(lines) + '\n'


def run(args: argparse.Namespace) -> dict:
    if args.runs < 1 or args.web_sessions < 1 or args.batches < 1 or args.iterations < 1 or args.messages < 1:
        raise ValueError('至少运行一轮，采样次数、消息数、会话数和批数都必须为正')
    if args.delay_ms < 0:
        raise ValueError('模拟延迟不能为负')
    if not math.isfinite(args.max_regression) or args.max_regression < 0:
        raise ValueError('回退阈值必须是有限的非负数')
    folder = args.out.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    jobs = {
        'benchmark': ['--messages', str(args.messages), '--iterations', str(args.iterations),
                      '--web-sessions', str(args.web_sessions)],
        'concurrency': ['--iterations', str(args.batches), '--delay-ms', str(args.delay_ms)],
    }
    pairs: dict[str, list[tuple[dict, dict]]] = {name: [] for name in jobs}
    with TemporaryDirectory() as temp:
        previous = Path(temp)
        revision = _baseline(args.baseline, previous)
        targets = [('before', previous, revision), ('after', ROOT, None)]
        for index in range(1, args.runs + 1):
            for name, options in jobs.items():
                batch = {}
                # 交替先测的版本，降低预热、后台任务和温度变化带来的次序偏差。
                for label, root, ref in targets if index % 2 else reversed(targets):
                    print(f'[{index}/{args.runs}] {name} {label}', flush=True)
                    file = folder / f'{name}-{label}-{index}.json'
                    batch[label] = _measure(root, name, options, file, ref)
                pairs[name].append((batch['before'], batch['after']))
    comparisons = {name: compare_runs(samples, args.max_regression) for name, samples in pairs.items()}
    result = {'baseline': revision, 'candidate': environment(), 'runs': args.runs,
              'passed': all(row['passed'] for row in comparisons.values()), **comparisons}
    report(result, folder / 'comparison.json')
    (folder / 'comparison.md').write_text(markdown(result), encoding='utf-8')
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='执行可信基线提交和当前工作区的离线性能对照')
    parser.add_argument('baseline', help='本地 Git 中受信任的提交，如 2bbabd4')
    parser.add_argument('--out', type=Path, required=True, help='新的报告目录，已有目录不会被覆盖')
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--messages', type=int, default=10_000)
    parser.add_argument('--iterations', type=int, default=200)
    parser.add_argument('--web-sessions', type=int, default=100)
    parser.add_argument('--batches', type=int, default=20)
    parser.add_argument('--delay-ms', type=int, default=50)
    parser.add_argument('--max-regression', type=float, default=0.10)
    args = parser.parse_args()
    try:
        result = run(args)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        parser.error(str(error))
    print(args.out / 'comparison.json')
    print(args.out / 'comparison.md')
    for name in ('benchmark', 'concurrency'):
        print(name, result[name]['regressions'] or 'OK')
    if not result['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

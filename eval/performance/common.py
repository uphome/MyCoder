"""性能评测共用的统计口径、运行环境和报告写入。"""
from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

MODEL_PHASES = ('before_model_ms', 'model_wait_ms', 'after_model_ms', 'outside_model_ms')


def summary(samples: list[float]) -> dict:
    """用线性插值算百分位。缺测和测得零毫秒要能区分。"""
    values = sorted(samples)

    def percentile(q: float) -> float | None:
        if not values:
            return None
        position = (len(values) - 1) * q
        lower = int(position)
        upper = min(lower + 1, len(values) - 1)
        return values[lower] + (values[upper] - values[lower]) * (position - lower)

    return {
        'samples': len(values),
        'avg_ms': statistics.fmean(values) if values else None,
        'p50_ms': percentile(0.50),
        'p95_ms': percentile(0.95),
    }


def environment() -> dict:
    """只记录评测软件环境，不读密钥、工作区路径或提示词。"""
    root = Path(__file__).resolve().parents[2]
    try:
        # 在工作树的 .eval 内解压旧代码时，不能把外层候选版本误记成基线。
        if not (root / '.git').exists():
            raise FileNotFoundError
        revision = subprocess.check_output(
            ['git', 'rev-parse', '--short', 'HEAD'], cwd=root, stderr=subprocess.DEVNULL, text=True,
        ).strip()
        if subprocess.run(['git', 'diff', '--quiet', 'HEAD', '--', 'my_coder', 'eval/performance'],
                          cwd=root, stderr=subprocess.DEVNULL).returncode:
            revision += '-dirty'
    except (OSError, subprocess.CalledProcessError):
        revision = None
    return {'python': platform.python_version(), 'system': sys.platform, 'machine': platform.machine(),
            'revision': revision}


def report(data: dict, path: Path | None, *, sources: tuple[Path, ...] = ()) -> None:
    """只在计算成功后原子替换报告。禁止把输入日志当成输出文件截断。"""
    encoded = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
    if path is None:
        print(encoded)
        return
    if path.suffix.lower() != '.json' or path.is_symlink():
        raise ValueError('报告路径必须是 .json 文件，不能是符号链接')
    if path.exists() and any(path.samefile(source) for source in sources):
        raise ValueError('报告不能覆盖输入文件')
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(encoded + '\n')
            handle.close()
            os.replace(temp, path)
        finally:
            handle.close()
            temp.unlink(missing_ok=True)

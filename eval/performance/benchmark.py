"""离线基准。固定历史深度，分别测热读、追加后读取、状态栏和长流拼接。"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.performance.common import environment, report, summary
from my_coder.app.compaction import session_token_totals
from my_coder.capability.llm import StreamChunk
from my_coder.runtime.loop import _BlockAssembler
from my_coder.state.jobs import build_jobs_status
from my_coder.state.session import Session
from my_coder.tools.todo import build_todo_status
from my_coder.values.messages import TextBlock, create_assistant_message, create_user_message

METRICS = ('projection_hot', 'append_then_projection', 'usage_totals_hot',
           'in_memory_append', 'runtime_status', 'stream_assembly')
FRAMES = 2048


def _timed(call: Callable, iterations: int, *, batch: int = 1) -> dict:
    """微秒级操作批量测，再换算成单次耗时，降低计时器本身的影响。"""
    samples = []
    for _ in range(iterations):
        started = time.perf_counter_ns()
        for _ in range(batch):
            call()
        samples.append((time.perf_counter_ns() - started) / (1_000_000 * batch))
    return summary(samples)


def run_benchmark(message_count: int, iterations: int) -> dict:
    if min(message_count, iterations) < 1:
        raise ValueError('历史消息数与采样次数必须为正数')
    session = Session(id='benchmark')
    usage = {'prompt_tokens': 100, 'completion_tokens': 20,
             'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': 20}
    for index in range(message_count):
        message = create_assistant_message([TextBlock(text=f'回复 {index}')])
        session.append('assistant/message', {'message': message, 'usage': usage}, surface_op='append')
    new_message = create_user_message([TextBlock(text='继续')])
    append_only = Session(id='append')

    def append_and_read():
        session.append('user/message', new_message, surface_op='append')
        return session.derive_messages()

    def append_event():
        append_only.append('user/message', new_message, surface_op='append')

    def statuses():
        return build_todo_status(session), build_jobs_status(session)

    chunk = StreamChunk(text='固定长度的流式输出片段。', reasoning='固定长度的思考片段。')

    def assemble():
        assembler = _BlockAssembler()
        for _ in range(FRAMES):
            assembler.push(chunk)
        return assembler.blocks()

    # 在计时区外检查结果，避免一个漏掉工作的实现拿到更好的成绩。
    if (len(session.derive_messages()) != message_count or statuses() != (None, None)
            or session_token_totals(session)['input_tokens'] != message_count * 100
            or assemble()[0].text != chunk.text * FRAMES):
        raise RuntimeError('基准预热结果错误')
    metrics = {
        'projection_hot': _timed(session.derive_messages, iterations),
        'usage_totals_hot': _timed(lambda: session_token_totals(session), iterations),
        'runtime_status': _timed(statuses, iterations),
        'append_then_projection': _timed(append_and_read, iterations),
        'in_memory_append': _timed(append_event, iterations, batch=32),
        'stream_assembly': _timed(assemble, iterations),
    }
    if (len(session.derive_messages()) != message_count + iterations
            or append_only.event_count != iterations * 32):
        raise RuntimeError('基准追加后丢失消息')
    return {
        'schema': 1, 'kind': 'micro', 'environment': environment(),
        'parameters': {'messages': message_count, 'iterations': iterations, 'frames': FRAMES},
        'metrics': metrics,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description='MyCoder 离线性能基准')
    parser.add_argument('--messages', type=int, default=10_000)
    parser.add_argument('--iterations', type=int, default=200)
    parser.add_argument('--json', type=Path, help='输出 .json 报告，省略时打印到终端')
    args = parser.parse_args()
    try:
        report(run_benchmark(args.messages, args.iterations), args.json)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()

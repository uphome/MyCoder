"""离线基准。固定历史深度，分别测热读、追加后读取、状态栏和长流拼接。"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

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

FRAMES = 2048
# 单次读取总账约等于 Windows 计时器的几个刻度。短操作统一按批折算，
# 同时在报告里记录批量大小，防止与旧版的单次样本直接比较。
SHORT_BATCH = 32


def _timed(call: Callable, iterations: int, *, batch: int = 1) -> dict:
    """微秒级操作批量测，再换算成单次耗时，降低计时器本身的影响。"""
    samples = []
    for _ in range(iterations):
        started = time.perf_counter_ns()
        for _ in range(batch):
            call()
        samples.append((time.perf_counter_ns() - started) / (1_000_000 * batch))
    return summary(samples)


def _web_metrics(message_count: int, sessions: int, iterations: int) -> dict:
    """量 Web 发言和列表两条路径。临时目录里只有合成日志，标题判定不触发模型请求。"""
    from my_coder.web import sessions as directory
    from my_coder.web import titles
    from my_coder.web.state import WebState

    history = Session(id='long')
    message = create_user_message([TextBlock(text='继续')])
    for _ in range(message_count):
        history.append('user/message', message, surface_op='append')

    def before_request():
        history.append('user/message', message, surface_op='append')
        return titles.first_user_message_just_landed(history)

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        host = WebState(args=argparse.Namespace(fake=False, workspace=root), sessions_dir=root)
        # 只替换这两个读取点，不重置进程的宿主，也不读取用户的 .sessions。
        with patch.object(titles, 'state', host), patch.object(directory, 'state', host):
            for index in range(sessions):
                session = Session(id=f'bench-{index}')
                session.bind_store(root / f'{session.id}.jsonl')
                session.append('session/workspace', {'workspace': str(root)})
            listing = directory.scan_sessions()
            if (len(listing) != sessions or not all(item['workspace_ok'] for item in listing)
                    or before_request() or not titles.should_auto_title(Session(id='empty'))):
                raise RuntimeError('Web 基准预热结果错误')
            return {
                'web_append_title_check': _timed(before_request, iterations),
                'web_session_list_hot': _timed(directory.scan_sessions, iterations),
            }


def run_benchmark(message_count: int, iterations: int, web_sessions: int = 0) -> dict:
    if min(message_count, iterations) < 1:
        raise ValueError('历史消息数与采样次数必须为正数')
    if web_sessions < 0:
        raise ValueError('Web 会话数不能为负数')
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

    # 比较的是同一份不可变请求快照。旧版本需要先取列表再冻结，新版本可直接冻结。
    snapshot = getattr(session, 'request_messages', None)
    extra = []

    def request_messages():
        return snapshot(extra) if snapshot is not None else tuple(session.derive_messages())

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
            or request_messages() != tuple(session.derive_messages())
            or session_token_totals(session)['input_tokens'] != message_count * 100
            or assemble()[0].text != chunk.text * FRAMES):
        raise RuntimeError('基准预热结果错误')
    metrics = {
        'projection_hot': _timed(session.derive_messages, iterations),
        'request_messages': _timed(request_messages, iterations),
        'usage_totals_hot': _timed(lambda: session_token_totals(session), iterations, batch=SHORT_BATCH),
        'runtime_status': _timed(statuses, iterations, batch=SHORT_BATCH),
        'append_then_projection': _timed(append_and_read, iterations),
        'in_memory_append': _timed(append_event, iterations, batch=SHORT_BATCH),
        'stream_assembly': _timed(assemble, iterations),
    }
    if (len(session.derive_messages()) != message_count + iterations
            or append_only.event_count != iterations * SHORT_BATCH):
        raise RuntimeError('基准追加后丢失消息')
    parameters = {'messages': message_count, 'iterations': iterations, 'frames': FRAMES,
                  'request_snapshot': True, 'short_batch': SHORT_BATCH}
    if web_sessions:
        parameters['web_sessions'] = web_sessions
        metrics.update(_web_metrics(message_count, web_sessions, iterations))
    return {
        'schema': 1, 'kind': 'micro', 'environment': environment(),
        'parameters': parameters,
        'metrics': metrics,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description='MyCoder 离线性能基准')
    parser.add_argument('--messages', type=int, default=10_000)
    parser.add_argument('--iterations', type=int, default=200)
    parser.add_argument('--web-sessions', type=int, default=0, help='加测同一工作区的 N 个会话，默认跳过')
    parser.add_argument('--json', type=Path, help='输出 .json 报告，省略时打印到终端')
    args = parser.parse_args()
    try:
        report(run_benchmark(args.messages, args.iterations, args.web_sessions), args.json)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()

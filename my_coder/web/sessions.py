"""Web 宿主：会话与 seat 生命周期（有状态，可脱离路由单独测）。

职责（都是"宿主级"的动作，不涉及 HTTP 路由声明）：

- **Seat get-or-create**：`open_session_seat` —— 同一 sid 第二次调用复用已有 Seat
  （其 agent 若在跑继续跑、事件日志自然延续），而不是重建。这正是并发隔离的要义：
  两会话并行时各自 Seat 独立、互不销毁；首次调用 adopt 重放日志 = 恢复该会话的记忆，
  并在恢复入口顺手自愈崩溃留下的悬空工具调用（`recovery`）。
- **焦点切换**：`open_session` —— 设置"前端正在看哪个会话"的便捷别名，并组装该会话的
  完整响应（历史 / todo / 队列 / 上下文占用）。
- **会话文件**：`scan_sessions`（列表快扫）/ `validate_sid`（防路径穿越）/
  `append_open_title` / `append_cold_title`（标题即日志投影，改任意会话都落它自己的日志）。
- **每会话审批钩子**：`approval_for` —— Web 版 approval，请求推到**提出它的那个会话**的
  SSE 流，等待表也在 seat 上（旧实现读全局 `_active_queue`，两会话并行时 A 的审批会
  推到 B 的流，这是被修掉的真实 bug）。
- **后台任务登记**：`spawn` —— 保住 `create_task` 的强引用（asyncio 文档：无引用的任务
  可能在执行前被 GC）。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

from ..app.factory import build_agent
from ..app.recall import CHECKPOINT_MARK
from ..app.workspace import normalize_recorded_workspace, resolve_workspace
from ..capability.hooks import Hooks
from ..state.jobs import RUNNING, STOPPING
from ..state.recovery import repair_dangling_tool_calls
from ..state.session import Session
from ..tools.todo import fold_todos
from ..values.persistence import LogVersion, scan_log
from .payload import context_payload, history_payloads, last_turn_issue, queue_rows
from .state import Seat, state

log = logging.getLogger(__name__)

# 宿主最多常驻几个会话的 Seat（issue #46 ①）：超了先释放最久没用过的**空闲**席位。
# 为什么要有上限：Seat 里是整份 Session（= 整份日志在内存里），而 Web 宿主会一直保留
# 打开过的会话——实测 4 个小会话就到 337 MB 私有内存，一个大会话（117 MB 日志）单独就
# 484 MB。**释放不等于丢数据**：重开时 adopt 重放日志即可恢复（不变式③：磁盘 ≥ 内存）。
MAX_OPEN_SEATS = 3

# 进程内"打开席位"的**按 sid 互斥**（`_offload` 之后的收尾，issue #54 ③）：
# 创建跑在线程池里，而 `open_session_seat` 里"查不到就建"不再原子的——两条 /chat 并发
# 首消息会各建一个 Seat/Agent、各 bind 同一个日志文件（交错写 + seq 竞争）。
# 按 sid 分锁而不是一把全局锁：不同会话的打开仍然并行（那正是把创建挪出循环的目的）。
_open_locks: dict[str, threading.Lock] = {}
_open_locks_guard = threading.Lock()
# 重放仍按 sid 并行。席位登记、认领 SSE、切焦点和删除只在修改共享表时互斥，
# 避免一个线程判断席位空闲后，另一个线程恰好在它上面挂了新流。
_registry_guard = threading.Lock()
_compacting: set[str] = set()


class SessionIdInUse(Exception):
    """新建专用：别的请求抢先占用了候选 id，调用方应换号重试。"""


def _lock_for(sid: str) -> threading.Lock:
    # Windows 的 web 和 WEB 会指向同一个文件，创建前就必须使用同一把锁。
    with _open_locks_guard:
        return _open_locks.setdefault(os.path.normcase(sid), threading.Lock())


def _session_path(sid: str) -> Path:
    """在按 id 加锁后校验磁盘上的实际拼写，防止同一日志产生两个不同的写入者。"""
    path = (state.sessions_dir or Path('.sessions')) / f'{sid}.jsonl'
    if os.name == 'nt' and path.exists() and path.resolve().name != path.name:
        raise HTTPException(409, 'session id must match the spelling in the session list')
    return path

# Web approval：敏感工具（bash/write/edit）执行前推送请求给浏览器，等待人工批准/拒绝。
# 用户不点则 fail-safe 拒绝（防模型永久卡住）。
APPROVAL_TIMEOUT_S = 300

# 工作区在会话创建时定下，之后给已有会话再传 workspace 一律拒绝（两条入口共用一句话：
# 一条是内存里已有 seat，一条是磁盘上有日志但还没建 seat——后者如果"静默忽略"，
# 调用方会以为换成功了，实际工具还在旧根上，属于最坏的一类不一致）
WORKSPACE_FIXED_MESSAGE = ('workspace is fixed when the session is created — '
                           'start a new conversation to use another one')


def _has_workspace_selection(value: str | Path | None) -> bool:
    """判断调用方是否真的给了工作区选择。

    Web 前端清空选择框时会传全空白字符串。工作区判据必须落在去掉空白后的值上，
    否则打开已有会话时会把“没有重新选择”误报成试图换根目录。
    """
    return value is not None and bool(str(value).strip())


def spawn(coro) -> asyncio.Task:
    """创建并登记一个后台任务；完成时自动从注册表移除。"""
    task = asyncio.create_task(coro)
    state.background_tasks.add(task)
    task.add_done_callback(state.background_tasks.discard)
    return task


def approval_for(seat: Seat):
    """生成绑定到某个会话 seat 的 approval 钩子（build_agent 时挂载）。

    Web 并发隔离的关键：审批必须回到"提出请求的那个会话"的浏览器。
    钩子闭包捕获自己的 seat：请求推 seat.queue、等待表存 seat.approvals，
    各会话天然隔离。无活跃流/超时一律 fail-safe 拒绝。
    """
    async def approval(name: str, arguments: dict) -> bool:
        queue = seat.queue
        if queue is None:
            return False  # 该会话当前没有活跃 SSE 流
        aid = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        seat.approvals[aid] = fut
        await queue.put({
            'type': 'approval_request', 'id': aid, 'name': name, 'arguments': arguments,
        })
        try:
            return await asyncio.wait_for(fut, timeout=APPROVAL_TIMEOUT_S)
        except TimeoutError:
            return False
        finally:
            seat.approvals.pop(aid, None)
    return approval


def open_session_seat(sid: str, *, allow_missing: bool,
                      workspace: str | Path | None = None, create_only: bool = False,
                      focus: bool = False) -> Seat:
    """取/建一个会话的 Seat，默认保留焦点，显式切换时在登记的同时更新焦点。

    Seat get-or-create 语义：同一 sid 第二次调用复用已有 Seat（其 agent
    若在跑继续跑、事件日志自然延续），而不是重建——这正是并发隔离的要义：
    两会话并行时各自 Seat 独立，互不销毁。首次调用 adopt 重放日志 =
    恢复该会话的记忆。

    **工作区在创建时定下，之后固定**（2026-09 决策，对齐 DSH：一个对话属于一个文件夹）：

    - 新建会话：用调用方给的 `workspace`（空 = 宿主默认），并**落一条
      `session/workspace` 痕迹事件**——"这个对话属于哪个文件夹"因此成为日志的事实，
      重开/重启都回到同一个地方；
    - 打开已有会话：从日志里读回工作区（`session.workspace()`）；此时**再传 workspace
      一律 400**（`WORKSPACE_FIXED_MESSAGE`）——想换工作区就新建对话（半个对话换了沙箱根，
      前几轮读的是 A、后几轮写的是 B，语义上说不清楚）。两条入口都要拦：内存里已有 seat 的
      那条，以及"磁盘上有日志但还没建 seat"的那条（后者若静默忽略，调用方会以为换成功了）；
    - 老会话（本功能之前建的，日志里没有这条事件）：跟随**宿主默认工作区**，
      并且**不回头改写它的日志**（历史保持原样）。
    """
    validate_sid(sid)
    # 打开、删除同一个 id 共用锁。等锁后再检查文件，不能把刚删掉的会话当空白会话重建。
    with _lock_for(sid):
        log_path = _session_path(sid)
        if create_only and sid in state.retired_sids:
            raise SessionIdInUse(sid)
        if not allow_missing and not log_path.exists():
            raise HTTPException(404, f'session {sid!r} not found')
        with _registry_guard:
            seat = state.seats.get(sid)
        if seat is not None:
            if create_only:
                raise SessionIdInUse(sid)
            if _has_workspace_selection(workspace):
                raise HTTPException(400, WORKSPACE_FIXED_MESSAGE)
            # 会话仍在内存时，目录也可能已被移走。只在重新打开空闲会话时检查，
            # 不打断已开始的任务。网络盘的 stat 不能持有所有会话共用的锁。
            if (seat.is_idle() and not seat.args.workspace.is_dir()
                    and _has_workspace_selection(seat.session.workspace())):
                raise _workspace_gone(seat.args.workspace)
        with _registry_guard:
            # 检查期间另一会话可能触发了 LRU 释放，此时重新从日志创建。
            if seat is not None and state.seats.get(sid) is seat:
                seat.last_used = time.monotonic()
                seat.evicted = []
                if focus:
                    _focus(seat)
                return seat
        return _create_seat(sid, log_path=log_path, create_only=create_only,
                            workspace=workspace, focus=focus)


def _create_seat(sid: str, *, log_path: Path, create_only: bool,
                 workspace: str | Path | None, focus: bool) -> Seat:
    """真正创建席位——**只在 `open_session_seat` 的按 sid 锁内调用**。"""
    is_new = not log_path.exists()
    if is_new:
        # 先校验再建文件。目录无效时，列表中不能留下一个从未创建成功的空会话。
        resolved = resolve_new_workspace(workspace)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            log_path.touch(exist_ok=False)
        except FileExistsError:
            # 刚刚被别的进程抢先建了：当**已有会话**处理（我们不知道它记的工作区，
            # 也不会拿自己的 workspace 去覆盖它——那正是"静默换根"）
            is_new = False
    if not is_new and create_only:
        # 同秒的新建请求可能同时选中这个 id，此时只能换号，不能复用赢家的会话。
        raise SessionIdInUse(sid)
    if not is_new and _has_workspace_selection(workspace):
        raise HTTPException(400, WORKSPACE_FIXED_MESSAGE)
    session = Session(id=sid)
    if log_path.exists():
        # 跳过流式帧（issue #46 ③）：老日志里帧占 98.9%，而它们不是状态
        session = Session.from_path(log_path, sid)
    session.bind_store(log_path)  # 追加式实时落盘（没有状态不进日志）
    # 崩溃/被 kill 留下的"悬空工具调用"在这里自愈：不修的话模型记忆里会留下
    # "请求了工具却没有结果"的 assistant 消息，之后每次发送都是 400（见 state/recovery.py）
    repaired = repair_dangling_tool_calls(session)
    if repaired:
        print(f'[repair] session {sid}: {len(repaired)} dangling tool call(s) repaired',
              flush=True)
    if not is_new:
        resolved = _resolve_seat_workspace(session.workspace())
    if is_new:
        # 空文件已在上面原子占坑时建好（列表可见、可切换——"会话存在 = 有文件"）
        # source 用**去掉空白后**是否还有内容来判断：前端清空输入框提交的空串等于"没选"，
        # 记成 'user' 会让日后分不清"用户选的"与"跟随默认"（判据要落在同一个表示上）
        session.append('session/workspace', {
            'workspace': str(resolved),
            'source': 'user' if str(workspace or '').strip() else 'default',
        })
    seat = Seat(sid, session, _args_for_workspace(resolved), None)
    seat.last_used = time.monotonic()
    hooks = Hooks()
    hooks.approval = approval_for(seat)   # Web 版确认：弹本会话的批准/拒绝
    seat.agent = build_agent(session, seat.args, None, hooks=hooks)
    # **建完 agent 才登记**：创建现在跑在线程池里，而事件循环仍在服务——先登记的话，
    # 别的请求会查到"已登记但 agent 还是 None"的席位（`/chat` 里那句 assert 会 500）。
    # 审批钩子闭包引用的是 `seat` 对象本身，不依赖注册；审批只会在回合开始后触发。
    # 新建席位之后再看要不要冷却释放（issue #46 ①）：**只在这里触发**，不搞后台任务——
    # "打开新会话"正是常驻席位增长的那一刻，在这里收口最简单也最好测。
    # `keep` 传 sid（刚建的这个）与焦点会话：前端正在看的那个绝不能放。
    #
    # **返回值必须留住**（issue #54 ②）：回收曾经是静默的——被释放的标签页只会在下一次请求时
    # 撞上 `not open — switch to it first`，而不知道为什么。记到刚建的这个 seat 上，路由就能
    # 回给前端（"该会话已释放，点击重开"）。上限从宿主参数取，缺省回退到模块常量。
    # `--max-open-seats` 未给或给 0 → 用模块缺省（**不能**把 0 当'上限为零'：
    # 那会把所有席位都踢掉，正好与本节的目的相反）
    # 0/None = 用代码缺省；**负数必须夹到 1**——否则 `while len(seats) > limit` 会
    # 把所有空闲席位逐个踢到只剩 `keep` 与焦点（自查发现的边界 bug）
    configured = getattr(getattr(state, 'args', None), 'max_open_seats', None)
    limit = max(1, configured) if configured else MAX_OPEN_SEATS
    with _registry_guard:
        state.seats[sid] = seat
        seat.evicted = evict_idle_seats(keep=sid, max_open=limit)
        if focus:
            _focus(seat)
    return seat


def _can_release(seat: Seat) -> bool:
    """前台回合可以先结束，后台工具收尾时仍需向这份日志追加结果。"""
    return seat.sid not in _compacting and seat.is_idle() and (seat.agent is None or not any(
        job.status in (RUNNING, STOPPING) for job in seat.agent.jobs.list_for(seat.sid)
    ))


def try_begin_compaction(sid: str, seat: Seat | None = None) -> bool:
    """手动压缩要与释放、删除、聊天共用同一把锁，保证同一会话只有一方能改日志。"""
    with _registry_guard:
        if sid in _compacting:
            return False
        if seat is not None and (state.seats.get(sid) is not seat or not seat.is_idle()):
            return False
        _compacting.add(sid)
        return True


def end_compaction(sid: str) -> None:
    with _registry_guard:
        _compacting.discard(sid)


def session_activity() -> dict[str, str]:
    """只投影占用前台的席位。其他页面只能看状态，审批参数与流仍由发起页持有。"""
    active: dict[str, str] = {}
    with _registry_guard:
        for sid, seat in state.seats.items():
            if sid in _compacting:
                active[sid] = 'compacting'
            elif seat.approvals:
                active[sid] = 'approval'
            elif not seat.is_idle():
                active[sid] = 'running'
    return active


def claim_stream(seat: Seat, queue: asyncio.Queue) -> None:
    """每个会话只允许一个活跃流。第二个请求不能接管第一个请求的审批队列。"""
    with _registry_guard:
        if state.seats.get(seat.sid) is not seat:
            raise HTTPException(409, 'session was closed — reopen it first')
        if seat.sid in _compacting:
            raise HTTPException(409, 'compaction already in progress for this session')
        if not seat.is_idle():
            raise HTTPException(409, 'session already has an active chat — use /steer instead')
        seat.queue = queue


def evict_idle_seats(keep: str, *, max_open: int = MAX_OPEN_SEATS) -> list[str]:
    """把常驻席位收敛到 `max_open` 以内，返回被释放的 sid 列表（issue #46 ①）。

    判据（顺序很重要）：

    1. **只释放空闲席位**（`Seat.is_idle()`：不在跑 / 无 SSE 流 / 无待审批）——
       释放 = 丢掉整个 Seat 的内存状态，正在跑的回合绝不能被拔掉；
    2. **永远保留** `keep` 与 `state.current_sid`（前端正在看的那个）；
    3. 还超就按 `last_used` **最久没用过的先释放**（LRU 式，粗粒度）。

    释放是安全的：日志是唯一事实源，磁盘 ≥ 内存（不变式③），重开时 `open_session_seat`
    会重新 adopt 重放——"记忆"因此不丢，丢的只是内存里的那份缓存。
    """
    released: list[str] = []
    protected = {keep, state.current_sid}
    while len(state.seats) > max_open:
        candidates = [seat for seat in state.seats.values()
                      if seat.sid not in protected and _can_release(seat)]
        if not candidates:
            break                     # 全是活跃/受保护的：宁可超编，也不拔进行中的回合
        victim = min(candidates, key=lambda seat: seat.last_used)
        state.seats.pop(victim.sid, None)
        released.append(victim.sid)
    return released


def _args_for_workspace(workspace: Path) -> argparse.Namespace:
    """复制宿主装配参数并把 workspace 换成这个会话的（其余宿主级，逐字段继承）。

    为什么复制而不是就地改 `state.args.workspace`：宿主默认工作区要留给**后面新建**的
    对话继续当默认值，改它会把"默认"变成"最近一个会话的工作区"。
    """
    assert state.args is not None  # init_web 已初始化（调用方 _check_init 保证）
    return argparse.Namespace(**{**vars(state.args), 'workspace': workspace})


def _workspace_gone(path: Path) -> HTTPException:
    return HTTPException(409, f"this session's workspace is gone: {path} — "
                         "restore it, or start a new conversation in another workspace")


def resolve_new_workspace(workspace: str | Path | None) -> Path:
    """预检和创建共用同一条选择规则。预检不分配会话，创建时仍需重新检查。"""
    assert state.args is not None
    try:
        return resolve_workspace(workspace, default=state.args.workspace)
    except (ValueError, RuntimeError, OSError) as error:
        raise HTTPException(400, str(error)) from error


def _resolve_seat_workspace(logged: str | None) -> Path:
    """恢复已有会话的工作区：日志记录 → 宿主默认。

    日志里记着的工作区**必须仍然存在**，否则响亮报错：静默回退到宿主默认会让工具
    指向另一个项目，而模型以为自己还在这个对话原来的目录里——那是"看起来正常、
    实际读了别的仓库"的最坏情况。用户有两条出路：恢复那个目录，或删掉这个会话。

    **判据落在"去掉空白后"的值上**（写入侧记 `source` 时就是同一个表示）：空白不是路径，
    只可能是手改坏/写坏的记录，按"**没记录过**"处理（跟随宿主默认）——否则
    `normalize_recorded_workspace('   ')` 会把空白折叠成**进程 cwd**，于是"日志说了一个
    目录、工具却跑在 cwd"这种最坏的不一致就被静默放行了（review 逮到的正是这条）。
    """
    recorded_text = str(logged or '').strip()
    if recorded_text:
        # 日志里记的应该是绝对路径（我们自己写的），但手改过的日志可能有相对路径/`~`——
        # 走 `normalize_recorded_workspace`（**与列表同一处实现**，这条判据不写第二遍）
        try:
            recorded = normalize_recorded_workspace(recorded_text)
        except (ValueError, RuntimeError, OSError) as error:
            raise _workspace_gone(Path(recorded_text)) from error
        if not recorded.is_dir():
            raise _workspace_gone(recorded)
        return recorded
    return resolve_new_workspace(None)


def _focus(seat: Seat) -> None:
    """三处焦点别名一起更新，切换和删除当前会话共用同一份逻辑。"""
    state.session = seat.session
    state.agent = seat.agent
    state.current_sid = seat.sid


def open_session(sid: str, *, allow_missing: bool,
                 workspace: str | Path | None = None, create_only: bool = False) -> dict:
    """打开/切换到会话：Seat get-or-create + 设置焦点别名，返回该会话的完整投影。"""
    seat = open_session_seat(sid, allow_missing=allow_missing, workspace=workspace,
                             create_only=create_only, focus=True)
    return {**session_snapshot(seat), 'evicted': list(seat.evicted)}


def session_snapshot(seat: Seat) -> dict:
    """切换与只读刷新共用投影。先看活动状态，即使投影期间结束，观察页也会再刷新一次。"""
    return {
        'id': seat.sid,
        'activity': session_activity().get(seat.sid),
        'workspace': str(seat.args.workspace),     # 本会话的工作区（顶栏/相对路径显示用）
        'history': history_payloads(seat.session),
        'last_issue': last_turn_issue(seat.session),
        'todos': fold_todos(seat.session) or [],   # 当前 todo 投影：切换会话时恢复 dock
        'queue': queue_rows(seat.agent),           # 待处理队列投影：切换会话时恢复队列区
        'context': context_payload(seat.session),  # 上下文占用：切换会话时恢复圆环
    }


def validate_sid(sid: str) -> None:
    """会话 id 只允许安全字符（防路径穿越：.sessions/../.env 之类）。"""
    if (not isinstance(sid, str) or not sid.strip() or sid != Path(sid).name
            or '..' in sid or '\\' in sid or '\0' in sid):
        raise HTTPException(400, f'invalid session id: {sid!r}')


def delete_session_file(sid: str, *, switch_if_active: bool) -> dict | None:
    """删除空闲会话。若焦点会话没有可接替的席位，返回 None 让路由在锁外新建。

    同一 id 的打开与删除互斥，检查空闲、删文件、清席位和切焦点也需一次完成。
    先删文件再切焦点，文件被占用等异常不会让浏览器突然切到别处。
    """
    directory = state.sessions_dir or Path('.sessions')
    with _lock_for(sid), _registry_guard:
        path = _session_path(sid)
        active = sid == state.current_sid
        if active and not switch_if_active:
            raise HTTPException(400, 'cannot delete the active session — switch away first')
        seat = state.seats.get(sid)
        if seat is not None and not _can_release(seat):
            raise HTTPException(409, 'cannot delete a busy session')
        if not path.is_file():
            raise HTTPException(404, f'session {sid!r} not found')
        replacement = None
        if active:
            # 优先复用最近打开的有效工作区。不要为了删除一个会话而重放其他大日志。
            replacement = max(
                (other for other in state.seats.values()
                 if other.sid != sid and (directory / f'{other.sid}.jsonl').is_file()
                 and Path(other.args.workspace).is_dir()),
                key=lambda other: other.last_used, default=None,
            )
            if replacement is None:
                return None
        path.unlink()
        # 另一页可能还在给刚删除的会话发消息。即使它要求日志必须存在，
        # 同秒复用编号也会把消息送给新工作区。只需保留当前秒内退役的编号。
        base = f'web-{int(time.time())}'
        state.retired_sids = {key for key in state.retired_sids if key == base or key.startswith(base + '-')}
        if sid == base or sid.startswith(base + '-'):
            state.retired_sids.add(sid)
        state.seats.pop(sid, None)
        if replacement is not None:
            _focus(replacement)
        return {'deleted': sid, 'current_sid': state.current_sid}


def append_auto_title_if_current(seat: Seat, title: str) -> None:
    """标题生成期间，用户可能已经手动改名、删除会话或重开同名会话。"""
    with _registry_guard:
        if state.seats.get(seat.sid) is not seat:
            return
        if seat.session.count_events('session/title'):
            return
        seat.session.append('session/title', {'title': title, 'source': 'auto'})


def scan_sessions(*, only: set[str] | None = None) -> list[dict]:
    """扫描会话目录：id / 事件数 / 更新时间 / 标题 / 首条用户消息摘要 / 工作区 + 工作区是否还在。

    行扫描**不是这里写的**：`values/persistence.py` 的 `scan_log` 是唯一一份实现，
    召回 L0（`app/recall.py:_scan_one`）也调它——所以两边的"事件数 / 用户话数 / 回合数 /
    标题 / 工作区"是同一套口径，且对 JSON 分隔符不敏感（旧实现靠 `'"type": "..."'`
    字面量匹配，紧凑日志会静默少数）。

    标题 = 最后一条 session/title 事件的 title（user 手动 > auto 自动，按追加顺序后者覆盖）；
    无标题事件时列表显示首条 user/message 摘要作为 fallback（对齐 harness 的三级来源）。
    工作区同理取最后一条 `session/workspace`（后写覆盖前写）；没有（或记录是空白）就报
    宿主默认，所以这一栏不会空着。

    **`workspace_ok` 是给前端的一栏诚实信息**：`workspace` 是"这个对话记着哪个目录"，
    而目录可能已经不存在——那种会话切过去会被 seat 拒掉（409）。所以列表同时给出
    `is_dir()` 的结果，前端就能提前显示"工作区已失效"，而不是把死路径当成"实际会用哪个目录"。
    """
    # 没记录工作区的旧会话显示**宿主默认的绝对路径**（`--workspace .` 要解析成实际目录：
    # 前端拿它做相对路径显示的前缀，给个 "." 会对不上任何消息里的绝对路径）
    default_workspace = (str(Path(state.args.workspace).expanduser().resolve())
                         if state.args is not None else '')
    items: list[dict] = []
    # 同项目的会话往往很多。单次列表请求只解析、探测一次同一路径，
    # 下次请求仍会检查目录是否被移走或恢复。
    workspaces: dict[str, tuple[str, bool]] = {}
    paths = (state.sessions_dir or Path('.sessions')).glob('*.jsonl')
    # 先筛再排序，只以服务端列出的项目为准，不用查询参数构造文件路径。
    for path in sorted(path for path in paths if only is None or path.stem in only):
        # 与召回共用扫描规则。按日志中的替换操作排除压缩点，标记只用于兼容旧记录。
        try:
            stat = path.stat()
            scan = scan_log(path, checkpoint_mark=CHECKPOINT_MARK, version=LogVersion.of(stat))
            updated = stat.st_mtime
        except FileNotFoundError:
            # 列目录与读日志之间，另一个标签页可能已经删掉了这条会话。
            continue
        except (OSError, UnicodeDecodeError) as error:
            # 并发追加可能刚写到半行或半个字符。保留原文件，下次请求再试。
            log.warning('暂时无法读取会话 %s，跳过该项：%s', path.name, error)
            continue
        # 归一化走 `normalize_recorded_workspace`：列表与 seat 必须**同一条规则**
        # （否则"列表显示 rel-ws、工具在 <cwd>/rel-ws"这类不一致最难查）；解析失败
        # （坏路径/循环链接）就退回原字符串——列表只是信息，不该因一条坏记录整页报错。
        # 空白记录按"没记录"处理，与 seat 侧的判据一致（空白折叠成 cwd 是错的）
        if scan.workspace not in workspaces:
            effective = scan.workspace or default_workspace
            try:
                if scan.workspace:
                    effective = str(normalize_recorded_workspace(scan.workspace))
                ok = bool(effective) and Path(effective).is_dir()
            except (ValueError, RuntimeError, OSError):
                ok = False
            workspaces[scan.workspace] = effective, ok
        effective, workspace_ok = workspaces[scan.workspace]
        items.append({
            'id': path.stem,
            'events': scan.events,
            'updated': updated,
            'title': scan.title or None,
            'title_source': scan.title_source or None,
            'summary': scan.title or scan.summary or '(empty)',  # 标题优先，摘要兜底
            'workspace': effective,                    # 没记录过 = 跟随宿主默认
            'workspace_ok': workspace_ok,
        })
    items.sort(key=lambda item: item['updated'], reverse=True)
    return items


def append_open_title(sid: str, title: str) -> bool:
    """常驻席位可能有监听器把事件推给 asyncio.Queue，追加必须留在事件循环。"""
    with _registry_guard:
        seat = state.seats.get(sid)
        if seat is None:
            return False
        seat.session.append('session/title', {'title': title, 'source': 'user'})
        return True


def append_cold_title(sid: str, title: str) -> bool:
    """在线程池重放尚未打开的日志。若等待期间它已被打开，交回事件循环处理。"""
    with _lock_for(sid):
        with _registry_guard:
            if sid in state.seats:
                return False
        path = _session_path(sid)
        if not path.exists():
            raise HTTPException(404, f'session {sid!r} not found')
        # 只锁住这一条日志。重放时别的会话仍可切换或开始聊天。
        temp = Session.from_path(path, sid)
        temp.bind_store(path)
        temp.append('session/title', {'title': title, 'source': 'user'})
        return True

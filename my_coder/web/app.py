"""Web 宿主：FastAPI 路由声明 + 装配 + 命令行入口。

架构：UI 是日志投影的第二个渲染器——复用现有框架（Session/Agent/build_tools/loop
一行不改），`session.on_event` 订阅事件，经 `asyncio.Queue` 桥接成 SSE 流推给浏览器。
CLI 是终端投影，Web 是 DOM 投影，同一份日志。

功能：多会话（左侧栏列出 `.sessions/*.jsonl`，可新建/切换/删除/改名）+ **每个对话
自己的工作区**（新建时选，写进日志，见 `app/workspace.py` 与 `/sessions/new`）+ 自动会话标题
（对齐 harness session-title 的三级来源）+ 流式输出 + 思考折叠 + 工具卡片（变体图标/
状态点/摘要，仿 harness ui-tool）+ Markdown 渲染 + approval 按钮（钩子推送
approval_request 到 SSE，浏览器批准/拒绝）。

**这个文件只管路由与装配**：状态在 `state.py`、会话/seat 生命周期在 `sessions.py`、
自动起名在 `titles.py`、投影在 `payload.py`——993 行的单文件里这四件事互相纠缠，
改一处要在千行里找上下文（拆分清单见 `web/__init__.py` 的模块表）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections.abc import AsyncIterable, Callable
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from ..app.compaction import run_compaction, select_compact_range
from ..app.constants import READONLY_CLOSE_AT, READONLY_NUDGE_AT
from ..app.factory import load_env, require_api_key
from .payload import event_to_payload, first_text_of, queue_rows
from .sessions import (
    SessionIdInUse,
    append_cold_title,
    append_open_title,
    claim_stream,
    delete_session_file,
    open_session,
    open_session_seat,
    resolve_new_workspace,
    scan_sessions,
    session_activity,
    session_snapshot,
    spawn,
    validate_sid,
)
from .sessions import end_compaction as _end_compaction
from .sessions import try_begin_compaction as _try_begin_compaction
from .state import state
from .titles import auto_title, clean_title, first_user_message_just_landed

# 仓库根 = 包上两级（`my_coder/web/app.py` → `my_coder/web` → `my_coder` → 根）：
# 静态资源（web/）与 .env 都在仓库根。**拆包时这里最容易算错**，手测清单第一条就是它。
_ROOT = Path(__file__).resolve().parents[2]


class _UIFiles(StaticFiles):
    """更新后先核对入口，内容带哈希的资源允许直接复用。"""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            # HTML 引用的一组文件名随构建改变。若浏览器猜测它仍新鲜，就会请求已经移除的包。
            hashed = re.search(r'\.[a-f0-9]{8}\.[^.]+$', Path(path).name)
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable' if hashed else 'no-cache'
        return response


app = FastAPI(title='MyCoder web')
# 保留早期演示客户端使用的模拟接口。当前前端直接消费 /chat 的事件流。
from .anthropic import router as _anthropic_router  # noqa: E402 - 循环导入约束下放在 app 之后

app.include_router(_anthropic_router)
# 前端依赖（marked / DOMPurify 本地 vendor，免 CDN）
app.mount('/vendor', StaticFiles(directory=_ROOT / 'web' / 'vendor'), name='vendor')

# 新版前端（组件化，视觉层 fork 自 deepseek-ai/chat-demo）：`pnpm build` 的产物在
# `web/ui/dist`，整目录挂到 /ui。**运行期零构建、零 Node**（产物入库）；没构建过就
# 给一条明确指引，而不是 404 到别的东西上。
_UI_DIST = _ROOT / 'web' / 'ui' / 'dist'
if (_UI_DIST / 'index.html').is_file():
    app.mount('/ui', _UIFiles(directory=_UI_DIST, html=True), name='ui')
else:
    @app.get('/ui')
    @app.get('/ui/{rest:path}')
    def ui_not_built(rest: str = '') -> Response:
        return Response(
            'web/ui/dist 还没构建。跑一下：cd web/ui && pnpm install && pnpm build\n',
            status_code=404, media_type='text/plain; charset=utf-8')

DONE_MARKER = object()


async def _offload(function, /, *args, **kwargs):
    """把**同步重活**挪出事件循环（issue #54 ③）。

    判据：`async def` 路由里**任何**可能花上毫秒级以上 CPU/IO 的同步调用（重放日志、
    全文件扫描、压缩选区）都必须经它执行。否则那段时间**整个循环停摆**——别的会话的
    SSE、审批、心跳全部排队（"并行"变成"排队"，实测打开大会话 0.5–0.6 s）。

    注意：被卸载的函数会在**线程池线程**里创建/改动对象（Session/Seat/agent），
    之后仍只在事件循环线程里使用——没有并发访问，所以不需要锁；这条前提别破坏。
    """
    return await run_in_threadpool(function, *args, **kwargs)


def _check_init() -> None:
    if state.session is None or state.agent is None:
        raise HTTPException(503, 'web session not initialized')


async def _json_object(request: Request, *, allow_empty: bool = False) -> dict:
    """只有旧版的新建、压缩入口允许省略请求体，传入内容时各入口都要求 JSON 对象。"""
    raw = await request.body()
    if allow_empty and not raw:
        return {}
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise HTTPException(400, 'invalid JSON body') from error
    if not isinstance(body, dict):
        raise HTTPException(400, 'body must be a JSON object')
    return body


def init_web(workspace: Path, fake: bool = False, model: str = 'deepseek-v4-flash',
             sessions_dir: Path | None = None, sid: str = 'web',
             compact_at: int | None = None, max_open_seats: int = 0,
             readonly_nudge: int = READONLY_NUDGE_AT,
             readonly_close: int = READONLY_CLOSE_AT,
             no_convergence: bool = False) -> None:
    """初始化宿主状态（测试可注入 workspace / fake / sessions_dir / compact_at 等）。

    `workspace` 是**默认**工作区：新建对话没指定工作区时用它。每个对话的工作区存在
    自己的 Seat 上（`Seat.args.workspace`），并在创建时落一条 `session/workspace` 事件。

    这里的参数就是**宿主级装配参数模板**，会被每个 Seat 逐字段继承（`_args_for_workspace`）：

    - `max_open_seats`：常驻席位上限（0 = 用代码缺省 `MAX_OPEN_SEATS`；负数在
      `sessions._create_seat` 里夹到 1）
    - `readonly_nudge` / `readonly_close` / `no_convergence`：工具收敛的三个开关，
      语义与 `cli.py` 同名参数完全一致（0 = 关这一层）；它们经 `app.factory._progress_policy`
      变成每回合的 `ProgressPolicy`

    **必须有入口把 CLI 解析出来的值传进来**——否则参数看着存在、运行时却永远取默认
    （`main()` 曾经漏传这四个，是"命令行有、行为不对"的一类缺口）。

    Seat 注册表是宿主级缓存：每次 init_web 都清空重来（`state.reset`）——测试每个用例
    用独立 sessions_dir，若不清空，旧目录的 seat（同 sid，如 'web'）会被复用，把上个
    会话的内存日志带进新初始化。
    """
    # 缺少密钥时不要创建空日志，更不能为了诊断配置先改写历史会话。
    if not fake:
        require_api_key()
    sessions_dir = Path(sessions_dir or '.sessions')
    state.reset(sessions_dir, argparse.Namespace(
        fake=fake, model=model, workspace=workspace, hide_reasoning=False,
        # 每个席位会替换 workspace，旧日志的缺省归属仍由宿主启动目录决定。
        default_workspace=Path(workspace).expanduser().resolve(),
        session=sid, sessions=str(sessions_dir), prompt='', resume=False, verbose=False,
        compact_at=compact_at, max_open_seats=max_open_seats,
        readonly_nudge=readonly_nudge, readonly_close=readonly_close,
        no_convergence=no_convergence,
    ))
    open_session(sid, allow_missing=True)


@app.get('/')
def index() -> Response:
    """默认打开组件化前端，未构建时保留旧页面作为可用回退。"""
    if (_UI_DIST / 'index.html').is_file():
        # dist/index.html 的资源路径是相对 `/ui/` 的，直接返回文件会把它们解析到
        # `/static/`，因此这里必须重定向到挂载点。没有构建产物时仍保留旧入口，
        # 方便只运行 Python 的教学环境先查看原页面。
        return RedirectResponse('/ui/', status_code=307)
    return legacy()


@app.get('/legacy')
def legacy() -> FileResponse:
    """保留单文件界面，方便对照两种渲染器对同一份日志的展示。"""
    return FileResponse(_ROOT / 'web' / 'index.html')


@app.get('/meta')
def meta() -> dict:
    """前端元信息：默认工作区 + 相对路径解析基准 + 模型名 + fake 标记。

    `workspace` 是**宿主默认**（`--workspace`）：新建对话不指定工作区时用它，也是
    前端输入框的预填值；每个会话**实际**用哪个工作区由 `/sessions` 与
    `/sessions/*/switch|new` 的响应带回来（工作区可以按对话指定）。
    `cwd` 是服务进程的当前目录：用户输入相对路径时按它解析（与 shell 直觉一致），
    前端拿它给输入框做提示。
    """
    _check_init()
    args = state.args
    assert args is not None  # init_web 已初始化（_check_init 保证）
    return {
        'workspace': str(Path(args.workspace).resolve()),  # 绝对路径，前端剥前缀显示相对路径
        'cwd': str(Path.cwd()),
        'model': args.model,
        'fake': bool(args.fake),
    }


@app.get('/sessions')
def sessions(sid: Annotated[list[str] | None, Query()] = None) -> list[dict]:
    """首屏列出全部会话。收到跨页变更时只需读取涉及的几份摘要。"""
    _check_init()
    return scan_sessions(only=set(sid) if sid is not None else None)


@app.get('/sessions/activity')
async def active_sessions() -> dict[str, str]:
    """跨页面观察正在运行的会话。只读常驻席位，不重扫历史，也不切换焦点。"""
    _check_init()
    return session_activity()


@app.post('/workspaces/resolve')
async def check_workspace(request: Request) -> dict:
    """只在用户确认路径时解析，不创建目录、日志或席位，也不切换全局焦点。"""
    _check_init()
    workspace = (await _json_object(request)).get('workspace')
    if not isinstance(workspace, str):
        raise HTTPException(400, 'workspace must be a string')
    path = await _offload(resolve_new_workspace, workspace)
    return {'workspace': str(path)}


@app.post('/sessions/new')
async def new_session(request: Request) -> dict:
    """新建会话并切换；可选 `{"workspace": "<目录>"}` 指定这个对话的工作区。

    - 不带 body（旧前端/测试）→ 用宿主默认工作区；
    - 带 `workspace`：必须是**字符串**（别的类型直接 400，不做隐式 `str()`），
      只校验"存在 + 是目录"（策略见 `app/workspace.py`），校验失败 400 并说明原因；
    - id 在同秒内保证唯一（`web-<ts>`，撞了就加 `-2`/`-3`…）：两个对话被塞进同一个
      sid 会**静默复用**上一个会话，而工作区在创建时固定——撞车时第二次选择还会被
      "workspace is fixed" 拒掉，看起来像功能坏了。
    """
    _check_init()
    body = await _json_object(request, allow_empty=True)
    workspace = body.get('workspace')
    if 'workspace' in body and not isinstance(workspace, str):
        raise HTTPException(400, 'workspace must be a string')
    # 重放 + 历史投影都在里面（大会话 0.5–0.6 s）：挪出循环，别卡住别的会话
    while True:
        try:
            return await _offload(open_session, _fresh_sid(), allow_missing=True,
                                  workspace=workspace, create_only=True)
        except SessionIdInUse:
            # 同一秒两个请求可能在进入线程池前拿到了同一个候选 id。
            continue


def _fresh_sid() -> str:
    """`web-<秒级时间戳>`，同秒撞车就顺延 `-2`/`-3`…（会话 id = 日志文件名）。

    判据同时看**磁盘文件**与**内存里的 seat**：只看文件时，"文件刚被删掉但 seat 还在"
    或"另一个 worker 已经建了 seat 但文件还没落盘"都可能选出一个已在用的 id，
    而 `open_session_seat` 命中已有 seat 会**静默复用**它（响应与真实座位的工作区对不上）。
    真正防并发的是 `open_session_seat` 里的 `exist_ok=False` 原子占坑，这里只是把
    两条已知来源都躲开。
    """
    directory = state.sessions_dir or Path('.sessions')
    base = f'web-{int(time.time())}'
    index = 1
    while True:
        candidate = base if index == 1 else f'{base}-{index}'
        if (candidate not in state.seats and candidate not in state.retired_sids
                and not (directory / f'{candidate}.jsonl').exists()):
            return candidate
        index += 1


@app.post('/sessions/{sid}/switch')
def switch_session(sid: str) -> dict:
    """切换到已有会话（重放日志 = 恢复该会话的记忆）。"""
    _check_init()
    validate_sid(sid)
    return open_session(sid, allow_missing=False)


@app.post('/sessions/{sid}/delete')
def delete_session(sid: str, switch_if_active: bool = False) -> dict:
    """默认拒删当前会话。显式允许切换时，先确保删除后仍有可用的焦点席位。"""
    _check_init()
    validate_sid(sid)
    result = delete_session_file(sid, switch_if_active=switch_if_active)
    if result is None:
        # 删除最后一个可用会话。新建成功后重新检查原席位，不能误删期间刚开始的回合。
        while True:
            try:
                open_session_seat(_fresh_sid(), allow_missing=True, create_only=True)
                break
            except SessionIdInUse:
                continue
        result = delete_session_file(sid, switch_if_active=switch_if_active)
        if result is None:
            raise HTTPException(409, 'no available session to switch to')
    return result


@app.post('/sessions/{sid}/title')
async def session_title(sid: str, request: Request) -> dict:
    """手动改名：校验后 append session/title（source='user'），覆盖自动标题。

    目标会话不要求是当前会话（列表里改任意会话名）；标题即日志投影。
    """
    _check_init()
    validate_sid(sid)
    body = await _json_object(request)
    if not isinstance(body.get('title'), str):
        raise HTTPException(400, 'title must be a string')
    title = clean_title(body['title'])
    if not title:
        raise HTTPException(400, 'title must not be empty')
    # 列表里的任意会话都能改名。冷日志的重放不应挡住其他对话的流式输出。
    while not append_open_title(sid, title):
        if await _offload(append_cold_title, sid, title):
            break
    return {'id': sid, 'title': title, 'source': 'user'}


@app.get('/history')
def history(sid: str | None = None) -> dict:
    """指定会话的历史消息 + 当前 todo 投影（页面加载/刷新时恢复 UI）。

    query ?sid= 可选：缺省 = 全局焦点会话（旧前端/测试不带 sid 也能跑）；
    多标签页并行时前端带自己看的 sid，各取各的 Seat。
    """
    _check_init()
    target_sid = sid or state.current_sid
    seat = state.seats.get(target_sid)
    if seat is None:
        raise HTTPException(404, f'session {target_sid!r} not open — switch to it first')
    return session_snapshot(seat)


class _ChatResponse(StreamingResponse):
    """覆盖从发响应头到最后一帧的整个生命周期，断线时归还会话的流。"""

    def __init__(self, stream: AsyncIterable[str], release: Callable[[], None]) -> None:
        super().__init__(stream, media_type='text/event-stream')
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # 发送响应头时连接就可能已断。此时生成器还没开始迭代，它的 finally 根本不会执行。
            self._release()


@app.post('/chat')
async def chat(request: Request) -> StreamingResponse:
    """发起一轮对话并以 SSE 流返回事件；客户端断开即取消该会话 agent。

    body.sid 可选：缺省 = 全局焦点会话（旧前端/测试不带 sid 也能跑）。
    显式带 sid 时定位到对应 seat——两会话各开一条 SSE 流，互不干扰。
    新版前端传 require_existing=true，只允许向已创建的会话发送消息。
    """
    _check_init()
    assert state.session is not None and state.agent is not None  # 初始化后必有焦点 seat
    body = await _json_object(request)
    message = body.get('message')
    if not isinstance(message, str) or not message.strip():
        raise HTTPException(400, 'message must not be empty')
    message = message.strip()
    require_existing = body.get('require_existing', False)
    if not isinstance(require_existing, bool):
        raise HTTPException(400, 'require_existing must be a boolean')
    if require_existing and 'sid' not in body:
        raise HTTPException(400, 'sid is required when require_existing is true')
    sid = body.get('sid', state.current_sid)
    validate_sid(sid)
    request_id = body.get('request_id', '')
    if not isinstance(request_id, str):
        raise HTTPException(400, 'request_id must be a string')
    # 和删除共用按 sid 的锁，连缓存命中也要核实原日志仍在。旧客户端仍可用新 id 首发。
    # 否则另一标签页刚删掉自选工作区的会话，迟到的请求会在宿主默认工作区重建它。
    seat = await _offload(open_session_seat, sid, allow_missing=not require_existing)
    assert seat.agent is not None
    session, agent = seat.session, seat.agent
    # 提交身份（对齐 dsh 的 prompt requestId）：前端铸的 uuid，落到 durable
    # 消息 source 上；前端据此把"本地回显"原子换成真身。
    request_id = request_id.strip()

    queue: asyncio.Queue = asyncio.Queue()
    # 在订阅和创建任务前认领流，避免两个标签页接管同一席位的审批与取消动作。
    claim_stream(seat, queue)
    unsubscribe = session.on_event(lambda event: queue.put_nowait(event))
    # 流式帧（issue #51）：不落日志、只推给这条 SSE 流。返回的退订函数要一起收藏，
    # 否则客户端断开后帧订阅还挂在 Session 上（长命宿主会累积）。
    unsubscribe_stream = session.on_stream(lambda frame: queue.put_nowait(frame))

    # 自动起名：首条用户消息一旦落日志立即触发（不等回合结束——回合可能因
    # approval / 长任务迟迟不结束；标题只依赖第一条消息，尽早起名体验最好）。
    # 对齐 harness：监听 user/message，title 事件是独立小请求。
    title_spawned = {'done': False}

    def _watch_first_user_message(event) -> None:
        if title_spawned['done']:
            return
        if event.type == 'user/message' and first_user_message_just_landed(session):
            title_spawned['done'] = True
            spawn(auto_title(seat, first_text_of(event.data)))

    watch = session.on_event(_watch_first_user_message)

    async def run_agent() -> None:
        try:
            agent.followup(message, rpc_id=request_id)
            await agent.when_idle()
        finally:
            await queue.put(DONE_MARKER)

    task = asyncio.create_task(run_agent())

    def release() -> None:
        # 正常结束、显式关闭迭代器、ASGI 发送失败都汇到这里。旧响应迟到时不能碰新流。
        if seat.queue is not queue:
            return
        try:
            # when_idle 用 shield 保护 driver，只取消等待者停不下模型。若它已正常收尾，
            # 后台任务通知可能已经唤起新回合，不能让上一条响应误杀它。
            if not task.done() and agent.status == 'running':
                agent.cancel()
        finally:
            task.cancel()
            unsubscribe()
            unsubscribe_stream()
            watch()
            seat.queue = None

    async def sse_stream():
        # 队列已在**创建 run_agent 任务之前**同步挂到 seat（见上面的赋值）：生成器是惰性的
        # （首次迭代才执行），审批钩子可能在 SSE 首帧之前就要求人工确认——挂载绝不能晚于
        # 任务创建，否则那段窗口里的审批会被当成"该会话没有活跃流"直接拒绝。
        cur_turn = 0   # 会话事件流的当前回合（turn_start 推进；user_message 帧附上）
        try:
            while True:
                item = await queue.get()
                if item is DONE_MARKER:
                    break
                if isinstance(item, dict):
                    # Web approval 请求（钩子直接放的自定义载荷，非 session 事件）
                    yield f'data: {json.dumps(item, ensure_ascii=False)}\n\n'
                    continue
                payload = event_to_payload(item, session, agent)
                if payload is None:
                    continue
                if payload['type'] == 'turn_start':
                    cur_turn = payload['turn']
                elif payload['type'] == 'user_message':
                    # user/message 事件本身不带 turn（Message 无此字段），
                    # 订阅端按事件顺序知道最近一次 turn_start——补上，
                    # 前端据此画/不画回合分隔线（同回合 steer 不画）
                    payload['turn'] = cur_turn
                yield f'data: {json.dumps(payload, ensure_ascii=False)}\n\n'
        finally:
            release()

    return _ChatResponse(sse_stream(), release)


@app.post('/steer')
async def steer(request: Request) -> dict:
    """运行中插队：把消息塞进当前回合的 next-step 队列（steer，即时生效）。

    与 /chat 的分工：idle 时新开回合走 /chat（followup）；回合进行中
    改方向/加指令走 /steer——消息作为当前回合的下一步处理，事件继续
    沿已打开的 SSE 流推送（回合不结束）。
    前置：该会话的 agent 必须在跑（有活跃对话流）；idle 时用 /chat。
    """
    _check_init()
    assert state.session is not None and state.agent is not None
    body = await _json_object(request)
    message = body.get('message')
    if not isinstance(message, str) or not message.strip():
        raise HTTPException(400, 'message must not be empty')
    message = message.strip()
    sid = body.get('sid', state.current_sid)
    validate_sid(sid)
    seat = state.seats.get(sid)
    if seat is None:
        raise HTTPException(404, f'session {sid!r} not open — switch to it first')
    assert seat.agent is not None
    if seat.queue is None:
        raise HTTPException(409, '会话没有活跃对话流——用 /chat 开新回合')
    if seat.agent.status != 'running':
        # 竞态窗口：回合刚 turn_end、SSE 尚未收尾（DONE 未发）时 queue 还在，
        # 但 agent 已 idle——插队入队后事件会没人读（流即将关闭）。拒绝，
        # 前端会把输入放回，等回合真正结束后走 /chat。
        raise HTTPException(409, 'agent 已空闲——回合即将结束，请稍后用普通消息')
    request_id = body.get('request_id', '')
    if not isinstance(request_id, str):
        raise HTTPException(400, 'request_id must be a string')
    message_id = seat.agent.steer(message, rpc_id=request_id.strip())
    # 返回消息 id + 队列投影：前端把消息画在**消息流尾部**（pending 气泡 +
    # 待处理标记，对齐 DSH 的 pending-steering）——未 claim 的消息还没有 seq
    # 位置，所以恒定贴尾、绝不往流中间插锚点；claim 后 user_message 帧带同
    # 一个 id/rpc_id，气泡就地转正、本地回显在同一次渲染里消失。
    return {
        'ok': True,
        'sid': sid,
        'queued': 'next-step',
        'message_id': message_id,
        'queue': queue_rows(seat.agent),
    }


@app.post('/queue/update')
async def queue_update(request: Request) -> dict:
    """队列项操作（对齐 DSH 的 `session.updateQueue(itemId, QueueAction)`）。

    body: {sid?, item_id, action: {'kind': 'edit'|'remove'|'steer', 'text'?}}
    DSH 的 edit 带 `content: ContentBlock[]`；我们只有文本框，所以收 `text`
    （差异记在 AGENTS.md，语义一致：改的是还没进模型记忆的那条消息）。

    返回 HTTP 200 + `ok`：并发下"那条已经不在了"是**正常收敛**而不是错误
    （它可能刚好被 claim 掉了），与 dsh 的 `session/queue-item-not-found`
    静默收敛一致——前端据此不弹错、只按最新快照重画。
    """
    _check_init()
    body = await _json_object(request)
    item_id = body.get('item_id')
    if not isinstance(item_id, str) or not item_id.strip():
        raise HTTPException(400, 'item_id must not be empty')
    item_id = item_id.strip()
    action = body.get('action')
    action_object = action if isinstance(action, dict) else {}
    kind = action_object.get('kind')
    if kind not in ('edit', 'remove', 'steer'):
        raise HTTPException(400, f'unknown queue action: {kind!r}')
    text = action_object.get('text', '') if kind == 'edit' else ''
    if kind == 'edit' and not isinstance(text, str):
        raise HTTPException(400, 'edit text must be a string')
    if kind == 'edit' and not text.strip():
        raise HTTPException(400, 'edit requires non-empty text')
    sid = body.get('sid', state.current_sid)
    validate_sid(sid)
    seat = state.seats.get(sid)
    if seat is None:
        raise HTTPException(404, f'session {sid!r} not open — switch to it first')
    assert seat.agent is not None
    code = seat.agent.update_queue(item_id, kind, text)
    return {'ok': code == 'ok', 'code': code, 'sid': sid,
            'queue': queue_rows(seat.agent)}


@app.post('/compact')
async def compact(request: Request) -> dict:
    """手动压缩会话：把旧回合折叠成 checkpoint（复用 run_compaction）。

    body.sid 可选（缺省 = 全局焦点会话；无 body 也允许——旧前端/测试
    直接 POST 空体压缩当前会话）。前置校验（对齐 dsh /compact 命令的
    串行语义）：
    - fake 模式拒绝：脚本模型不能生成摘要（自动压缩本来也不挂）
    - agent 运行中拒绝：压缩事务会动 surface，与进行中的回合冲突
    - 无可压段（旧回合不足）→ compacted=False + reason，由前端提示
    """
    _check_init()
    assert state.session is not None and state.agent is not None
    args = state.args
    if args is not None and args.fake:
        raise HTTPException(400, 'fake 模式不支持手动压缩（脚本模型不能生成摘要）')
    body = await _json_object(request, allow_empty=True)
    sid = body.get('sid', state.current_sid)
    validate_sid(sid)
    seat = state.seats.get(sid)
    if seat is None:
        raise HTTPException(404, f'session {sid!r} not open — switch to it first')
    assert seat.agent is not None
    agent = seat.agent
    if agent.status != 'idle':
        raise HTTPException(409, 'agent 正在运行——回合结束后再压缩')
    if select_compact_range(seat.session, keep_turns=1) is None:
        return {'compacted': False, 'reason': '没有可压缩的旧回合'}
    if not _try_begin_compaction(sid, seat):
        raise HTTPException(409, 'session is closed or busy — retry compaction later')
    try:
        ok = await run_compaction(
            seat.session, agent.llm, keep_turns=1,
            # 兜底顺序：会话装配参数 → 宿主参数。都给不出就让 llm 层用自己的默认，
            # 不要把一个空 model 直接发出去（那会是 400）。
            model=(agent.options.get('model')
                   or (state.args.model if state.args is not None else '') or ''),
        )
    finally:
        _end_compaction(sid)
    return {'compacted': ok,
            'reason': '压缩完成' if ok else '压缩未完成（摘要生成失败或摘要未通过校验）'}


@app.post('/approval/respond')
async def approval_respond(request: Request) -> dict:
    """浏览器对 approval 请求的响应：批准（true）或拒绝（false），唤醒钩子。

    aid 在各 seat 的 approvals 里查（并发：每个会话的审批表独立，按 aid 唯一）。
    """
    body = await _json_object(request)
    aid = body.get('id')
    approved = body.get('approved')
    if not isinstance(aid, str) or not aid.strip():
        raise HTTPException(400, 'id must be a non-empty string')
    # 非空字符串 "false" 的真值是 True。人工授权只能接收明确的 JSON 布尔值。
    if not isinstance(approved, bool):
        raise HTTPException(400, 'approved must be a boolean')
    for seat in list(state.seats.values()):
        fut = seat.approvals.get(aid)
        if fut is not None:
            if not fut.done():
                fut.set_result(approved)
            return {'ok': True, 'sid': seat.sid}
    raise HTTPException(404, f'unknown approval id {aid!r}')


def main() -> None:
    parser = argparse.ArgumentParser(description='MyCoder Web UI (DeepSeek-style chat)')
    parser.add_argument('--workspace', type=Path, required=True,
                        help='default workspace root — new conversations use it unless they '
                             'pick another one (tools may only read/write inside the '
                             'conversation\'s workspace)')
    parser.add_argument('--fake', action='store_true', help='offline scripted model (architecture demo)')
    parser.add_argument('--model', default='deepseek-v4-flash', help='model id for the OpenAI-compatible API')
    parser.add_argument('--host', default='127.0.0.1', help='bind host (default 127.0.0.1)')
    parser.add_argument('--port', default=8000, type=int, help='bind port (default 8000)')
    parser.add_argument('--max-open-seats', type=int, default=0, metavar='N',
                        help='常驻席位上限（LRU 释放空闲席位；0 = 用代码缺省 3）（issue #54 ②）')
    parser.add_argument('--readonly-nudge', type=int, default=READONLY_NUDGE_AT, metavar='N',
                        help='nudge after N consecutive read-only calls (0 = off)')
    parser.add_argument('--readonly-close', type=int, default=READONLY_CLOSE_AT, metavar='N',
                        help='force a text-only closing step after N read-only calls (0 = off)')
    parser.add_argument('--no-convergence', action='store_true',
                        help='disable the read-only convergence pressure entirely')
    parser.add_argument('--compact-at', type=int, default=None, metavar='TOKENS',
                        help='auto-compact when the routed context exceeds TOKENS '
                             '(deepseek-v4 window is 1M; default off)')
    args = parser.parse_args()
    load_env(_ROOT / '.env')  # 与 CLI 一致：注入 .env 的 API key
    # 四个运行时开关必须在这里显式传进去：init_web 不会去读 argparse 的 Namespace
    # （CLI 与 Web 各自解析，装配参数模板由宿主显式交出），漏传 = 运行永远取默认。
    init_web(args.workspace, fake=args.fake, model=args.model, compact_at=args.compact_at,
             max_open_seats=args.max_open_seats,
             readonly_nudge=args.readonly_nudge,
             readonly_close=args.readonly_close,
             no_convergence=args.no_convergence)
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port)

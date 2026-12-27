import { create } from 'zustand'
import { createId } from '../../utils/id.js'
import { translate } from '../../i18n/index.js'
import { showToast } from '../../components/base/toastState.js'
import * as api from '../api/mycoder.js'
import { streamOurChat, type Frame } from '../api/ours.js'
import { clearDraft, getDraft, setDraftText } from './drafts.js'
import { projectFrames, projectHistory, userMessage } from './projection.js'
import type { AssistantMessage } from './types.js'

type Activity = api.Activity | 'done' | 'error'
type Outcome = { status: 'done' } | { status: 'error'; notice: AssistantMessage }

type ChatState = {
  ready: boolean
  initError: string
  meta: api.Meta | null
  sessions: api.ChatSummary[]
  sessionCache: Record<string, api.HostedSession>
  activeId: string | null
  loadError: string
  streaming: Record<string, AbortController>
  creating: boolean
  workspace: string
  compacting: string[]
  remote: Map<string, api.Activity>
  unread: Map<string, Outcome>
}

export const useChatStore = create<ChatState>(() => ({
  ready: false, initError: '', meta: null, sessions: [], sessionCache: {}, activeId: null,
  loadError: '', streaming: {}, creating: false, workspace: '', compacting: [],
  remote: new Map(), unread: new Map(),
}))

/** 本页持有的流优先。其他页只能观察忙态，不能接管审批或取消别人的请求。 */
export const sessionActivity = (state: ChatState, id: string): Activity | undefined => {
  if (Object.hasOwn(state.streaming, id)) {
    return state.sessionCache[id]?.approvals.length ? 'approval' : 'running'
  }
  if (state.compacting.includes(id)) {
    return 'compacting'
  }
  return state.remote.get(id) ?? state.unread.get(id)?.status
}

const priority: Activity[] = ['approval', 'error', 'running', 'compacting', 'done']
export const backgroundActivity = (state: ChatState): Activity | undefined => {
  const ids = [...Object.keys(state.streaming), ...state.compacting, ...state.remote.keys(), ...state.unread.keys()]
  const pending = ids.filter((id) => id !== state.activeId).map((id) => sessionActivity(state, id))
  return priority.find((status) => pending.includes(status))
}

const { getState: get, setState: set } = useChatStore
const describe = (error: unknown) => error instanceof Error ? error.message : String(error)
const deleting = new Set<string>()
const pendingTitles = new Map<string, Promise<void>>()
// 快速重复点击同一会话时复用正在进行的重放请求，避免同一份 JSONL 被后端并行读取多次。
const sessionLoads = new Map<string, Promise<api.Snapshot>>()
let navigation = 0
let initTask: Promise<void> | undefined
const storageKey = 'mycoder.active'
let channel: BroadcastChannel | undefined

/** 只记本标签页看的是谁。服务端的全局焦点可能正被另一个标签页切换。 */
const remember = (id: string | null) => {
  try {
    if (id === null) {
      sessionStorage.removeItem(storageKey)
    } else {
      sessionStorage.setItem(storageKey, id)
    }
  } catch {
    // 隐私模式禁用存储时，显式 sid 仍能保证每次提交发往正确的对话。
  }
}

const restore = () => {
  try {
    return sessionStorage.getItem(storageKey)
  } catch {
    return null
  }
}

const drop = <T>(items: Record<string, T>, id: string): Record<string, T> => {
  return Object.fromEntries(Object.entries(items).filter(([key]) => key !== id)) as Record<string, T>
}

const without = <T>(items: Map<string, T>, id: string) => {
  if (!items.has(id)) {
    return items
  }
  const next = new Map(items)
  next.delete(id)
  return next
}

// 只保存未读标志和失败原因。后台长对话结束后可释放整份历史，回到该会话时再从日志重建。
const installSnapshot = (snapshot: api.Snapshot, summary: api.ChatSummary) => {
  const id = snapshot.id
  const session = projectHistory(snapshot, summary)
  const outcome = get().unread.get(id)
  if (outcome?.status === 'error') {
    session.messages.push(outcome.notice)
  }
  set((state) => ({
    sessionCache: { ...state.sessionCache, [id]: session },
    remote: snapshot.activity ? new Map(state.remote).set(id, snapshot.activity) : without(state.remote, id),
    unread: without(state.unread, id),
  }))
}

const update = (id: string, change: (session: api.HostedSession) => api.HostedSession) => {
  set((state) => {
    if (!Object.hasOwn(state.sessionCache, id)) {
      return state
    }
    const before = state.sessionCache[id]
    const session = change(before)
    const sessions = before.title === session.title && before.updatedAt === session.updatedAt
      ? state.sessions
      : state.sessions.map((item) => item.id === id
        ? { ...item, title: session.title, updatedAt: session.updatedAt } : item
      ).sort((a, b) => b.updatedAt - a.updatedAt)
    return { sessionCache: { ...state.sessionCache, [id]: session }, sessions }
  })
}

export const initChat = (): Promise<void> => {
  if (get().ready) {
    return Promise.resolve()
  }
  if (initTask) {
    return initTask
  }
  set({ initError: '' })
  initTask = Promise.all([api.listSessions(), api.loadMeta()]).then(([sessions, meta]) => {
    set({ ready: true, sessions, meta, workspace: meta.workspace })
    const id = restore()
    if (id && sessions.some((item) => item.id === id)) {
      selectSession(id)
    }
  }).catch((error: unknown) => set({ initError: describe(error) }))
    .finally(() => { initTask = undefined })
  return initTask
}

const owned = (state: ChatState, id: string) => Object.hasOwn(state.streaming, id) || state.compacting.includes(id)

/** 只观察其他页面。迟到的状态响应不能把本页刚结束的流误认成别处在运行。 */
export const refreshActivity = async (finished: ReadonlySet<string> = new Set()) => {
  const before = get()
  const version = navigation
  const activities = await api.loadActivity()
  const current = get()
  if (current.remote !== before.remote) {
    return
  }
  const remote = new Map(Object.entries(activities).filter(([id]) =>
    !owned(before, id) && !owned(current, id) && !deleting.has(id)
  ))
  set({ remote })

  // 另一页刚创建的会话才需要补列表。常规状态检查不扫描磁盘上的全部日志。
  const missing = new Set([...remote.keys(), ...finished])
  for (const item of current.sessions) {
    missing.delete(item.id)
  }
  if (missing.size) {
    const directory = await api.listSessions()
    set((state) => {
      const added = directory.filter((item) => missing.has(item.id) && !deleting.has(item.id)
        && !state.sessions.some((existing) => existing.id === item.id))
      return { sessions: [...added, ...state.sessions].sort((a, b) => b.updatedAt - a.updatedAt) }
    })
  }

  // 观察页不接管 SSE，也不切宿主焦点。原流结束时只刷新仍在看的那份历史。
  const id = before.activeId
  if (!id || (!before.remote.has(id) && !finished.has(id)) || remote.has(id) || owned(before, id)) {
    return
  }
  const unchanged = () => navigation === version && !owned(get(), id) && !get().remote.has(id)
    && !deleting.has(id) && get().sessionCache[id] === before.sessionCache[id]
  if (!unchanged()) {
    return
  }
  const snapshot = await api.loadHistory(id)
  const summary = get().sessions.find((item) => item.id === id)
  if (summary && snapshot.id === id && unchanged()) {
    installSnapshot(snapshot, summary)
  }
}

/** 跨页只广播变更信号，正文、工具参数和审批凭据留在原页。隐藏页暂停，空闲时不轮询。 */
export const watchSessionActivity = () => {
  let timer = 0
  let closed = false
  let checking = false
  let again = false
  const finished = new Set<string>()
  const schedule = (delay: number) => {
    window.clearTimeout(timer)
    if (!closed && !document.hidden) {
      timer = window.setTimeout(check, delay)
    }
  }
  const check = async () => {
    if (checking) {
      again = true
      return
    }
    checking = true
    const changed = new Set(finished)
    finished.clear()
    try {
      await refreshActivity(changed)
    } catch {
      // 观察是辅助功能。短暂离线时保留上一次忙态，不能因此中断本页的正常聊天。
    } finally {
      checking = false
      if (again || finished.size || get().remote.size) {
        schedule(again || finished.size ? 0 : 2000)
      }
      again = false
    }
  }
  const resume = () => schedule(0)
  try {
    channel = new BroadcastChannel('mycoder.activity')
    channel.onmessage = ({ data }) => {
      if (typeof data?.id === 'string' && data.phase === 'finished') {
        finished.add(data.id)
      }
      schedule(80)
    }
  } catch {
    // 禁用跨页通信时，切换会话、回到页面仍能用服务端快照恢复。
  }
  const unsubscribe = useChatStore.subscribe((state, previous) => {
    if (state.remote.size && !previous.remote.size && !checking) {
      schedule(2000)
    }
  })
  window.addEventListener('focus', resume)
  document.addEventListener('visibilitychange', resume)
  resume()
  return () => {
    closed = true
    window.clearTimeout(timer)
    window.removeEventListener('focus', resume)
    document.removeEventListener('visibilitychange', resume)
    unsubscribe()
    channel?.close()
    channel = undefined
  }
}

// 只保留当前会话与仍在工作的会话。回到空闲会话时重新投影，也能读到别的标签页写入的消息。
const focus = (activeId: string | null) => {
  navigation += 1
  remember(activeId)
  set((state) => ({
    activeId, loadError: '',
    sessionCache: Object.fromEntries(Object.entries(state.sessionCache).filter(([id]) =>
      Object.hasOwn(state.streaming, id) || state.compacting.includes(id) || id === activeId
    )),
  }))
}

export const newChat = () => focus(null)
export const setWorkspace = (workspace: string) => set({ workspace })

export const selectSession = (id: string) => {
  if (deleting.has(id) || !get().sessions.some((item) => item.id === id)) {
    return
  }
  focus(id)
  if (Object.hasOwn(get().streaming, id) || get().compacting.includes(id)) {
    return
  }
  const version = navigation
  set((state) => ({ sessionCache: drop(state.sessionCache, id) }))
  let load = sessionLoads.get(id)
  if (!load) {
    load = api.openSession(id)
    sessionLoads.set(id, load)
    void load.then(() => {
      if (sessionLoads.get(id) === load) {
        sessionLoads.delete(id)
      }
    }, () => {
      if (sessionLoads.get(id) === load) {
        sessionLoads.delete(id)
      }
    })
  }
  void load.then((snapshot) => {
    const summary = get().sessions.find((item) => item.id === id)
    if (version !== navigation || !summary || snapshot.id !== id) {
      return
    }
    installSnapshot(snapshot, summary)
  }).catch((error: unknown) => {
    if (version === navigation) {
      set({ loadError: describe(error) })
    }
  })
}

export const renameSession = (id: string, title: string) => {
  if (deleting.has(id)) {
    return
  }
  // 连续改名按先后提交，收到服务器确认后才显示清洗后的标题。
  const task = (pendingTitles.get(id) ?? Promise.resolve()).then(async () => {
    const result = await api.setTitle(id, title)
    const updatedAt = Date.now()
    set((state) => ({
      sessions: state.sessions.map((item) => item.id === id ? { ...item, title: result.title, updatedAt } : item)
        .sort((a, b) => b.updatedAt - a.updatedAt),
    }))
    update(id, (session) => ({ ...session, title: result.title, updatedAt }))
  }).catch((error: unknown) => showToast(describe(error)))
    .finally(() => {
      if (pendingTitles.get(id) === task) {
        pendingTitles.delete(id)
      }
    })
  pendingTitles.set(id, task)
}

export const removeSession = async (id: string): Promise<boolean> => {
  if (deleting.has(id) || Object.hasOwn(get().streaming, id) || get().compacting.includes(id) || get().remote.has(id)) {
    return false
  }
  deleting.add(id)
  try {
    await pendingTitles.get(id)
    const result = await api.deleteSession(id)
    if (get().activeId === id) {
      newChat()
    }
    set((state) => ({
      sessions: state.sessions.filter((item) => item.id !== id),
      sessionCache: drop(state.sessionCache, id),
      remote: without(state.remote, id),
      unread: without(state.unread, id),
    }))
    clearDraft(id)
    // 最后一个会话被删除时，宿主会新建一个空的焦点会话。
    if (!get().sessions.some((item) => item.id === result.current_sid)) {
      const replacement = (await api.listSessions().catch(() => [])).find((item) => item.id === result.current_sid)
      if (replacement) {
        set((state) => ({ sessions: [...state.sessions, replacement] }))
      }
    }
    return true
  } catch {
    return false
  } finally {
    deleting.delete(id)
  }
}

export const stopReply = (id: string) => {
  if (Object.hasOwn(get().streaming, id)) {
    get().streaming[id].abort()
  }
}

/** 每次流持有自己的 sid 和请求身份。切换到别的对话不影响已开始的任务和审批。 */
const runStream = async (id: string, message: string) => {
  const controller = new AbortController()
  const requestId = createId()
  const now = Date.now()
  set((state) => ({ streaming: { ...state.streaming, [id]: controller } }))
  update(id, (session) => ({
    ...session,
    messages: [...session.messages, userMessage(requestId, message, now)],
  }))
  let accepted = false
  let outcome: Outcome = { status: 'done' }
  let frames: Frame[] = []
  let frameId = 0
  const flush = () => {
    cancelAnimationFrame(frameId)
    frameId = 0
    if (frames.length) {
      update(id, (session) => projectFrames(session, frames, requestId, Date.now()))
      frames = []
    }
  }
  try {
    for await (const frame of streamOurChat(id, message, requestId, controller.signal)) {
      if (!accepted && frame.type === 'user_message' && frame.rpc_id === requestId) {
        accepted = true
        channel?.postMessage({ id, phase: 'started' })
        // 只有服务端认领过的消息才能成为会话摘要，失败的请求不能污染侧栏。
        update(id, (session) => ({
          ...session, title: session.title || frame.text.slice(0, 48), updatedAt: now,
        }))
      }
      frames.push(frame)
      if (frame.type !== 'chunk' && frame.type !== 'reasoning' || document.hidden) {
        flush()
      } else {
        frameId ||= requestAnimationFrame(flush)
      }
      if (frame.type === 'turn_end' && (frame.reason === 'error' || frame.reason === 'blocked')) {
        throw new Error(frame.message || translate('agentFailed'))
      }
    }
  } catch (error) {
    flush()
    if (!accepted) {
      update(id, (session) => ({ ...session, messages: session.messages.filter((item) => item.id !== requestId) }))
      // 请求仍在路上时用户可能已写了下一条，失败回填要保留两段内容。
      setDraftText(id, [message, getDraft(id).text].filter(Boolean).join('\n'))
    }
    if (!controller.signal.aborted) {
      const notice: AssistantMessage = {
        id: createId(), role: 'assistant', model: null, prefix: false, createdAt: Date.now(),
        blocks: [], status: 'error', error: { kind: 'protocol', message: describe(error) },
      }
      outcome = { status: 'error', notice }
      update(id, (session) => ({
        ...session, messages: [...session.messages, notice],
      }))
    }
  } finally {
    flush()
    update(id, (session) => ({
      ...session, approvals: [], queue: [],
      messages: session.messages.map((item) => item.role === 'assistant' && item.status === 'streaming'
        ? { ...item, status: 'stopped' } : item),
    }))
    set((state) => ({
      streaming: drop(state.streaming, id),
      sessionCache: state.activeId === id ? state.sessionCache : drop(state.sessionCache, id),
      unread: state.activeId === id || controller.signal.aborted
        ? state.unread : new Map(state.unread).set(id, outcome),
    }))
    if (accepted) {
      channel?.postMessage({ id, phase: 'finished' })
    }
  }
}

export const sendMessage = async (target: string | null) => {
  const text = getDraft(target).text.trim()
  if (!text || target !== get().activeId || !get().ready) {
    return
  }
  if (target !== null && (deleting.has(target) || get().compacting.includes(target)
    || get().remote.has(target) || !Object.hasOwn(get().sessionCache, target))) {
    return
  }
  if (target !== null && Object.hasOwn(get().streaming, target)) {
    clearDraft(target)
    try {
      // 已打开的 SSE 同时下发队列快照和真正落地的消息，不能让较晚到达的 HTTP 响应覆盖它。
      await api.steer(target, text, createId())
    } catch (error) {
      setDraftText(target, [text, getDraft(target).text].filter(Boolean).join('\n'))
      showToast(describe(error))
    }
    return
  }
  let id = target
  if (id === null) {
    if (get().creating) {
      return
    }
    const version = navigation
    set({ creating: true })
    try {
      const snapshot = await api.createSession(get().workspace.trim())
      id = snapshot.id
      const now = Date.now()
      const summary = { id, title: '', createdAt: now, updatedAt: now, workspace: snapshot.workspace, workspaceOk: true }
      const session = projectHistory(snapshot, summary)
      set((state) => ({
        sessions: [summary, ...state.sessions], sessionCache: { ...state.sessionCache, [snapshot.id]: session },
      }))
      if (version === navigation) {
        focus(id)
      }
    } catch (error) {
      showToast(describe(error))
      return
    } finally {
      set({ creating: false })
    }
  }
  clearDraft(target)
  void runStream(id, text)
}

export const respond = async (sid: string, id: string, approved: boolean) => {
  try {
    const result = await api.answerApproval(id, approved)
    if (!result.ok || result.sid !== sid) {
      throw new Error(translate('approvalFailed'))
    }
  } catch (error) {
    if (!(error instanceof api.MyCoderApiError) || error.status !== 404) {
      throw error
    }
    showToast(translate('approvalExpired'))
  }
  update(sid, (session) => ({ ...session, approvals: session.approvals.filter((item) => item.id !== id) }))
}

export const changeQueue = async (sid: string, itemId: string, action: api.QueueAction) => {
  const before = get().sessionCache[sid]?.queue
  const result = await api.updateQueue(sid, itemId, action)
  update(sid, (session) => session.queue === before ? { ...session, queue: result.queue } : session)
  if (!result.ok && result.code !== 'queue-item-not-found') {
    throw new Error(translate('agentQueueFailed'))
  }
}

export const compact = async (id: string) => {
  if (get().compacting.includes(id) || Object.hasOwn(get().streaming, id) || deleting.has(id) || get().remote.has(id)) {
    return
  }
  set((state) => ({ compacting: [...state.compacting, id] }))
  channel?.postMessage({ id, phase: 'started' })
  try {
    const result = await api.compactSession(id)
    if (result.compacted) {
      const snapshot = await api.loadHistory(id)
      const summary = get().sessions.find((item) => item.id === id)
      if (summary) {
        update(id, () => projectHistory(snapshot, summary))
      }
    }
    showToast(result.reason)
  } catch (error) {
    showToast(describe(error))
  } finally {
    set((state) => ({
      compacting: state.compacting.filter((item) => item !== id),
      sessionCache: state.activeId === id ? state.sessionCache : drop(state.sessionCache, id),
    }))
    channel?.postMessage({ id, phase: 'finished' })
  }
}

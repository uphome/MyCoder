import type { AgentTool, AgentToolResult, Session, SessionSummary } from '../chat/types.js'

export type Meta = { workspace: string; cwd: string; model: string; fake: boolean }
export type Todo = { content: string; status: 'pending' | 'in_progress' | 'completed' }
export type QueueItem = {
  id: string
  text: string
  placement: 'queued' | 'steering'
  rpc_id: string
}
export type Approval = { id: string; name: string; arguments: Record<string, unknown> }
export type Activity = 'running' | 'approval' | 'compacting'
export type Context = {
  used: number
  window: number
  percent: number
  session?: { total_tokens: number; cache_hit_pct?: number }
}

export type SessionDetails = {
  id: string
  workspace: string
  todos: Todo[]
  queue: QueueItem[]
  context: Context | null
}

export type HostedSession = Session & SessionDetails & { approvals: Approval[] }
export type HistoryRow = {
  role: 'user' | 'assistant' | 'tool_result' | 'checkpoint'
  text: string
  reasoning?: string
  rpc_id?: string
  tool_calls: AgentTool[]
  tool_results: AgentToolResult[]
  hidden?: [number, number]
}
export type TurnOutcome = { reason: string; message?: string; code?: string; http_status?: number }
export type Snapshot = SessionDetails & {
  history: HistoryRow[]
  evicted?: string[]
  activity?: Activity | null
  last_issue?: TurnOutcome | null
}
type DirectoryItem = {
  id: string
  title: string | null
  summary: string
  updated: number
  workspace: string
  workspace_ok: boolean
}
export type ChatSummary = SessionSummary & { workspace: string; workspaceOk: boolean }

export class MyCoderApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
    this.name = 'MyCoderApiError'
  }
}

/** FastAPI 把工作区失效、会话忙等具体原因放在 detail 中，别让状态码盖过它。 */
export const checkResponse = async (response: Response): Promise<Response> => {
  if (!response.ok) {
    const error = await response.json().catch(() => null) as { detail?: unknown } | null
    const detail = typeof error?.detail === 'string' ? error.detail : response.statusText
    throw new MyCoderApiError(response.status, detail || `HTTP ${response.status}`)
  }
  return response
}

const json = async <T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> => {
  const response = await fetch(path, body === undefined ? { cache: 'no-store' } : {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return (await checkResponse(response)).json() as Promise<T>
}

const sessionPath = (id: string) => '/sessions/' + encodeURIComponent(id)
export const loadMeta = () => json<Meta>('/meta')
export const loadActivity = () => json<Record<string, Activity>>('/sessions/activity')
export const listSessions = async (ids?: ReadonlySet<string>): Promise<ChatSummary[]> => {
  if (ids?.size === 0) {
    return []
  }
  const params = new URLSearchParams()
  ids?.forEach((id) => params.append('sid', id))
  // 后台标签积攒了过多变更时合并成一次常规目录请求，避免超过代理的 URL 长度限制。
  const filter = params.toString()
  const items = await json<DirectoryItem[]>('/sessions' + (filter && filter.length < 4000 ? '?' + filter : ''))
  return items.map((item) => ({
    id: item.id,
    title: item.title || (item.summary === '(empty)' ? '' : item.summary),
    createdAt: item.updated * 1000,
    updatedAt: item.updated * 1000,
    workspace: item.workspace,
    workspaceOk: item.workspace_ok,
  }))
}

// 切换响应本身就是完整投影。大日志上再请求一次 /history 会重复传输整份历史。
export const openSession = (id: string) => json<Snapshot>(sessionPath(id) + '/switch', {})
// 压缩结束后只刷新指定会话，不要把其他标签页已经切走的全局焦点抢回来。
export const loadHistory = (id: string) => json<Snapshot>('/history?sid=' + encodeURIComponent(id))
export const resolveWorkspace = (workspace: string, signal: AbortSignal) =>
  json<{ workspace: string }>('/workspaces/resolve', { workspace }, signal)
export const createSession = (workspace: string) => json<Snapshot>('/sessions/new', { workspace })
export const setTitle = (id: string, title: string) =>
  json<{ title: string }>(sessionPath(id) + '/title', { title })
export const deleteSession = (id: string) =>
  json<{ deleted: string; current_sid: string }>(sessionPath(id) + '/delete?switch_if_active=true', {})
export const answerApproval = (id: string, approved: boolean) =>
  json<{ ok: boolean; sid: string }>('/approval/respond', { id, approved })
export const compactSession = (sid: string) =>
  json<{ compacted: boolean; reason: string }>('/compact', { sid })
export const steer = (sid: string, message: string, requestId: string) =>
  json<{ queue: QueueItem[] }>('/steer', { sid, message, request_id: requestId })
export type QueueAction = { kind: 'edit'; text: string } | { kind: 'remove' | 'steer' }
export const updateQueue = (sid: string, itemId: string, action: QueueAction) =>
  json<{ ok: boolean; code: string; queue: QueueItem[] }>('/queue/update', { sid, item_id: itemId, action })

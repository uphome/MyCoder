import type { TranslationKey } from '../../i18n/index.js'
import type { ChatSummary, HostedSession, Snapshot, TurnOutcome } from '../api/mycoder.js'
import type { Frame } from '../api/ours.js'
import type { AgentTool, AssistantMessage, Message, ReplyBlock, UserMessage } from './types.js'

const assistant = (id: string, createdAt: number): AssistantMessage => ({
  id, createdAt, role: 'assistant', model: null, prefix: false, status: 'done', blocks: [],
})

export const userMessage = (id: string, content: string, createdAt: number): UserMessage =>
  ({ id, createdAt, role: 'user', content, files: [] })

const streamErrors = new Map<string, TranslationKey>([
  ['INCOMPLETE_STREAM', 'agentStreamInterrupted'],
  ['INVALID_STREAM', 'agentInvalidStream'],
  ['EMPTY_RESPONSE', 'agentEmptyResponse'],
  ['TRANSPORT', 'agentProviderNetwork'],
  ['CONTENT_FILTER', 'agentContentFiltered'],
  ['INSUFFICIENT_SYSTEM_RESOURCE', 'completionServerBusyToast'],
])

/** 失败与截断提示只供界面展示。实时帧、跨标签页刷新和重开历史走同一份解释。 */
export const turnNotice = (id: string, outcome: TurnOutcome, now: number): AssistantMessage => {
  const reply = assistant(id, now)
  if (outcome.reason === 'max-tokens') {
    return { ...reply, stopReason: 'max_tokens' }
  }
  const key = streamErrors.get(outcome.code ?? '') ?? (outcome.message ? undefined : 'agentFailed')
  return {
    ...reply, status: 'error',
    error: {
      kind: outcome.http_status ? 'http' : 'stream',
      status: outcome.http_status,
      message: outcome.message ?? '',
      localMessage: key ? { key } : undefined,
    },
  }
}

/** 逐行恢复日志顺序。工具结果就地挂回发起调用的那次请求，避免画出空用户气泡。 */
export const projectHistory = (snapshot: Snapshot, summary: ChatSummary): HostedSession => {
  const { id, workspace, history, queue, todos, context } = snapshot
  const pending = new Map<string, AgentTool>()
  const messages: Message[] = []
  history.forEach((row, index) => {
    const key = `${id}:${index}`
    const time = summary.updatedAt
    if (row.role === 'user') {
      messages.push(userMessage(row.rpc_id || key, row.text, time))
    } else if (row.role === 'tool_result') {
      for (const result of row.tool_results) {
        const call = pending.get(result.call_id)
        if (call) {
          call.result = result
          pending.delete(result.call_id)
        }
      }
    } else if (row.role === 'checkpoint') {
      messages.push({ ...assistant(key, time), checkpoint: { text: row.text, hidden: row.hidden } })
    } else if (row.role === 'assistant') {
      const reply = assistant(key, time)
      if (row.reasoning) {
        reply.blocks.push({ type: 'thinking', thinking: row.reasoning })
      }
      if (row.text) {
        reply.blocks.push({ type: 'text', text: row.text })
      }
      if (row.tool_calls.length) {
        reply.tools = row.tool_calls.map((call) => ({ ...call }))
        for (const call of reply.tools) {
          pending.set(call.call_id, call)
        }
      }
      messages.push(reply)
    }
  })
  if (snapshot.last_issue) {
    messages.push(turnNotice(id + ':issue', snapshot.last_issue, summary.updatedAt))
  }
  return { ...summary, id, workspace, queue, todos, context, messages, approvals: [] }
}

const closeThinking = (blocks: ReplyBlock[], now: number) => {
  const last = blocks.at(-1)
  return last?.type === 'thinking' && !last.endedAt
    ? [...blocks.slice(0, -1), { ...last, endedAt: now }]
    : blocks
}

const appendDelta = (blocks: ReplyBlock[], frame: Extract<Frame, { text: string }>, now: number) => {
  const next = frame.type === 'chunk' ? closeThinking(blocks, now) : blocks
  const last = next.at(-1)
  if (frame.type === 'chunk') {
    if (last?.type === 'text') {
      return [...next.slice(0, -1), { ...last, text: last.text + frame.text }]
    }
    return [...next, { type: 'text' as const, text: frame.text }]
  }
  if (last?.type === 'thinking') {
    return [...next.slice(0, -1), { ...last, thinking: last.thinking + frame.text }]
  }
  return [...next, { type: 'thinking' as const, thinking: frame.text, startedAt: now }]
}

/** 每个 request_start 对应一条 assistant 历史。连续增量只复制末条消息，按动画帧发布。 */
export const projectFrames = (
  session: HostedSession, frames: Frame[], requestId: string, now: number
): HostedSession => {
  const messages = session.messages.slice()
  const next = { ...session, messages }
  const current = (): AssistantMessage => {
    const last = messages.at(-1)
    if (last?.role === 'assistant' && last.status === 'streaming') {
      return last
    }
    const reply = assistant(`${requestId}:${messages.length}`, now)
    reply.status = 'streaming'
    messages.push(reply)
    return reply
  }
  const replace = (reply: AssistantMessage) => {
    messages[messages.length - 1] = reply
  }
  const finish = (status: 'done' | 'stopped' = 'done') => {
    const last = messages.at(-1)
    if (last?.role === 'assistant' && last.status === 'streaming') {
      if (!last.blocks.length && !last.tools?.length) {
        messages.pop()
      } else {
        replace({ ...last, status, blocks: closeThinking(last.blocks, now) })
      }
    }
  }
  for (const frame of frames) {
    switch (frame.type) {
      case 'session_title':
        next.title = frame.title
        break
      case 'checkpoint':
        finish()
        messages.push({
          ...assistant(`${session.id}:checkpoint:${frame.seq}`, now),
          checkpoint: { text: frame.text, hidden: frame.hidden },
        })
        break
      case 'user_message': {
        // 回显、认领和可能重复到达的帧共享提交身份。重复帧不能中断已经开始的回复。
        const id = frame.rpc_id || frame.message_id
        if (!messages.some((item) => item.role === 'user' && item.id === id)) {
          finish()
          messages.push(userMessage(id, frame.text, now))
        }
        next.queue = next.queue.filter((item) =>
          item.id !== frame.message_id && (!frame.rpc_id || item.rpc_id !== frame.rpc_id)
        )
        break
      }
      case 'request_start':
        finish()
        current()
        break
      case 'reasoning':
      case 'chunk': {
        const reply = current()
        replace({ ...reply, blocks: appendDelta(reply.blocks, frame, now) })
        break
      }
      case 'tool_call': {
        const reply = current()
        replace({ ...reply, blocks: closeThinking(reply.blocks, now), tools: [...(reply.tools ?? []), frame] })
        break
      }
      case 'tool_result': {
        const reply = current()
        const tools = reply.tools?.map((tool) =>
          tool.call_id === frame.call_id ? { ...tool, result: frame } : tool
        )
        replace({ ...reply, tools })
        break
      }
      case 'approval_request':
        if (!next.approvals.some((item) => item.id === frame.id)) {
          next.approvals = [...next.approvals, frame]
        }
        break
      case 'queue_update':
        next.queue = frame.queue.filter((item) => item.rpc_id !== requestId)
        break
      case 'todo_update':
        next.todos = frame.todos
        break
      case 'turn_end':
        finish(frame.reason === 'aborted' ? 'stopped' : 'done')
        if (frame.reason === 'max-tokens') {
          messages.push(turnNotice(requestId + ':limit:' + messages.length, frame, now))
        }
        next.context = frame.context
        next.approvals = []
        break
    }
  }
  return next
}

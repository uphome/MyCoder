import { readServerSentEvents } from './sse.js'
import { translate } from '../../i18n/index.js'
import { checkResponse, type Approval, type Context, type QueueItem, type Todo } from './mycoder.js'
import type { AgentTool, AgentToolResult } from '../chat/types.js'

/** MyCoder 的模型上下文由会话日志重建，浏览器只提交本次输入和身份。 */
export type Frame =
  | { type: 'turn_start' | 'request_start' }
  | { type: 'session_title'; title: string }
  | { type: 'checkpoint'; seq: number; text: string; hidden: [number, number] }
  | { type: 'user_message'; message_id: string; rpc_id: string; text: string }
  | { type: 'chunk' | 'reasoning'; text: string }
  | ({ type: 'tool_call' } & AgentTool)
  | ({ type: 'tool_result' } & AgentToolResult)
  | ({ type: 'approval_request' } & Approval)
  | { type: 'todo_update'; todos: Todo[] }
  | { type: 'queue_update'; queue: QueueItem[] }
  | { type: 'turn_end'; reason: string; context: Context | null; message?: string }

export async function* streamOurChat(
  sid: string,
  message: string,
  requestId: string,
  signal: AbortSignal
): AsyncGenerator<Frame> {
  const response = await checkResponse(await fetch('/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    // 新对话先经 /sessions/new 创建。旧页发给已删除会话的消息不能在默认工作区重建它。
    body: JSON.stringify({ sid, message, request_id: requestId, require_existing: true }),
    signal,
  }))
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    throw new Error(translate('agentNoStream'))
  }
  // 复用上游的 UTF-8 / CRLF 分帧器，避免把跨网络分片的中文或审批请求丢掉。
  let ended = false
  for await (const event of readServerSentEvents(response.body, signal)) {
    // 一个网络分片中可能已有多条完整事件。停止后连已解码、尚未派发的帧也要丢弃。
    signal.throwIfAborted()
    const frame = JSON.parse(event.data) as Frame
    if (frame.type === 'turn_start') {
      ended = false
    } else if (frame.type === 'turn_end') {
      ended = true
    }
    yield frame
  }
  signal.throwIfAborted()
  if (!ended) {
    throw new Error(translate('agentInterrupted'))
  }
}

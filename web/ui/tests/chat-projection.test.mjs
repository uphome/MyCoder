import assert from 'node:assert/strict'
import test from 'node:test'
import { projectFrames, projectHistory, userMessage } from '../src/services/chat/projection.ts'

const summary = {
  id: 'a',
  title: '排查报错',
  workspace: '/project',
  workspaceOk: true,
  createdAt: 100,
  updatedAt: 200,
}
const restore = (history = [], state = {}) =>
  projectHistory(
    { id: 'a', workspace: '/project', queue: [], todos: [], context: null, history, ...state },
    summary
  )
const row = (role, text, fields) => ({ role, text, tool_calls: [], tool_results: [], ...fields })
const question = { type: 'user_message', rpc_id: 'r1', message_id: 'm1', text: '看一下入口' }
const start = { type: 'request_start' }
const end = { type: 'turn_end', reason: 'stop', context: { used: 5, window: 100, percent: 5 } }
const read = Object.freeze({ call_id: 'read', name: 'read_file', arguments: '{"path":"api.py"}' })
const list = Object.freeze({ call_id: 'list', name: 'list_files', arguments: '{}' })
const result = (call_id, content, is_error = false) => ({
  call_id, content, is_error, chars: content.length, lines: 1, truncated: false,
})

// 流有网络帧类型和毫秒计时，历史只有落盘的正文及结果。比较两条路径真正展示的内容。
const visible = (session) =>
  session.messages.map((message) =>
    message.role === 'user'
      ? { role: message.role, content: message.content }
      : {
          role: message.role,
          status: message.status,
          blocks: message.blocks.map((block) => [block.type, block.thinking ?? block.text]),
          tools: message.tools?.map(({ call_id, name, arguments: args, result: answer }) => ({
            call_id, name, args, content: answer?.content, failed: answer?.is_error,
          })),
        }
  )

test('实时和历史按请求分段，乱序返回的结果仍按调用身份配对', () => {
  const failure = result('read', '找不到文件', true)
  const success = result('list', 'main.py')
  const history = [
    row('user', question.text, { rpc_id: 'r1' }),
    row('assistant', '', { reasoning: '先检查目录', tool_calls: [read, list] }),
    row('tool_result', '', { tool_results: [success, failure] }),
    row('assistant', '主入口是 main.py', { reasoning: '已确认' }),
  ]
  const frames = [
    { type: 'turn_start' }, question, start,
    { type: 'reasoning', text: '先检查' }, { type: 'reasoning', text: '目录' },
    { type: 'tool_call', ...read }, { type: 'tool_call', ...list },
    { type: 'tool_result', ...success }, { type: 'tool_result', ...failure },
    start, { type: 'reasoning', text: '已确认' },
    { type: 'chunk', text: '主入口是 ' }, { type: 'chunk', text: 'main.py' }, end,
  ]
  const replay = restore(history, { context: end.context })
  const live = frames.reduce((state, frame) => projectFrames(state, [frame], 'r1', 200), restore())
  assert.deepEqual(live, projectFrames(restore(), frames, 'r1', 200))
  assert.deepEqual(visible(live), visible(replay))
  assert.deepEqual(live.context, replay.context)
  assert.equal(replay.messages.length, 3)
  assert.equal(replay.messages[0].id, 'r1')
  assert.deepEqual(replay.messages[1].tools.map((tool) => tool.result), [failure, success])
  assert.equal(live.messages[1].blocks[0].endedAt, 200)
  assert.equal(live.messages[2].blocks[1].text, '主入口是 main.py')
})

test('重复的提交确认既不重画本地回显，也不打断正在生成的回复', () => {
  const local = { ...restore(), messages: [userMessage('r1', question.text, 10)] }
  const first = projectFrames(local, [question, start, { type: 'chunk', text: '主' }], 'r1', 20)
  const done = projectFrames(first, [question, { type: 'chunk', text: '入口' }, end], 'r1', 30)
  assert.equal(done.messages.length, 2)
  assert.equal(done.messages[0].content, question.text)
  assert.equal(done.messages[1].blocks[0].text, '主入口')
  assert.equal(first.messages[1].blocks[0].text, '主')
  assert.equal(first.messages[1].status, 'streaming')
})

test('插队与普通待处理消息按身份交接，即使正文相同也保留不同提交', () => {
  const first = { id: 'm1', rpc_id: 'r1', text: question.text, placement: 'queued' }
  const steer = { ...first, id: 'm2', rpc_id: 'r2', placement: 'steering' }
  const queued = { ...first, id: 'm3', rpc_id: 'r3' }
  const update = { type: 'queue_update', queue: [first, steer, queued] }
  const pending = projectFrames(restore(), [question, update, update], 'r1', 20)
  assert.deepEqual(pending.queue, [steer, queued])
  const next = projectFrames(pending, [
    { ...question, rpc_id: 'r2', message_id: 'm2' },
    { type: 'session_title', title: '检查入口' },
  ], 'r1', 30)
  assert.deepEqual(next.messages.map((message) => message.id), ['r1', 'r2'])
  assert.deepEqual(next.queue, [queued])
  assert.equal(next.title, '检查入口')
  assert.deepEqual(pending.queue, [steer, queued])
})

test('审批请求按 id 去重，回合结束清理待审批项并保留任务清单', () => {
  const approval = { type: 'approval_request', id: 'a1', name: 'bash', arguments: { command: 'pwd' } }
  const other = { ...approval, id: 'a2' }
  const todos = [{ content: '检查目录', status: 'in_progress' }]
  const pending = projectFrames(restore(), [
    approval, approval, other, { type: 'todo_update', todos },
  ], 'r1', 20)
  assert.deepEqual(pending.approvals.map((item) => item.id), ['a1', 'a2'])
  const done = projectFrames(pending, [end], 'r1', 30)
  assert.deepEqual(done.approvals, [])
  assert.deepEqual(done.todos, todos)
  assert.deepEqual(restore([], { todos }).todos, done.todos)
})

test('跨批次的思考增量合并，正文开始时结束计时，停止时保留已生成内容', () => {
  const first = projectFrames(restore(), [start, { type: 'reasoning', text: '第' }], 'r1', 20)
  const second = projectFrames(first, [{ type: 'reasoning', text: '一步' }], 'r1', 30)
  const done = projectFrames(second, [
    { type: 'chunk', text: '部分回答' }, { ...end, reason: 'aborted' },
  ], 'r1', 40)
  assert.deepEqual(done.messages[0].blocks, [
    { type: 'thinking', thinking: '第一步', startedAt: 20, endedAt: 40 },
    { type: 'text', text: '部分回答' },
  ])
  assert.equal(done.messages[0].status, 'stopped')
  assert.equal(first.messages[0].blocks[0].thinking, '第')
  assert.equal(second.messages[0].blocks[0].endedAt, undefined)
  assert.deepEqual(projectFrames(restore(), [start, end], 'r1', 40).messages, [])
})

test('压缩点保留原位与遮蔽范围，历史中旧提问和新回复都可见', () => {
  const session = restore([
    row('user', '早先的问题'), row('assistant', '早先的回答'),
    row('checkpoint', '摘要', { hidden: [1, 17] }), row('assistant', '继续工作'),
  ])
  assert.deepEqual(session.messages[2].checkpoint, { text: '摘要', hidden: [1, 17] })
  assert.equal(session.messages[0].content, '早先的问题')
  assert.equal(session.messages[3].blocks[0].text, '继续工作')
  const live = projectFrames(restore(), [
    { ...question, text: '早先的问题' }, start, { type: 'chunk', text: '早先的回答' },
    { type: 'checkpoint', seq: 21, text: '摘要', hidden: [1, 17] },
    start, { type: 'chunk', text: '继续工作' }, end,
  ], 'r1', 200)
  assert.deepEqual(live.messages[2].checkpoint, session.messages[2].checkpoint)
  assert.deepEqual(visible(live), visible(session))
})

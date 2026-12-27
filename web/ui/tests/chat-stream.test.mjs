import assert from 'node:assert/strict'
import test from 'node:test'
import { streamOurChat } from '../src/services/api/ours.ts'
import { useSettings } from '../src/services/settings.ts'

// 测试文案不跟随运行机器的系统语言。
useSettings.setState({ locale: 'zh-CN' })

const event = (frame) => 'data: ' + JSON.stringify(frame) + '\n\n'
const start = { type: 'turn_start', turn: 1 }
const end = { type: 'turn_end', reason: 'stop', context: null }
const approval = {
  type: 'approval_request', id: 'a1', name: 'write_file', arguments: { path: '切片测试.md' },
}
const response = (body) => new Response(body, {
  headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
})
const chat = (signal = new AbortController().signal) =>
  streamOurChat('会话 A', '打开这个项目', 'req-1', signal)

test('中文和 CRLF 可跨任意字节边界，保活、审批和正文按协议解析', async (t) => {
  const chunk = { type: 'chunk', text: '你好，🌍！' }
  const frames = [start, approval, chunk, end]
  const wire = ': keep-alive\r\n\r\n' + frames.map(event).join('').replaceAll('\n', '\r\n')
  const bytes = new TextEncoder().encode(wire)
  const body = new ReadableStream({
    start(controller) {
      for (const byte of bytes) {
        controller.enqueue(Uint8Array.of(byte))
      }
      controller.close()
    },
  })
  const fetch = t.mock.method(globalThis, 'fetch', async () => response(body))
  const controller = new AbortController()
  assert.deepEqual(await Array.fromAsync(chat(controller.signal)), frames)
  assert.equal(fetch.mock.callCount(), 1)
  const [url, options] = fetch.mock.calls[0].arguments
  assert.equal(url, '/chat')
  assert.equal(options.method, 'POST')
  assert.equal(options.signal, controller.signal)
  assert.deepEqual(JSON.parse(options.body), {
    sid: '会话 A', message: '打开这个项目', request_id: 'req-1', require_existing: true,
  })
})

test('网络断开时保留已经收到的内容，缺少完整结束帧必须报错', async (t) => {
  const chunk = { type: 'chunk', text: '保留这段' }
  const wire = event(start) + event(chunk) + event(end).trimEnd()
  t.mock.method(globalThis, 'fetch', async () => response(wire))
  const iterator = chat()
  assert.deepEqual((await iterator.next()).value, start)
  assert.deepEqual((await iterator.next()).value, chunk)
  await assert.rejects(iterator.next(), /中断/)
})

test('连续两个回合中，前一轮的结束帧不能掩盖后一轮断流', async (t) => {
  const wire = event(start) + event(end) + event({ ...start, turn: 2 })
  t.mock.method(globalThis, 'fetch', async () => response(wire))
  await assert.rejects(Array.fromAsync(chat()), /中断/)
})

test('取消后停止派发同一网络分片中尚未读取的审批', async (t) => {
  const controller = new AbortController()
  t.mock.method(globalThis, 'fetch', async () => response(event(start) + event(approval)))
  const iterator = chat(controller.signal)
  assert.deepEqual((await iterator.next()).value, start)
  controller.abort()
  await assert.rejects(iterator.next(), { name: 'AbortError' })
})

test('提前结束消费会取消未读的响应体，避免后端继续等待', async (t) => {
  let cancelled = false
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(event(start)))
    },
    cancel() {
      cancelled = true
    },
  })
  t.mock.method(globalThis, 'fetch', async () => response(body))
  const iterator = chat()
  await iterator.next()
  await iterator.return()
  assert.equal(cancelled, true)
  assert.equal(body.locked, false)
})

test('服务端错误保留状态码和具体原因，普通网页不能当作成功的 SSE', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: '工作区已失效' }, { status: 409 })
  )
  await assert.rejects(Array.fromAsync(chat()), { status: 409, message: '工作区已失效' })
  fetch.mock.mockImplementation(async () => new Response('<html>代理页</html>'))
  await assert.rejects(Array.fromAsync(chat()), /事件流/)
})

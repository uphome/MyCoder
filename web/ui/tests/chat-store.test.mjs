import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { getDraft, setDraftText, useDrafts } from '../src/services/chat/drafts.ts'
import {
  backgroundActivity, changeQueue, compact, newChat, refreshActivity, removeSession,
  renameSession, selectSession, sendMessage, sessionActivity, stopReply, useChatStore, watchSessionActivity,
} from '../src/services/chat/store.ts'

const summary = (id) => ({
  id, title: '', updatedAt: 20, createdAt: 10, workspace: '/work/' + id, workspaceOk: true,
})
const snapshot = (id) => ({
  id, workspace: '/work/' + id, history: [], queue: [], todos: [], context: null,
})
const session = (id) => ({ ...summary(id), ...snapshot(id), messages: [], approvals: [] })
const state = useChatStore.getState

// 使用真实 Zustand 状态和 Fetch 响应。网络完成顺序由测试控制，不靠定时器猜竞态窗口。
const prepare = (t) => {
  // Node 按登记顺序执行 after。监听器要在 window 和 document 被还原之前解绑。
  const cleanup = []
  t.after(() => cleanup.forEach((dispose) => dispose()))
  const browser = {
    document: { hidden: true },
    window: { setTimeout: () => 0, clearTimeout: () => {} },
    cancelAnimationFrame: () => {},
  }
  for (const [key, value] of Object.entries(browser)) {
    const before = Object.getOwnPropertyDescriptor(globalThis, key)
    Object.defineProperty(globalThis, key, { configurable: true, value })
    t.after(() => {
      if (before) {
        Object.defineProperty(globalThis, key, before)
      } else {
        delete globalThis[key]
      }
    })
  }
  useDrafts.setState({ drafts: new Map() })
  useChatStore.setState({
    ready: true, sessions: [summary('a'), summary('b')], activeId: 'a', loadError: '',
    streaming: {}, compacting: [], creating: false, sessionCache: { a: session('a') },
    unread: new Map(), remote: new Map(),
  })
  return cleanup
}

test('快速切换时较慢的旧响应不能覆盖当前会话或重新填充缓存', async (t) => {
  prepare(t)
  const slow = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async (url) =>
    url === '/sessions/a/switch' ? slow.promise : Response.json(snapshot('b'))
  )
  selectSession('a')
  selectSession('b')
  await setImmediate()
  assert.equal(state().sessionCache.b.id, 'b')
  slow.resolve(Response.json(snapshot('a')))
  await setImmediate()
  assert.equal(state().activeId, 'b')
  assert.deepEqual(Object.keys(state().sessionCache), ['b'])
  assert.equal(state().loadError, '')
})

test('重复点击同一会话只复用一条历史重放请求', async (t) => {
  prepare(t)
  const slow = Promise.withResolvers()
  let calls = 0
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, '/sessions/b/switch')
    calls += 1
    return slow.promise
  })
  selectSession('b')
  selectSession('b')
  assert.equal(calls, 1)
  slow.resolve(Response.json(snapshot('b')))
  await setImmediate()
  assert.equal(state().activeId, 'b')
  assert.equal(state().sessionCache.b.id, 'b')
})

test('发送被拒绝时撤销回显，保留失败原文和刚写的新草稿', async (t) => {
  prepare(t)
  const slow = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', () => slow.promise)
  setDraftText('a', '请检查入口')
  await sendMessage('a')
  assert.equal(state().sessionCache.a.messages[0].content, '请检查入口')
  setDraftText('a', '也看看测试')
  slow.resolve(Response.json({ detail: '另一个标签页正在运行' }, { status: 409 }))
  await setImmediate()
  assert.equal(getDraft('a').text, '请检查入口\n也看看测试')
  assert.deepEqual(state().sessions[0], summary('a'))
  assert.deepEqual(state().streaming, {})
  const messages = state().sessionCache.a.messages
  assert.equal(messages.length, 1)
  assert.equal(messages[0].status, 'error')
  assert.equal(messages[0].error.message, '另一个标签页正在运行')
})

test('流式回复可以在切走后继续，切回并停止只保留已接收的正文', async (t) => {
  prepare(t)
  let cancelled = false
  const fetch = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/chat')
    const { request_id, message, sid } = JSON.parse(options.body)
    assert.equal(sid, 'a')
    const frames = [
      { type: 'user_message', rpc_id: request_id, message_id: 'm', text: message },
      { type: 'request_start' }, { type: 'chunk', text: '已读到入口' },
    ]
    return new Response(new ReadableStream({
      start(queue) {
        const data = frames.map((frame) => 'data: ' + JSON.stringify(frame) + '\n\n').join('')
        queue.enqueue(new TextEncoder().encode(data))
      },
      cancel() { cancelled = true },
    }), { headers: { 'Content-Type': 'text/event-stream' } })
  })
  setDraftText('a', '查入口')
  await sendMessage('a')
  newChat()
  await setImmediate()
  assert.equal(state().activeId, null)
  assert.equal(state().sessionCache.a.messages[1].blocks[0].text, '已读到入口')
  selectSession('a')
  assert.equal(fetch.mock.callCount(), 1)
  stopReply('a')
  await setImmediate()
  assert.equal(cancelled, true)
  assert.equal(getDraft('a').text, '')
  assert.equal(state().sessionCache.a.messages[1].status, 'stopped')
  assert.equal(state().sessions[0].title, '查入口')
  assert.deepEqual(state().streaming, {})
})

test('后台压缩只读对应历史，不抢走新焦点，收尾时释放旧缓存', async (t) => {
  prepare(t)
  const slow = Promise.withResolvers()
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push(url)
    if (url === '/compact') {
      assert.equal(JSON.parse(options.body).sid, 'a')
      return slow.promise
    }
    return Response.json(snapshot(url === '/history?sid=a' ? 'a' : 'b'))
  })
  const work = compact('a')
  selectSession('b')
  slow.resolve(Response.json({ compacted: true, reason: '压缩完成' }))
  await work
  assert.deepEqual(calls, ['/compact', '/sessions/b/switch', '/history?sid=a'])
  assert.equal(state().activeId, 'b')
  assert.deepEqual(Object.keys(state().sessionCache), ['b'])
  assert.deepEqual(state().compacting, [])
})

test('队列编辑的旧响应不能把 SSE 已认领的消息加回去', async (t) => {
  prepare(t)
  const slow = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', () => slow.promise)
  const work = changeQueue('a', 'm', { kind: 'edit', text: '修改后' })
  useChatStore.setState({ sessionCache: { a: { ...state().sessionCache.a, queue: [] } } })
  slow.resolve(Response.json({ ok: true, queue: [{ id: 'm', text: '修改后' }] }))
  await work
  assert.deepEqual(state().sessionCache.a.queue, [])
})

// 只有显式结束、停止或模拟错误才会关流。两个请求必须真实重叠才能检查隔离。
const interactiveStreams = (t) => {
  const streams = new Map()
  const cancelled = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url.endsWith('/switch')) {
      return Response.json(snapshot(url.split('/')[2]))
    }
    assert.equal(url, '/chat')
    const { sid, request_id, message, require_existing } = JSON.parse(options.body)
    assert.equal(require_existing, true)
    const stream = new ReadableStream({
      start(controller) {
        const emit = (frame) => controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(frame) + '\n\n'))
        streams.set(sid, {
          emit,
          finish(reason, message) {
            emit({ type: 'turn_end', reason, message, context: null })
            controller.close()
          },
        })
        emit({ type: 'user_message', rpc_id: request_id, message_id: 'm', text: message })
        emit({ type: 'request_start' })
        emit({ type: 'chunk', text: '只属于 ' + sid })
      },
      cancel() { cancelled.push(sid) },
    })
    return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } })
  })
  return { streams, cancelled }
}

test('两条流交错时审批、草稿与停止只作用于自己的会话', async (t) => {
  prepare(t)
  const { streams, cancelled } = interactiveStreams(t)
  setDraftText('a', '任务甲')
  await sendMessage('a')
  selectSession('b')
  await setImmediate()
  setDraftText('b', '任务乙')
  await sendMessage('b')
  streams.get('a').emit({ type: 'approval_request', id: 'pa', name: 'edit', arguments: {} })
  streams.get('b').emit({ type: 'queue_update', queue: [{ id: 'qb', text: '只给乙' }] })
  await setImmediate()
  assert.deepEqual(Object.keys(state().streaming).sort(), ['a', 'b'])
  assert.equal(backgroundActivity(state()), 'approval')
  assert.equal(sessionActivity(state(), 'b'), 'running')
  assert.equal(state().sessionCache.a.approvals[0].id, 'pa')
  assert.deepEqual(state().sessionCache.a.queue, [])
  assert.equal(state().sessionCache.b.queue[0].id, 'qb')
  assert.deepEqual(state().sessionCache.b.approvals, [])
  setDraftText('b', '乙的草稿')
  selectSession('a')
  assert.equal(backgroundActivity(state()), 'running')
  assert.equal(state().sessionCache.a.messages.at(-1).blocks[0].text, '只属于 a')
  stopReply('a')
  await setImmediate()
  assert.deepEqual(cancelled, ['a'])
  assert.equal(sessionActivity(state(), 'a'), undefined)
  assert.equal(state().streaming.b.signal.aborted, false)
  selectSession('b')
  assert.equal(getDraft('b').text, '乙的草稿')
  streams.get('b').emit({ type: 'chunk', text: '，继续' })
  streams.get('b').finish('completed')
  await setImmediate()
  assert.equal(state().sessionCache.b.messages.at(-1).blocks[0].text, '只属于 b，继续')
  assert.deepEqual(state().streaming, {})
})

test('后台完成和失败保留未读提示，重开时恢复失败原因但不常驻整份历史', async (t) => {
  prepare(t)
  const { streams } = interactiveStreams(t)
  for (const id of ['a', 'b']) {
    selectSession(id)
    await setImmediate()
    setDraftText(id, '后台任务')
    await sendMessage(id)
  }
  newChat()
  streams.get('a').finish('completed')
  streams.get('b').finish('error', '额度不足')
  await setImmediate()
  assert.deepEqual(state().sessionCache, {})
  assert.equal(sessionActivity(state(), 'a'), 'done')
  assert.equal(sessionActivity(state(), 'b'), 'error')
  assert.equal(backgroundActivity(state()), 'error')
  selectSession('b')
  await setImmediate()
  assert.equal(state().sessionCache.b.messages.at(-1).error.message, '额度不足')
  assert.equal(sessionActivity(state(), 'b'), undefined)
  assert.equal(backgroundActivity(state()), 'done')
  selectSession('a')
  await setImmediate()
  assert.equal(state().unread.size, 0)
  assert.equal(backgroundActivity(state()), undefined)
})

test('观察页不接管其他标签页的流，结束后只刷新所选历史并保留草稿', async (t) => {
  prepare(t)
  const calls = []
  let activity = { a: 'approval', b: 'compacting' }
  t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url)
    if (url === '/sessions/activity') {
      return Response.json(activity)
    }
    assert.equal(url, '/history?sid=a')
    return Response.json({ ...snapshot('a'), history: [{ role: 'user', text: '来自原页' }] })
  })
  setDraftText('a', '留在观察页')
  await refreshActivity()
  assert.equal(backgroundActivity(state()), 'compacting')
  assert.equal(sessionActivity(state(), 'a'), 'approval')
  await sendMessage('a')
  await compact('a')
  assert.equal(await removeSession('a'), false)
  stopReply('a')
  assert.deepEqual(calls, ['/sessions/activity'])
  activity = {}
  await refreshActivity()
  assert.deepEqual(calls, ['/sessions/activity', '/sessions/activity', '/history?sid=a'])
  assert.equal(state().sessionCache.a.messages[0].content, '来自原页')
  assert.equal(getDraft('a').text, '留在观察页')
  assert.equal(state().remote.size, 0)
})

test('观察时切走，晚到的自动刷新不能修改焦点或复活旧缓存', async (t) => {
  prepare(t)
  useChatStore.setState({ remote: new Map([['a', 'running']]) })
  const delayed = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async (url) =>
    url === '/sessions/activity' ? Response.json({}) : delayed.promise
  )
  const refreshing = refreshActivity()
  await setImmediate()
  newChat()
  delayed.resolve(Response.json(snapshot('a')))
  await refreshing
  assert.equal(state().activeId, null)
  assert.deepEqual(state().sessionCache, {})
})

const directoryRow = (id, title) => ({
  id, title, workspace: '/work/' + id, workspace_ok: true, updated: 200,
})

test('跨页完成同步标题和历史，改名只拉摘要且保留当前草稿', async (t) => {
  prepare(t)
  const calls = []
  let title = '后台任务'
  t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url)
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions?sid=a') {
      return Response.json([directoryRow('a', title)])
    }
    assert.equal(url, '/history?sid=a')
    return Response.json({ ...snapshot('a'), history: [{ role: 'user', text: '原页输入' }] })
  })
  setDraftText('a', '草稿')
  await refreshActivity(new Set(['a']))
  const messages = state().sessionCache.a.messages
  assert.equal(state().sessionCache.a.title, '后台任务')
  assert.equal(messages[0].content, '原页输入')
  title = '改名后'
  calls.length = 0
  await refreshActivity(new Set(), new Set(['a']))
  assert.deepEqual(calls, ['/sessions/activity', '/sessions?sid=a'])
  assert.equal(state().sessionCache.a.title, title)
  assert.equal(state().sessions[0].title, title)
  assert.equal(state().sessionCache.a.messages, messages)
  assert.equal(getDraft('a').text, '草稿')
})

test('慢到的跨页标题不能覆盖本页刚确认的改名', async (t) => {
  prepare(t)
  const delayed = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions/a/title') {
      return Response.json({ title: '本页新标题' })
    }
    assert.equal(url, '/sessions?sid=a')
    return delayed.promise
  })
  const refreshing = refreshActivity(new Set(), new Set(['a']))
  await setImmediate()
  renameSession('a', '本页新标题')
  await setImmediate()
  delayed.resolve(Response.json([directoryRow('a', '在途旧标题')]))
  await refreshing
  assert.equal(state().sessionCache.a.title, '本页新标题')
  assert.equal(state().sessions[0].title, '本页新标题')
})

// 把跨页通知、轮询和普通的提示消失计时分开。每次手动触发一个真实的观察任务。
const observeActivity = (t, cleanup) => {
  document.hidden = false
  const listeners = { addEventListener() {}, removeEventListener() {} }
  Object.assign(document, listeners)
  let next = 0
  const timers = new Map()
  Object.assign(window, listeners, {
    setTimeout(callback, ms) { timers.set(++next, { callback, ms }); return next },
    clearTimeout(id) { timers.delete(id) },
  })
  const before = globalThis.BroadcastChannel
  let channel
  globalThis.BroadcastChannel = class {
    constructor() { channel = this }
    postMessage() {}
    close() {}
  }
  t.after(() => { globalThis.BroadcastChannel = before })
  cleanup.push(watchSessionActivity())
  const tasks = () => [...timers].filter(([, { callback }]) => callback.constructor.name === 'AsyncFunction')
  return {
    notify: (id, phase) => channel.onmessage({ data: { id, phase } }),
    delays: () => tasks().map(([, { ms }]) => ms),
    tick() {
      assert.equal(tasks().length, 1)
      const [id, { callback }] = tasks()[0]
      timers.delete(id)
      return callback()
    },
  }
}

test('跨页完成时短暂离线，退避重试成功后停止轮询', async (t) => {
  const cleanup = prepare(t)
  let attempts = 0
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions?sid=a') {
      return Response.json([directoryRow('a', '已恢复')])
    }
    assert.equal(url, '/history?sid=a')
    if (++attempts === 1) {
      throw new Error('offline')
    }
    return Response.json({ ...snapshot('a'), history: [{ role: 'user', text: '重试后' }] })
  })
  const observer = observeActivity(t, cleanup)
  observer.notify('a', 'finished')
  await observer.tick()
  assert.ok(observer.delays()[0] >= 2000)
  await observer.tick()
  assert.equal(attempts, 2)
  assert.deepEqual(observer.delays(), [])
  assert.equal(state().sessionCache.a.messages[0].content, '重试后')
})

test('已释放会话的历史 404 不重试，同批改名照常更新，草稿和原消息保留', async (t) => {
  const cleanup = prepare(t)
  const original = state().sessionCache.a.messages
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url)
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions?sid=a&sid=b') {
      return Response.json([directoryRow('b', '另一个会话的新标题')])
    }
    return Response.json({ detail: 'not open' }, { status: 404 })
  })
  setDraftText('a', '保留这段')
  const observer = observeActivity(t, cleanup)
  observer.notify('a', 'finished')
  observer.notify('b', 'renamed')
  await observer.tick()
  assert.deepEqual(calls, ['/sessions/activity', '/sessions?sid=a&sid=b', '/history?sid=a'])
  assert.equal(state().sessions.find(({ id }) => id === 'b').title, '另一个会话的新标题')
  assert.equal(state().remote.size, 0)
  assert.equal(state().sessionCache.a.messages, original)
  assert.equal(getDraft('a').text, '保留这段')
  assert.deepEqual(observer.delays(), [])
})

test('跨页历史就绪前保留忙态，期间仍能改名和编辑草稿', async (t) => {
  prepare(t)
  const delayed = Promise.withResolvers()
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url)
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions/a/title') {
      return Response.json({ title: '本页改名' })
    }
    if (url === '/history?sid=a') {
      return delayed.promise
    }
    throw new Error('不应提交 ' + url)
  })
  useChatStore.setState({ remote: new Map([['a', 'approval']]) })
  const refreshing = refreshActivity()
  await setImmediate()
  assert.equal(sessionActivity(state(), 'a'), 'running')
  setDraftText('a', '我在写')
  await sendMessage('a')
  renameSession('a', '本页改名')
  await setImmediate()
  setDraftText('a', '我在写第二句')
  delayed.resolve(Response.json({ ...snapshot('a'), history: [{ role: 'user', text: '来自另一个标签页' }] }))
  await refreshing
  assert.deepEqual(calls, ['/sessions/activity', '/history?sid=a', '/sessions/a/title'])
  assert.equal(sessionActivity(state(), 'a'), undefined)
  assert.equal(state().sessionCache.a.title, '本页改名')
  assert.equal(state().sessionCache.a.messages[0].content, '来自另一个标签页')
  assert.equal(getDraft('a').text, '我在写第二句')
})

test('切换还没完成就收到跨页完成，旧切换不能抹掉新历史或本页审批', async (t) => {
  prepare(t)
  const opening = Promise.withResolvers()
  const history = Promise.withResolvers()
  const calls = []
  const fetch = t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url)
    if (url === '/sessions/b/switch') {
      return opening.promise
    }
    if (url === '/sessions/activity') {
      return Response.json({})
    }
    if (url === '/sessions?sid=b') {
      return Response.json([directoryRow('b', '另一页的标题')])
    }
    return history.promise
  })
  selectSession('b')
  const refreshing = refreshActivity(new Set(['b']))
  await setImmediate()
  assert.deepEqual(calls, ['/sessions/b/switch', '/sessions/activity', '/sessions?sid=b'])
  assert.equal(state().sessions[0].title, '另一页的标题')
  opening.resolve(Response.json({ ...snapshot('b'), history: [{ role: 'user', text: '旧消息' }] }))
  await setImmediate()
  assert.equal(calls.at(-1), '/history?sid=b')
  setDraftText('b', '本页输入')
  await sendMessage('b')
  assert.equal(getDraft('b').text, '本页输入')
  history.resolve(Response.json({ ...snapshot('b'), history: [{ role: 'user', text: '另一页已完成' }] }))
  await refreshing
  fetch.mock.restore()
  const { streams } = interactiveStreams(t)
  await sendMessage('b')
  streams.get('b').emit({ type: 'approval_request', id: 'keep', name: 'edit', arguments: {} })
  await setImmediate()
  assert.equal(state().sessionCache.b.messages[0].content, '另一页已完成')
  assert.equal(state().sessionCache.b.messages[1].content, '本页输入')
  assert.equal(state().sessionCache.b.approvals[0].id, 'keep')
  assert.equal(sessionActivity(state(), 'b'), 'approval')
  streams.get('b').finish('completed')
  await setImmediate()
})

test('慢创建返回时只发送旧草稿，不清空另写的新内容', async (t) => {
  prepare(t)
  newChat()
  const delayed = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url === '/sessions/new') {
      return delayed.promise
    }
    assert.equal(url, '/chat')
    const { message, request_id } = JSON.parse(options.body)
    assert.equal(message, '先发送')
    const frames = [
      { type: 'user_message', rpc_id: request_id, text: message },
      { type: 'turn_end', reason: 'error', http_status: 401, code: 'HTTP_ERROR', message: 'invalid' },
    ]
    return new Response(frames.map((f) => 'data: ' + JSON.stringify(f) + '\n\n').join(''),
      { headers: { 'Content-Type': 'text/event-stream' } })
  })
  setDraftText(null, '先发送')
  const pending = sendMessage(null)
  setDraftText(null, '下一份草稿')
  delayed.resolve(Response.json(snapshot('c')))
  await pending
  await setImmediate()
  assert.equal(getDraft(null).text, '下一份草稿')
  assert.equal(state().sessionCache.c.messages.at(-1).error.status, 401)
})

import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveWorkspace } from '../src/services/api/mycoder.ts'
import { filterSessions, groupSessions, recentWorkspaces, workspaceName } from '../src/services/chat/sessionGroups.ts'
import { translate } from '../src/i18n/index.ts'
import { turnNotice } from '../src/services/chat/projection.ts'
import { describeReply } from '../src/services/chat/describe.ts'

const item = (id, title, workspace, workspaceOk = true) => ({ id, title, workspace, workspaceOk })

test('搜索在目录内按多关键词交集匹配，兼容路径分隔符、大小写和未命名会话', () => {
  const sessions = [item('web-1', '优化 API', 'H:\\Work\\demo'), item('web-2', '', '/work/example')]
  assert.equal(filterSessions(sessions, '   '), sessions)
  assert.deepEqual(filterSessions(sessions, ' API   work/DeMo   优化 '), [sessions[0]])
  assert.deepEqual(filterSessions(sessions, 'Web-2 \\work'), [sessions[1]])
  assert.deepEqual(filterSessions(sessions, '优化 Web-2'), [])
})

test('最近目录去重并跳过默认路径、不可用目录，保留最近四个', () => {
  const paths = ['/home', '', '/a', '/a', '/bad', '/b', '/c', '/d', '/e']
  const sessions = paths.map((path, index) => item(String(index), '', path, path !== '/bad'))
  assert.deepEqual(recentWorkspaces(sessions, '/home'), ['/a', '/b', '/c', '/d'])
  assert.equal(workspaceName('H:\\demo\\'), 'demo')
  assert.equal(workspaceName('/'), '/')
})

test('会话分组按本地日历日归类，夏令时切换不吞掉昨天', () => {
  const zone = process.env.TZ
  try {
    process.env.TZ = 'America/New_York'
    const clock = (day) => new Date(2026, 2, day, 0, 30).getTime()
    const groups = groupSessions([9, 8, 7].map((day) => ({ updatedAt: clock(day) })), clock(9), (key) => key)
    assert.deepEqual(groups.map(({ key }) => key), [
      'sessionHistoryTimelineLabelToday', 'sessionHistoryTimelineLabelYesterday', 'sessionHistoryTimelineLabel7days',
    ])
  } finally {
    if (zone === undefined) {
      delete process.env.TZ
    } else {
      process.env.TZ = zone
    }
  }
})

test('工作区预检只传目录，可独立取消且不创建会话', async (t) => {
  const controller = new AbortController()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/workspaces/resolve')
    assert.equal(options.signal, controller.signal)
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), { workspace: 'docs' })
    return Response.json({ workspace: '/project/docs' })
  })
  assert.deepEqual(await resolveWorkspace('docs', controller.signal), { workspace: '/project/docs' })
})

test('模型错误按状态码和流式原因翻译，错误原文不能盖住修复建议', () => {
  for (const [fields, key] of [
    [{ http_status: 401 }, 'replyInvalidApiKey'],
    [{ http_status: 402 }, 'replyInsufficientBalance'],
    [{ http_status: 429 }, 'replyRateLimited'],
    [{ http_status: 503 }, 'completionServerBusyToast'],
    [{ code: 'TRANSPORT' }, 'agentProviderNetwork'],
    [{ code: 'INVALID_STREAM' }, 'agentInvalidStream'],
    [{ code: 'INCOMPLETE_STREAM' }, 'agentStreamInterrupted'],
    [{ code: 'EMPTY_RESPONSE' }, 'agentEmptyResponse'],
    [{ code: 'CONTENT_FILTER' }, 'agentContentFiltered'],
    [{ code: 'INSUFFICIENT_SYSTEM_RESOURCE' }, 'completionServerBusyToast'],
    [{ reason: 'max-tokens' }, 'agentOutputLimit'],
  ]) {
    const notice = turnNotice('id', { reason: 'error', message: 'raw detail', ...fields }, 0)
    assert.equal(describeReply(notice).text, translate(key))
  }
})

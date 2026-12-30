import { translate } from '../../i18n/index.js'
import { monthKey } from '../../utils/format.js'
import type { ChatSummary } from '../api/mycoder.js'
import type { SessionSummary } from './types.js'

const DAY = 86_400_000

// 把当地年月日映射为日序号，避免夏令时切换日不足或超过 24 小时导致日期分组漂移。
const dayNumber = (time: number) => {
  const date = new Date(time)
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY
}

const searchable = (value: string) => value.toLowerCase().replaceAll('\\', '/')

/** 只搜已加载的目录，不为键入的每一个字去读会话历史。多个关键词可以分属标题和路径。 */
export const filterSessions = (sessions: ChatSummary[], query: string) => {
  const keywords = searchable(query.trim()).split(/\s+/)
  if (!keywords[0]) {
    return sessions
  }
  return sessions.filter(({ id, title, workspace }) => {
    const text = searchable([title, workspace, id].join('\n'))
    return keywords.every((keyword) => text.includes(keyword))
  })
}

/** 会话目录已经按最近活动排序。同一路径只出现一次，失效的目录不能成为快捷入口。 */
export const recentWorkspaces = (sessions: ChatSummary[], defaultPath: string) => {
  const paths = new Set<string>()
  for (const { workspace, workspaceOk } of sessions) {
    if (workspace && workspaceOk && workspace !== defaultPath) {
      paths.add(workspace)
      if (paths.size === 4) {
        break
      }
    }
  }
  return [...paths]
}

export const workspaceName = (path: string) => path.split(/[\\/]/).filter(Boolean).at(-1) || path

/** 分组：今天 / 昨天 / 7 天内 / 30 天内 / 按月 */
export const groupSessions = <T extends SessionSummary>(sessions: T[], now: number, t = translate) => {
  const groups: { key: string; label: string; sessions: T[] }[] = []
  const today = dayNumber(now)
  for (const session of sessions) {
    const diff = today - dayNumber(session.updatedAt)
    const key =
      diff <= 0
        ? 'sessionHistoryTimelineLabelToday'
        : diff <= 1
          ? 'sessionHistoryTimelineLabelYesterday'
          : diff < 7
            ? 'sessionHistoryTimelineLabel7days'
            : diff < 30
              ? 'sessionHistoryTimelineLabel30days'
              : null
    const groupKey = key ?? monthKey(session.updatedAt) ?? ''
    const last = groups.at(-1)
    if (last?.key === groupKey) {
      last.sessions.push(session)
    } else {
      groups.push({ key: groupKey, label: key ? t(key) : groupKey, sessions: [session] })
    }
  }
  return groups
}

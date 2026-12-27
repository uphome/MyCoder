import type { TranslationKey } from '../../i18n/index.js'
import type { sessionActivity } from '../../services/chat/store.js'

type Activity = ReturnType<typeof sessionActivity>

// 会话行和折叠入口使用同一套文案，只有前三种状态仍占用会话。
export const activityLabels = {
  running: 'sessionRunning',
  approval: 'sessionApproval',
  compacting: 'sessionCompacting',
  done: 'agentDone',
  error: 'agentError',
} as const satisfies Record<NonNullable<Activity>, TranslationKey>

export const isBusyActivity = (activity: Activity) =>
  activity === 'running' || activity === 'approval' || activity === 'compacting'

import { formatDate } from '../../utils/format.js'
import * as db from './db.js'
import type { Session } from './types.js'

export { BackupError } from './history/errors.js'

/** 老版本在浏览器独立存档。导出只读原库，不能把服务端日志与旧分支混在一起。 */
export const exportHistory = async (): Promise<{ name: string; blob: Blob } | null> => {
  const summaries = await db.loadSessionSummaries()
  if (summaries.length === 0) {
    return null
  }
  async function* readSessions(): AsyncGenerator<Session> {
    for (const { id } of summaries) {
      const session = await db.loadSession(id)
      if (!session) {
        throw new Error(`找不到本地会话 ${id}`)
      }
      yield session
    }
  }
  const { exportArchive } = await import('./history/exportArchive.js')
  const blob = await exportArchive(readSessions())
  return { name: `deepseek_data-${formatDate(new Date())}.zip`, blob }
}

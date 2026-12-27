import { useState } from 'react'
import { useTranslate } from '../../i18n/index.js'
import type { Approval, HostedSession, QueueAction, QueueItem, Todo } from '../../services/api/mycoder.js'
import { changeQueue, compact, respond, useChatStore } from '../../services/chat/store.js'
import type { AgentTool } from '../../services/chat/types.js'
import { Button } from '../base/Button.js'
import { IconChevronDownOutline14, IconChevronRightOutline14 } from '../base/icons.js'
import { Modal } from '../base/Modal.js'
import { showToast } from '../base/toastState.js'
import { Markdown } from '../markdown/Markdown.js'
import styles from './AgentActivity.module.css'

/** 收起时也显示作用对象。原始参数和输出按纯文本保留，结果中的 HTML 不能执行。 */
const toolTarget = (raw: string) => {
  try {
    const args = JSON.parse(raw)
    const target = args.file_path ?? args.command ?? args.pattern ?? args.path ?? args.name
    return typeof target === 'string' ? target : ''
  } catch {
    return ''
  }
}

export const ToolCard = ({ tool, streaming }: { tool: AgentTool; streaming: boolean }) => {
  const t = useTranslate()
  const [open, setOpen] = useState(false)
  const result = tool.result
  const status = result ? (result.is_error ? 'error' : 'done') : streaming ? 'wip' : 'stopped'
  const labels = { done: 'agentDone', error: 'agentError', wip: 'agentWait', stopped: 'agentNoResult' } as const
  return (
    <div className={styles.tool}>
      <button type="button" className={styles.toolHeader} aria-expanded={open}
        onClick={() => setOpen((value) => !value)}>
        <span className={styles.dot} data-status={status} />
        <strong>{tool.name}</strong>
        <span className={styles.target}>{toolTarget(tool.arguments)}</span>
        <span className={styles.toolStatus}>{t(labels[status])}</span>
        {open ? <IconChevronDownOutline14 /> : <IconChevronRightOutline14 />}
      </button>
      {open && (
        <div className={styles.toolBody}>
          <div className={styles.label}>{t('agentArgs')}</div>
          <pre>{tool.arguments || t('agentEmpty')}</pre>
          {result && (
            <>
              <div className={styles.label}>{t('agentResult')}</div>
              <pre>{result.content || t('agentEmpty')}</pre>
              {result.truncated && <div className={styles.label}>{t('agentPreview', { count: result.chars })}</div>}
            </>
          )}
        </div>
      )}
    </div>
  )
}

export const Checkpoint = ({ checkpoint, id }: { checkpoint: { text: string; hidden?: [number, number] }; id: string }) => {
  const t = useTranslate()
  const hidden = checkpoint.hidden
  return (
    <details className={styles.checkpoint}>
      <summary>{t('agentCheckpoint')}</summary>
      {hidden && <div className={styles.label}>{t('agentHidden', { from: hidden[0], to: hidden[1] })}</div>}
      <Markdown content={checkpoint.text} loading={false} cacheKey={id} disableLink />
    </details>
  )
}

const QueueRow = ({ session, item }: { session: HostedSession; item: QueueItem }) => {
  const t = useTranslate()
  const remote = useChatStore((state) => state.remote.has(session.id))
  const [draft, setDraft] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const change = async (action: QueueAction) => {
    setBusy(true)
    try {
      await changeQueue(session.id, item.id, action)
      setDraft(null)
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('agentQueueFailed'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={styles.queueRow}>
      {remote ? <span>{item.text}</span> : draft !== null ? <>
        <textarea aria-label={t('editMessage')} autoFocus value={draft} disabled={busy}
          onChange={(event) => setDraft(event.target.value)} />
        <Button size="s" disabled={busy} variant="outlined" onClick={() => setDraft(null)}>{t('cancel')}</Button>
        <Button size="s" disabled={busy || !draft.trim()}
          onClick={() => void change({ kind: 'edit', text: draft.trim() })}>{t('agentSave')}</Button>
      </> : <>
        <span title={item.text}>{item.text}</span>
        <Button size="s" disabled={busy} variant="outlined" onClick={() => setDraft(item.text)}>{t('editMessage')}</Button>
        {item.placement === 'queued' && <Button size="s" disabled={busy} variant="outlined"
          onClick={() => void change({ kind: 'steer' })}>{t('agentSteer')}</Button>}
        <Button size="s" disabled={busy} variant="outlined"
          onClick={() => void change({ kind: 'remove' })}>{t('agentRemove')}</Button>
      </>}
    </div>
  )
}

export const PendingQueue = ({ session, placement }: { session: HostedSession; placement: QueueItem['placement'] }) => {
  const t = useTranslate()
  const rows = session.queue.filter((item) => item.placement === placement)
  if (!rows.length) {
    return null
  }
  return (
    <div className={styles.queue}>
      <div className={styles.label}>{t(placement === 'queued' ? 'agentQueue' : 'agentQueuedSteer')}</div>
      {rows.map((item) => <QueueRow key={item.id} session={session} item={item} />)}
    </div>
  )
}

export const ApprovalCard = ({ session, approval }: { session: HostedSession; approval: Approval }) => {
  const t = useTranslate()
  const [busy, setBusy] = useState(false)
  const decide = async (approved: boolean) => {
    setBusy(true)
    try {
      await respond(session.id, approval.id, approved)
    } catch (error) {
      showToast(error instanceof Error ? error.message : t('approvalFailed'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={styles.approval} role="alert">
      <strong>{t('approvalTitle')} · {approval.name}</strong>
      <div className={styles.label}>{session.workspace}</div>
      <pre>{JSON.stringify(approval.arguments, null, 2)}</pre>
      <div className={styles.actions}>
        <Button size="s" disabled={busy} variant="outlined" onClick={() => void decide(false)}>{t('approvalDeny')}</Button>
        <Button size="s" disabled={busy} onClick={() => void decide(true)}>{t('approvalAllow')}</Button>
      </div>
    </div>
  )
}

export const TaskList = ({ todos }: { todos: Todo[] }) => {
  const t = useTranslate()
  if (!todos.length) {
    return null
  }
  const done = todos.filter((todo) => todo.status === 'completed').length
  return (
    <details className={styles.tasks}>
      <summary>{t('agentTasks', { done, total: todos.length })}</summary>
      {todos.map((todo, index) => <div key={index} data-status={todo.status}>{todo.content}</div>)}
    </details>
  )
}

/** 小屏上只常驻占用圆环，详细用量和压缩操作按需打开。脚本模型不能生成压缩摘要。 */
export const ContextDock = ({ sid }: { sid: string }) => {
  const t = useTranslate()
  const [open, setOpen] = useState(false)
  const context = useChatStore((state) => state.sessionCache[sid]?.context)
  const fake = useChatStore((state) => state.meta?.fake)
  const compacting = useChatStore((state) => state.compacting.includes(sid))
  const streaming = useChatStore((state) => Object.hasOwn(state.streaming, sid))
  const remote = useChatStore((state) => state.remote.has(sid))
  if (!context) {
    return null
  }
  const label = t('agentContext', { percent: context.percent })
  const usage = context.session
  return (
    <>
      <button type="button" className={styles.context} title={label} aria-label={label} onClick={() => setOpen(true)}>
        <svg width="20" height="20" viewBox="0 0 20 20" fill="none" strokeWidth="2.5" aria-hidden>
          <circle cx="10" cy="10" r="7" stroke="var(--dsw-alias-border-l2)" />
          <circle cx="10" cy="10" r="7" stroke="currentColor" pathLength="100" transform="rotate(-90 10 10)"
            strokeDasharray={context.percent + ' 100'} />
        </svg>
      </button>
      {open && (
        <Modal title={t('agentContextLabel')} closable onClose={() => setOpen(false)}
          footer={!fake && <Button disabled={streaming || compacting || remote} onClick={() => void compact(sid)}>
            {t(compacting ? 'agentCompacting' : 'agentCompact')}
          </Button>}>
          <strong>{label}</strong>
          <p>{t('agentContextDetail', { used: context.used.toLocaleString(), limit: context.window.toLocaleString() })}</p>
          {usage && <p>{t('agentTotal', { total: usage.total_tokens.toLocaleString() })}</p>}
          {usage?.cache_hit_pct !== undefined && <p>{t('agentCache', { percent: usage.cache_hit_pct })}</p>}
        </Modal>
      )}
    </>
  )
}

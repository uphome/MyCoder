import clsx from 'clsx'
import { memo } from 'react'
import { useTranslate } from '../../i18n/index.js'
import { IconWarningOutline16 } from '../base/icons.js'
import { describeReply } from '../../services/chat/describe.js'
import type { AssistantMessage as Reply } from '../../services/chat/types.js'
import { Markdown } from '../markdown/Markdown.js'
import { CopyButton } from './CopyButton.js'
import { ReplyArea } from './ReplyArea.js'
import { useReplyView } from './useReplyView.js'
import { Checkpoint, ToolCard } from './AgentActivity.js'
import styles from './AssistantMessage.module.css'

export const AssistantMessage = memo(function AssistantMessage({
  message, isLast, streaming,
}: {
  message: Reply
  isLast: boolean
  streaming: boolean
}) {
  const t = useTranslate()
  const view = useReplyView(message, streaming)
  const notice = streaming ? null : describeReply(message)
  const waiting = streaming && view.steps.length === 0 && !view.answer && !message.tools?.length
  if (message.checkpoint) {
    return <Checkpoint id={message.id} checkpoint={message.checkpoint} />
  }
  return (
    <div className={styles.message}>
      <ReplyArea message={message} view={view} streaming={streaming}
        hasResponse={!!view.answer || !!message.tools?.length} />
      {view.answer ? (
        <Markdown
          className="ds-assistant-message-main-content"
          content={view.answer.markdown}
          loading={streaming}
          cacheKey={message.id}
          disableLink={false}
          sources={view.sources}
        />
      ) : null}
      {message.tools?.map((tool) => (
        <ToolCard key={tool.call_id} tool={tool} streaming={streaming} />
      ))}
      {waiting ? (
        <div className={styles.waiting} role="status" aria-label={t('agentWait')}>
          {[0, 1, 2].map((index) => <span key={index} className={styles.waitingDot} />)}
        </div>
      ) : null}
      {notice ? (
        <div className={styles.notice} role="alert"><IconWarningOutline16 /><span>{notice.text}</span></div>
      ) : null}
      {!streaming && (view.answer?.text || message.status === 'stopped') ? (
        <div className={styles.bottom}>
          <div className={clsx(styles.actions, isLast && styles.alwaysShow)}>
            {view.answer?.text ? <CopyButton text={view.answer.text} /> : null}
            {message.status === 'stopped' ? t('agentStopped') : null}
          </div>
        </div>
      ) : null}
    </div>
  )
})

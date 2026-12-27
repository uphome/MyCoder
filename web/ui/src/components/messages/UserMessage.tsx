import clsx from 'clsx'
import { memo } from 'react'
import type { UserMessage as UserMessageType } from '../../services/chat/types.js'
import { CopyButton } from './CopyButton.js'
import styles from './UserMessage.module.css'

/** 已发送的提问来自服务端日志，保留复制操作，避免本地编辑分支与实际上下文分离。 */
export const UserMessage = memo(function UserMessage({
  message,
  isFirst,
  isLast,
}: {
  message: UserMessageType
  isFirst: boolean
  isLast: boolean
}) {
  return (
    <div className={clsx(styles.container, isFirst && styles.isFirst)}>
      <div className={styles.bubble}>{message.content}</div>
      <div className={styles.bottom}>
        <div className={clsx(styles.actions, isLast && styles.alwaysShow)}>
          <CopyButton text={message.content} />
        </div>
      </div>
    </div>
  )
})

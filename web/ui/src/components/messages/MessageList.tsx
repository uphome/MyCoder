import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useIsMobile } from '../../app/viewport.js'
import { useTranslate } from '../../i18n/index.js'
import type { HostedSession } from '../../services/api/mycoder.js'
import { IconChevronDownOutline14 } from '../base/icons.js'
import { ApprovalCard, PendingQueue } from './AgentActivity.js'
import { closeSearchPanel } from '../search/searchPanelState.js'
import { AssistantMessage } from './AssistantMessage.js'
import { ScrollToBottomContext } from './scrollContext.js'
import { UserMessage } from './UserMessage.js'
import styles from './MessageList.module.css'

/** 距底部小于该值时视为在底部，流式内容增长时跟随 */
const STICKY_THRESHOLD = 40

export const MessageList = ({
  session,
  streaming,
  footer,
}: {
  session: HostedSession
  streaming: boolean
  footer: React.ReactNode
}) => {
  const isMobile = useIsMobile()
  const t = useTranslate()
  const scrollRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const dockRef = useRef<HTMLDivElement>(null)
  const stickyRef = useRef(true)
  const [following, setFollowing] = useState(true)
  const scrollTopRef = useRef(0)
  const messages = session.messages
  const lastMessageId = messages.at(-1)?.id
  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current
    if (el && stickyRef.current) {
      el.scrollTop = el.scrollHeight
      scrollTopRef.current = el.scrollTop
    }
  }, [])
  const followLatest = useCallback(() => {
    stickyRef.current = true
    setFollowing(true)
    scrollToBottom()
  }, [scrollToBottom])

  // 内容、键盘和输入框高度变化时，继续遵循当前跟随状态。
  useLayoutEffect(() => {
    const content = contentRef.current
    const scroll = scrollRef.current
    if (!content || !scroll) {
      return
    }
    const observer = new ResizeObserver(scrollToBottom)
    observer.observe(content)
    observer.observe(scroll)
    if (dockRef.current) {
      observer.observe(dockRef.current)
    }
    return () => observer.disconnect()
  }, [isMobile, scrollToBottom])

  // 切会话或用户主动发言时滚到底部。阅读旧消息时，后续工具步骤和压缩点不应抢走滚动位置。
  const lastUserId = streaming && messages.at(-1)?.role === 'user' ? lastMessageId : undefined
  useLayoutEffect(() => {
    if (lastUserId) {
      followLatest()
    }
  }, [lastUserId, followLatest])
  useLayoutEffect(followLatest, [session.id, followLatest])

  useEffect(closeSearchPanel, [session.id, lastMessageId])

  // 跨移动端断点时切换滚动层，并保持输入框及当前阅读位置。
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el) {
      return
    }
    if (stickyRef.current) {
      scrollToBottom()
    } else {
      el.scrollTop = scrollTopRef.current
    }
    const onScroll = () => {
      const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < STICKY_THRESHOLD
      // 仅在用户向上滚动时停止跟随底部，布局或内容增高时保持跟随状态。
      if (nearBottom !== stickyRef.current && (nearBottom || el.scrollTop < scrollTopRef.current)) {
        stickyRef.current = nearBottom
        setFollowing(nearBottom)
      }
      scrollTopRef.current = el.scrollTop
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [isMobile, scrollToBottom])

  const lastIndex = messages.length - 1
  return (
    <ScrollToBottomContext.Provider value={scrollToBottom}>
      <div ref={isMobile ? undefined : scrollRef} className={styles.container}>
        <div ref={isMobile ? scrollRef : undefined} className={styles.scroll}>
          <div ref={contentRef} className={styles.column}>
            {messages.map((message, index) =>
              message.role === 'user' ? (
                <UserMessage
                  key={message.id}
                  message={message}
                  isFirst={index === 0}
                  isLast={index === lastIndex || index === lastIndex - 1}
                />
              ) : (
                <AssistantMessage
                  key={message.id}
                  message={message}
                  isLast={index === lastIndex}
                  streaming={streaming && index === lastIndex}
                />
              )
            )}
            <PendingQueue session={session} placement="steering" />
            {session.approvals.map((approval) => (
              <ApprovalCard key={approval.id} session={session} approval={approval} />
            ))}
          </div>
        </div>
        <div className={styles.dock} ref={dockRef}>
          {!following && (
            <button type="button" className={styles.jump} onClick={followLatest}
              aria-label={t(session.approvals.length ? 'approvalPending' : 'sessionLatest')}
              title={t('sessionLatest')}>
              {session.approvals.length > 0 && <span>{t('approvalPending')}</span>}
              <IconChevronDownOutline14 />
            </button>
          )}
          {footer}
        </div>
      </div>
    </ScrollToBottomContext.Provider>
  )
}

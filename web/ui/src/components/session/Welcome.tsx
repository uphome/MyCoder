import { useRef } from 'react'
import { useIsMobile } from '../../app/viewport.js'
import { useTranslate } from '../../i18n/index.js'
import { setDraftText, useDrafts } from '../../services/chat/drafts.js'
import { useChatStore } from '../../services/chat/store.js'
import { IconDataOutline16, IconSearchOutline16, IconCheckOutline16 } from '../base/icons.js'
import { ChatInput } from '../chatInput/ChatInput.js'
import { MobileHeader } from './MobileHeader.js'
import styles from './Welcome.module.css'

/** 示例只填入草稿，由用户确认工作区和具体任务后再发送。 */
export const Welcome = () => {
  const t = useTranslate()
  const isMobile = useIsMobile()
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const fake = useChatStore((state) => state.meta?.fake)
  const hasDraft = useDrafts((state) => !!state.drafts.get(null)?.text)
  const prompts = fake
    ? [[t('agentDemoPrompt'), t('agentDemoTask'), IconDataOutline16]] as const
    : [
        [t('agentPromptOne'), t('agentTaskOne'), IconDataOutline16],
        [t('agentPromptTwo'), t('agentTaskTwo'), IconSearchOutline16],
        [t('agentPromptThree'), t('agentTaskThree'), IconCheckOutline16],
      ] as const
  return (
    <div className={styles.container}>
      {isMobile ? <MobileHeader /> : null}
      <div className={styles.welcome}>
        <div className={styles.greeting}>{t('welcomeMessageChat250808')}</div>
        <ChatInput sessionId={null} inputRef={inputRef} />
        <div className={styles.prompts}>
          {!hasDraft && prompts.map(([label, text, Icon]) => (
            <button type="button" key={label} onClick={() => {
              setDraftText(null, text)
              inputRef.current?.focus()
            }}>
              <Icon />{label}
            </button>
          ))}
        </div>
        {isMobile ? <div className={styles.caveat}>{t('contentCaveat')}</div> : null}
      </div>
    </div>
  )
}

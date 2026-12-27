import clsx from 'clsx'
import { memo, useRef, useState } from 'react'
import { IconChevronDownOutline14, IconSendOutline16, IconStopFill16 } from '../base/icons.js'
import { Button } from '../base/Button.js'
import { Modal } from '../base/Modal.js'
import { useIsMobile } from '../../app/viewport.js'
import { setDraftText, useDrafts } from '../../services/chat/drafts.js'
import { sendMessage, setWorkspace, stopReply, useChatStore } from '../../services/chat/store.js'
import { useTranslate } from '../../i18n/index.js'
import { ContextDock } from '../messages/AgentActivity.js'
import { openSettings } from '../settings/settingsDialogState.js'
import styles from './ChatInput.module.css'

/** 新对话可以选择目录。打开已有对话时只能查看，以免把同一份日志指向另一棵目录树。 */
const Workspace = ({ sessionId }: { sessionId: string | null }) => {
  const t = useTranslate()
  const meta = useChatStore((state) => state.meta)
  const path = useChatStore((state) => sessionId === null
    ? state.workspace || state.meta?.workspace
    : state.sessionCache[sessionId]?.workspace) ?? ''
  const [draft, setDraft] = useState<string | null>(null)
  const close = () => setDraft(null)
  const apply = () => {
    setWorkspace(draft?.trim() || meta?.workspace || '')
    close()
  }
  const editable = sessionId === null
  const label = editable ? t('workspaceLabel') : t('workspaceFixed')
  const folder = path.split(/[\\/]/).filter(Boolean).at(-1) || path
  return (
    <>
      <button type="button" className={styles.workspace} title={path}
        aria-label={label + ' · ' + path} onClick={() => setDraft(path)}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.7" strokeLinejoin="round" aria-hidden>
          <path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
        </svg>
        <span>{folder || t('workspaceLabel')}</span>
        {editable && <IconChevronDownOutline14 />}
      </button>
      {draft !== null && (
        <Modal title={label} onClose={close} closable
          footer={editable && <>
            <Button variant="outlined" onClick={() => setDraft(meta?.workspace ?? '')}>{t('workspaceDefault')}</Button>
            <Button onClick={apply}>{t('workspaceApply')}</Button>
          </>}>
          {editable ? <>
            <input aria-label={t('workspaceLabel')} value={draft} autoFocus
              onFocus={(event) => event.target.select()}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  apply()
                }
              }}
              placeholder={t('workspaceExample')} className={styles.pathInput} />
            <p className={styles.hint}>{t('workspaceHint', { cwd: meta?.cwd ?? '' })}</p>
          </> : <div className={styles.path}>{path}</div>}
        </Modal>
      )}
    </>
  )
}

/** 输入框复用上游布局，运行模式来自宿主，正在执行时另留一个明确的插队入口。 */
export const ChatInput = memo(function ChatInput({ sessionId }: { sessionId: string | null }) {
  const t = useTranslate()
  const isMobile = useIsMobile()
  const text = useDrafts((state) => state.drafts.get(sessionId)?.text ?? '')
  const streaming = useChatStore((state) => sessionId !== null && Object.hasOwn(state.streaming, sessionId))
  const remote = useChatStore((state) => sessionId === null ? undefined : state.remote.get(sessionId))
  const busy = useChatStore((state) => sessionId === null ? state.creating : state.compacting.includes(sessionId))
  const meta = useChatStore((state) => state.meta)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const canSend = !!text.trim() && !busy && !remote
  const send = () => {
    if (!canSend) {
      return
    }
    void sendMessage(sessionId)
    if (isMobile) {
      textareaRef.current?.blur()
    } else {
      textareaRef.current?.focus()
    }
  }
  const placeholder = t(streaming ? 'agentSteerHint' : 'chatInputPlaceholderChat')
  return (
    <div className={clsx(styles.wrapper, sessionId === null ? styles.home : styles.session)}>
      {remote && <div className={styles.remote} role="status">
        {t(remote === 'approval' ? 'agentOtherApproval' : 'agentOtherTab')}
      </div>}
      <div className={styles.textareaWrapper}>
        <textarea
          ref={textareaRef}
          className={styles.textarea}
          placeholder={placeholder}
          aria-label={placeholder}
          rows={2}
          autoFocus={!isMobile}
          value={text}
          disabled={busy}
          onChange={(event) => setDraftText(sessionId, event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              send()
            }
          }}
        />
        <div className={styles.mirror} aria-hidden>{text + '\n'}</div>
      </div>
      <div className={styles.functionRow}>
        <div className={styles.toggles}>
          <Workspace key={sessionId} sessionId={sessionId} />
          <button type="button" className={styles.mode} onClick={() => openSettings('data')}
            title={meta?.fake ? t('agentDemoHint') : meta?.model}>
            {meta?.fake ? t('agentDemo') : meta?.model}
          </button>
        </div>
        {sessionId && <ContextDock key={sessionId} sid={sessionId} />}
        {streaming && sessionId && (
          <button type="button" className={styles.sendButton} aria-label={t('chatInputStopButtonTooltip')}
            title={t('chatInputStopButtonTooltip')} onClick={() => stopReply(sessionId)}><IconStopFill16 /></button>
        )}
        {(!streaming || canSend) && (
          <button type="button" className={clsx(styles.sendButton, !canSend && styles.disabled)}
            aria-label={t(streaming ? 'agentSteer' : 'send')} title={t(streaming ? 'agentSteer' : 'send')}
            disabled={!canSend} onClick={send}><IconSendOutline16 /></button>
        )}
      </div>
    </div>
  )
})

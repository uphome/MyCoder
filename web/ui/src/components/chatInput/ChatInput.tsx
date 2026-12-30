import clsx from 'clsx'
import { memo, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { IconChevronDownOutline14, IconSendOutline16, IconStopFill16 } from '../base/icons.js'
import { Button } from '../base/Button.js'
import { Modal } from '../base/Modal.js'
import { useIsMobile } from '../../app/viewport.js'
import { MyCoderApiError, resolveWorkspace } from '../../services/api/mycoder.js'
import { setDraftText, useDrafts } from '../../services/chat/drafts.js'
import { recentWorkspaces, workspaceName } from '../../services/chat/sessionGroups.js'
import { sendMessage, setWorkspace, stopReply, useChatStore } from '../../services/chat/store.js'
import { useTranslate } from '../../i18n/index.js'
import { ContextDock } from '../messages/AgentActivity.js'
import { openSettings } from '../settings/settingsDialogState.js'
import styles from './ChatInput.module.css'

/** 弹窗只维护候选路径。关闭弹窗后，迟到的校验结果不能更改下一次发送的目录。 */
const WorkspacePicker = ({ path, close }: { path: string; close: () => void }) => {
  const t = useTranslate()
  const meta = useChatStore((state) => state.meta)
  const sessions = useChatStore((state) => state.sessions)
  const recent = recentWorkspaces(sessions, meta?.workspace ?? '')
  const [draft, setDraft] = useState(path)
  const [error, setError] = useState('')
  const [checking, setChecking] = useState(false)
  const pending = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => pending.current?.abort(), [])
  const cancel = () => {
    pending.current?.abort()
    close()
  }
  const change = (value: string) => {
    setDraft(value)
    setError('')
  }
  const apply = async () => {
    if (pending.current) {
      return
    }
    const controller = new AbortController()
    pending.current = controller
    setChecking(true)
    setError('')
    try {
      const result = await resolveWorkspace(draft.trim() || meta?.workspace || '', controller.signal)
      if (!controller.signal.aborted) {
        setWorkspace(result.workspace)
        close()
      }
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(t(cause instanceof MyCoderApiError && cause.status === 400
          ? 'workspaceInvalid' : 'workspaceCheckFailed'))
      }
    } finally {
      pending.current = null
      setChecking(false)
    }
  }
  return (
    <Modal title={t('workspaceLabel')} onClose={cancel} closable className={styles.picker}
      footer={<>
        <Button variant="outlined" disabled={checking} onClick={() => change(meta?.workspace ?? '')}>
          {t('workspaceDefault')}
        </Button>
        <Button disabled={checking} onClick={() => void apply()}>
          {t(checking ? 'workspaceChecking' : 'workspaceApply')}
        </Button>
      </>}>
      <input aria-label={t('workspaceLabel')} value={draft} autoFocus readOnly={checking}
        aria-invalid={!!error} spellCheck={false} autoComplete="off"
        onFocus={(event) => event.target.select()}
        onChange={(event) => change(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            void apply()
          }
        }}
        placeholder={t('workspaceExample')} className={styles.pathInput} />
      {error && <div className={styles.error} role="alert">{error}</div>}
      <p className={styles.hint}>{t('workspaceHint', { cwd: meta?.cwd ?? '' })}</p>
      {recent.length > 0 && <div className={styles.recent}>
        <span>{t('workspaceRecent')}</span>
        {recent.map((value) => (
          <button key={value} type="button" disabled={checking} title={value}
            aria-pressed={draft === value} onClick={() => change(value)}>{value}</button>
        ))}
      </div>}
    </Modal>
  )
}

/** 新对话可以选择目录。打开已有对话时只能查看，以免把同一份日志指向另一棵目录树。 */
const Workspace = ({ sessionId }: { sessionId: string | null }) => {
  const t = useTranslate()
  const path = useChatStore((state) => sessionId === null
    ? state.workspace || state.meta?.workspace
    : state.sessionCache[sessionId]?.workspace) ?? ''
  const creating = useChatStore((state) => sessionId === null && state.creating)
  const [open, setOpen] = useState(false)
  const close = () => setOpen(false)
  const editable = sessionId === null
  const label = editable ? t('workspaceLabel') : t('workspaceFixed')
  const folder = workspaceName(path)
  return (
    <>
      <button type="button" className={styles.workspace} title={path}
        aria-label={label + ' · ' + path} onClick={() => setOpen(true)} disabled={creating}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.7" strokeLinejoin="round" aria-hidden>
          <path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
        </svg>
        <span>{folder || t('workspaceLabel')}</span>
        {editable && <IconChevronDownOutline14 />}
      </button>
      {open && (editable
        ? <WorkspacePicker path={path} close={close} />
        : <Modal title={label} onClose={close} closable><div className={styles.path}>{path}</div></Modal>
      )}
    </>
  )
}

/** 输入框复用上游布局，运行模式来自宿主，正在执行时另留一个明确的插队入口。 */
export const ChatInput = memo(function ChatInput({ sessionId, inputRef }: {
  sessionId: string | null
  inputRef?: RefObject<HTMLTextAreaElement>
}) {
  const t = useTranslate()
  const isMobile = useIsMobile()
  const text = useDrafts((state) => state.drafts.get(sessionId)?.text ?? '')
  const streaming = useChatStore((state) => sessionId !== null && Object.hasOwn(state.streaming, sessionId))
  const remote = useChatStore((state) => sessionId === null ? undefined : state.remote.get(sessionId))
  const busy = useChatStore((state) => sessionId === null ? state.creating : state.compacting.includes(sessionId))
  const meta = useChatStore((state) => state.meta)
  const localRef = useRef<HTMLTextAreaElement>(null)
  const textareaRef = inputRef ?? localRef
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

import clsx from 'clsx'
import { useEffect, useMemo, useState, type RefObject } from 'react'
import { useTranslate } from '../../i18n/index.js'
import { IconCloseOutline16, IconPanelLeftOutline16, IconSearchOutline16, IconSettingsOutline16, NewChatIcon } from '../base/icons.js'
import { setSiderCollapsed } from '../../services/settings.js'
import { filterSessions, groupSessions } from '../../services/chat/sessionGroups.js'
import { newChat, removeSession, selectSession, sessionActivity, useChatStore } from '../../services/chat/store.js'
import type { SessionSummary } from '../../services/chat/types.js'
import { Button } from '../base/Button.js'
import { IconButton } from '../base/IconButton.js'
import { Modal } from '../base/Modal.js'
import { showToast } from '../base/toastState.js'
import { openSettings } from '../settings/settingsDialogState.js'
import { closeMobileSider, useMobileSider } from './mobileSiderState.js'
import { SessionItem } from './SessionItem.js'
import { isBusyActivity } from './sessionActivity.js'
import styles from './Sider.module.css'

/** 展开的侧边栏：名称与收起按钮、开启新对话、按时间分组的会话列表、底部设置；移动端放在抽屉里，收起按钮关闭抽屉 */
export const Sider = ({ mobile = false, searchRef }: { mobile?: boolean; searchRef: RefObject<HTMLInputElement> }) => {
  const t = useTranslate()
  const sessions = useChatStore((state) => state.sessions)
  const activeId = useChatStore((state) => state.activeId)
  const [now, setNow] = useState(Date.now)
  const [query, setQuery] = useState('')
  const filtered = useMemo(() => filterSessions(sessions, query), [sessions, query])
  const groups = useMemo(() => groupSessions(filtered, now, t), [filtered, now, t])
  const showWorkspace = sessions.some((session) => session.workspace !== sessions[0].workspace)
  const select = (id: string) => {
    selectSession(id)
    setQuery('')
    closeMobileSider()
  }
  const [deleting, setDeleting] = useState<SessionSummary | null>(null)
  const [deletePending, setDeletePending] = useState(false)
  const activeBusy = useChatStore((state) =>
    state.activeId !== null && isBusyActivity(sessionActivity(state, state.activeId)))
  // 确认框打开后，另一个页面仍可能启动这个会话。
  const deleteBusy = useChatStore((state) =>
    deleting !== null && isBusyActivity(sessionActivity(state, deleting.id)))

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    const refresh = () => {
      clearTimeout(timer)
      const time = Date.now()
      setNow(time)
      const midnight = new Date(time).setHours(24, 0, 0, 0)
      timer = setTimeout(refresh, midnight - time)
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        refresh()
      }
    }
    refresh()
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('focus', refresh)
    return () => {
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('focus', refresh)
    }
  }, [])

  return (
    <div className={clsx(styles.sider, mobile && styles.mobile)}>
      <div className={styles.top}>
        <div className={styles.appName}>{t('appName')}</div>
        <IconButton
          size="m"
          icon={<IconPanelLeftOutline16 />}
          tooltip={t('collapseSiderbarButton')}
          tooltipPlacement="bottom"
          onClick={() => (mobile ? closeMobileSider() : setSiderCollapsed(true))}
        />
      </div>
      <button
        type="button"
        className={styles.newChat}
        title={activeBusy ? t('sessionParallelHint') : undefined}
        onClick={() => {
          setQuery('')
          newChat()
          closeMobileSider()
        }}
      >
        <span className={styles.newChatIcon}>
          <NewChatIcon />
        </span>
        {t(activeBusy ? 'sessionParallel' : 'newChat')}
      </button>
      <div className={styles.search}>
        <IconSearchOutline16 />
        <input ref={searchRef} type="text" role="searchbox" aria-label={t('sessionSearch')}
          placeholder={t('sessionSearch')} value={query} autoComplete="off" spellCheck={false}
          aria-keyshortcuts="Control+k Meta+k" onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) {
              return
            }
            if (event.key === 'Escape') {
              setQuery('')
            } else if (event.key === 'Enter' && query.trim() && filtered.length) {
              event.preventDefault()
              select(filtered[0].id)
            }
          }}
        />
        {query ? (
          <IconButton icon={<IconCloseOutline16 />} aria-label={t('sessionClearSearch')} onClick={() => {
            setQuery('')
            searchRef.current?.focus()
          }} />
        ) : !mobile && <kbd>Ctrl K</kbd>}
      </div>
      <div className={styles.listWrap}>
        <div className={styles.list}>
          {query.trim() && !filtered.length && <div role="status" className={styles.noMatches}>{t('sessionNoMatches')}</div>}
          {groups.map((group) => (
            <div key={group.key} className={styles.section}>
              <div className={styles.sectionHeader}>{group.label}</div>
              {group.sessions.map((session) => (
                <SessionItem
                  key={session.id}
                  session={session}
                  active={session.id === activeId}
                  showWorkspace={showWorkspace}
                  onSelect={() => select(session.id)}
                  onDelete={() => setDeleting(session)}
                />
              ))}
            </div>
          ))}
        </div>
      </div>
      <div className={styles.bottom}>
        <button type="button" className={styles.settings} onClick={() => openSettings('general')}>
          <span className={styles.settingsIcon}>
            <IconSettingsOutline16 />
          </span>
          <span className={styles.settingsLabel}>{t('settings')}</span>
        </button>
      </div>
      {deleting ? (
        <Modal
          title={t('deleteSessionModalContentTitle')}
          mainClassName={styles.deleteDescription}
          onClose={() => {
            if (!deletePending) {
              setDeleting(null)
            }
          }}
          footer={
            <>
              <Button
                variant="outlined"
                autoFocus
                disabled={deletePending}
                onClick={() => setDeleting(null)}
              >
                {t('cancel')}
              </Button>
              <Button
                variant="danger"
                disabled={deletePending || deleteBusy}
                onClick={async () => {
                  setDeletePending(true)
                  try {
                    if (await removeSession(deleting.id)) {
                      setDeleting(null)
                    } else {
                      showToast({ key: 'sessionDeleteFailed', type: 'error' })
                    }
                  } finally {
                    setDeletePending(false)
                  }
                }}
              >
                {t('delete')}
              </Button>
            </>
          }
        >
          {deleteBusy ? t('sessionBusyDelete') : t('deleteSessionDescription', { title: deleting.title || t('untitledChat') })}
        </Modal>
      ) : null}
    </div>
  )
}

/** 移动端抽屉：浮在页面上方，点空白区域关闭。 */
export const MobileSider = ({ searchRef }: { searchRef: RefObject<HTMLInputElement> }) => {
  const open = useMobileSider((state) => state.open)
  if (!open) {
    return null
  }
  return (
    <>
      <div className={styles.drawerMask} onClick={closeMobileSider} />
      <div className={styles.drawer}>
        <Sider mobile searchRef={searchRef} />
      </div>
    </>
  )
}

import clsx from 'clsx'
import { memo, useState } from 'react'
import { useTranslate } from '../../i18n/index.js'
import { IconEditOutline16, IconEllipsisOutline16, IconTrashOutline16 } from '../base/icons.js'
import { renameSession, sessionActivity, useChatStore } from '../../services/chat/store.js'
import { useDrafts } from '../../services/chat/drafts.js'
import { workspaceName } from '../../services/chat/sessionGroups.js'
import type { ChatSummary } from '../../services/api/mycoder.js'
import { IconButton } from '../base/IconButton.js'
import { Menu } from '../base/Menu.js'
import { activityLabels, isBusyActivity } from './sessionActivity.js'
import styles from './SessionItem.module.css'
import sidebar from './Sider.module.css'

export const SessionItem = memo(function SessionItem({
  session,
  active,
  showWorkspace,
  onSelect,
  onDelete,
}: {
  session: ChatSummary
  active: boolean
  showWorkspace: boolean
  onSelect: () => void
  onDelete: () => void
}) {
  const t = useTranslate()
  const [editing, setEditing] = useState(false)
  const activity = useChatStore((state) => sessionActivity(state, session.id))
  const busy = isBusyActivity(activity)
  const hasDraft = useDrafts((state) => !active && !!state.drafts.get(session.id)?.text.trim())
  const displayTitle = session.title || t('untitledChat')
  const detail = [
    showWorkspace && workspaceName(session.workspace),
    !session.title && session.id,
  ].filter(Boolean).join(' · ')

  if (editing) {
    const finish = (title: string) => {
      setEditing(false)
      if (title.trim() && title.trim() !== displayTitle) {
        renameSession(session.id, title.trim())
      }
    }
    return (
      <input
        className={styles.renameInput}
        defaultValue={displayTitle}
        autoFocus
        onFocus={(event) => event.target.select()}
        onBlur={(event) => finish(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            finish(event.currentTarget.value)
          } else if (event.key === 'Escape') {
            setEditing(false)
          }
        }}
      />
    )
  }

  return (
    <div className={clsx(styles.item, active && styles.active, detail && styles.withDetail)}>
      <button
        type="button"
        className={styles.select}
        aria-current={active || undefined}
        title={displayTitle + '\n' + session.workspace}
        onClick={onSelect}
        onDoubleClick={() => setEditing(true)}
      >
        <span className={styles.labels}>
          <span className={styles.title}>
            {hasDraft && <span className={styles.draft}>{t('sessionDraft')} · </span>}
            {session.workspaceOk === false ? t('workspaceLost') + ' · ' : ''}{displayTitle}
          </span>
          {detail && <span className={styles.detail}>{detail}</span>}
        </span>
        {activity && (
          <span className={styles.activity} role="status">
            <span className={sidebar.activityDot} data-activity={activity} aria-hidden />
            {t(activityLabels[activity])}
          </span>
        )}
      </button>
      <div className={styles.action}>
        <Menu
          options={[
            {
              key: 'rename',
              label: t('sessionItemMenuRenameOption'),
              icon: <IconEditOutline16 />,
              onSelect: () => setEditing(true),
            },
            {
              key: 'delete',
              label: t('delete'),
              icon: <IconTrashOutline16 />,
              danger: true,
              onSelect: onDelete,
            },
          ].filter((option) => !busy || option.key !== 'delete')}
        >
          {({ toggle }) => (
            <IconButton icon={<IconEllipsisOutline16 />} aria-label={t('more')} onClick={toggle} />
          )}
        </Menu>
      </div>
    </div>
  )
})

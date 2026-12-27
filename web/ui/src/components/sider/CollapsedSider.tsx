import { IconMenuOutline20, IconPanelLeftOutline16, NewChatIcon } from '../base/icons.js'
import { useTranslate } from '../../i18n/index.js'
import { setSiderCollapsed } from '../../services/settings.js'
import { backgroundActivity, newChat, useChatStore } from '../../services/chat/store.js'
import { IconButton } from '../base/IconButton.js'
import { activityLabels } from './sessionActivity.js'
import { openMobileSider } from './mobileSiderState.js'
import styles from './Sider.module.css'

/** 边栏不可见时保留最高优先级的状态，避免换到别的对话后错过审批。 */
export const OpenSiderButton = ({ mobile = false }: { mobile?: boolean }) => {
  const t = useTranslate()
  const activity = useChatStore(backgroundActivity)
  const label = activity
    ? t('expandSiderbarButton') + ' · ' + t('sessionBackground', { status: t(activityLabels[activity]) })
    : t('expandSiderbarButton')
  return (
    <IconButton
      size={mobile ? 'xl' : 'm'}
      tone="primary"
      icon={
        <span className={styles.menuIcon}>
          {mobile ? <IconMenuOutline20 /> : <IconPanelLeftOutline16 />}
          {activity && <span className={styles.activityDot} data-activity={activity} aria-hidden />}
        </span>
      }
      aria-label={label}
      tooltip={mobile ? undefined : label}
      tooltipPlacement="bottom"
      onClick={mobile ? openMobileSider : () => setSiderCollapsed(false)}
    />
  )
}

/** 收起后左上角的按钮组 */
export const CollapsedSider = () => {
  const t = useTranslate()
  return (
    <div className={styles.collapsed}>
      <div className={styles.collapsedGroup}>
        <OpenSiderButton />
        <IconButton
          size="m"
          tone="primary"
          icon={<NewChatIcon />}
          tooltip={t('newChat')}
          tooltipPlacement="bottom"
          onClick={newChat}
        />
      </div>
    </div>
  )
}

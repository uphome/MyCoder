import clsx from 'clsx'
import { useState, type KeyboardEvent, type ReactNode } from 'react'
import {
  IconDarkOutline16,
  IconDataOutline16,
  IconDownloadOutline16,
  IconFollowsystemOutline16,
  IconLightOutline16,
  IconSettingsOutline16,
} from '../base/icons.js'
import { useChatStore } from '../../services/chat/store.js'
import {
  setLocale,
  setThemePreference,
  useSettings,
  type ThemePreference,
} from '../../services/settings.js'
import { useTranslate, type TranslationKey } from '../../i18n/index.js'
import { Button } from '../base/Button.js'
import { Modal } from '../base/Modal.js'
import { Select } from '../base/Select.js'
import { showToast } from '../base/toastState.js'
import { closeSettings, useSettingsDialog, type SettingsSection } from './settingsDialogState.js'
import styles from './Settings.module.css'

/** 外观和语言偏好保存在浏览器，模型配置与新对话记录由 MyCoder 服务管理。 */
export const SettingsDialog = () => {
  const open = useSettingsDialog((state) => state.open)
  return open ? <SettingsContent /> : null
}

const sections: { value: SettingsSection; label: TranslationKey; icon: ReactNode }[] = [
  {
    value: 'general',
    label: 'settingDialogAsideGeneralOptionLabel',
    icon: <IconSettingsOutline16 />,
  },
  { value: 'data', label: 'settingDialogAsideDataOptionLabel', icon: <IconDataOutline16 /> },
]

/** 设置分组在手机上横排、桌面上竖排，两组方向键都能依次选择。 */
const navigateOptions = (event: KeyboardEvent<HTMLButtonElement>) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
    return
  }
  const buttons = event.currentTarget.parentElement?.querySelectorAll('button')
  if (!buttons?.length) {
    return
  }
  const current = Array.from(buttons).indexOf(event.currentTarget)
  const next = {
    ArrowRight: (current + 1) % buttons.length,
    ArrowDown: (current + 1) % buttons.length,
    ArrowLeft: (current + buttons.length - 1) % buttons.length,
    ArrowUp: (current + buttons.length - 1) % buttons.length,
    Home: 0,
    End: buttons.length - 1,
  }
  if (!Object.hasOwn(next, event.key)) {
    return
  }
  event.preventDefault()
  const target = buttons[next[event.key as keyof typeof next]]
  target.focus()
  target.click()
}

const SettingsContent = () => {
  const t = useTranslate()
  const [section, setSection] = useState(() => useSettingsDialog.getState().section)
  return (
    <Modal
      title={t('settings')}
      closable
      className={styles.dialog}
      mainClassName={styles.dialogMain}
      onClose={closeSettings}
    >
      <div role="tablist" aria-label={t('settings')} className={styles.navigation}>
        {sections.map((item) => (
          <button
            key={item.value}
            id={`settings-tab-${item.value}`}
            type="button"
            role="tab"
            aria-controls="settings-panel"
            aria-selected={section === item.value}
            tabIndex={section === item.value ? 0 : -1}
            onKeyDown={navigateOptions}
            className={clsx(styles.navItem, section === item.value && styles.navItemActive)}
            onClick={() => setSection(item.value)}
          >
            {item.icon}
            {t(item.label)}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id="settings-panel"
        aria-labelledby={`settings-tab-${section}`}
        className={styles.content}
      >
        {section === 'general' ? (
          <>
            <ThemeSetting />
            <LocaleSetting />
          </>
        ) : (
          <ServerInfo />
        )}
      </div>
    </Modal>
  )
}

/** /meta 描述宿主默认值，每个对话可以有自己的工作区。 */
const ServerInfo = () => {
  const t = useTranslate()
  const meta = useChatStore((state) => state.meta)
  return (
    <>
      {meta ? (
        <dl className={styles.serverInfo}>
          <div className={styles.cell}>
            <dt>{t('serverMode')}</dt>
            <dd>{t(meta.fake ? 'serverFakeMode' : 'serverLiveMode')}</dd>
          </div>
          <div className={styles.cell}>
            <dt>{t('serverConfiguredModel')}</dt>
            <dd>{meta.model}</dd>
          </div>
          <div className={styles.cell}>
            <dt>{t('serverDefaultWorkspace')}</dt>
            <dd dir="auto">{meta.workspace}</dd>
          </div>
        </dl>
      ) : (
        <div className={styles.cell} role="status">
          {t('serverInfoUnavailable')}
        </div>
      )}
      <LegacyExport />
      <div className={styles.cell}>
        <a className={styles.legacyLink} href="/legacy" target="_blank" rel="noreferrer">
          {t('openLegacyUi')}
        </a>
      </div>
    </>
  )
}

/** 仅在用户请求导出时读取旧版浏览器数据库，不把它并入服务端会话目录。 */
const LegacyExport = () => {
  const t = useTranslate()
  const [busy, setBusy] = useState(false)
  const download = async () => {
    setBusy(true)
    try {
      const { exportHistory } = await import('../../services/chat/backup.js')
      const archive = await exportHistory()
      if (!archive) {
        showToast({ key: 'legacyExportEmpty' })
        return
      }
      const url = URL.createObjectURL(archive.blob)
      try {
        const link = document.createElement('a')
        link.href = url
        link.download = archive.name
        link.click()
      } finally {
        setTimeout(() => URL.revokeObjectURL(url), 10_000)
      }
    } catch {
      showToast({ key: 'legacyExportFailed', type: 'error' })
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={clsx(styles.cell, styles.row)}>
      <div>
        <div>{t('legacyExportTitle')}</div>
        <div className={styles.description}>{t('legacyExportDescription')}</div>
      </div>
      <Button variant="outlined" size="m" disabled={busy} onClick={() => void download()}>
        <IconDownloadOutline16 />
        {t(busy ? 'legacyExportBusy' : 'exportAllDownload')}
      </Button>
    </div>
  )
}

const LocaleSetting = () => {
  const t = useTranslate()
  const locale = useSettings((state) => state.locale)
  return (
    <div className={clsx(styles.cell, styles.row)}>
      <span className={styles.label}>{t('settingsLocalePreference')}</span>
      <Select
        ariaLabel={t('settingsLocalePreference')}
        value={locale}
        options={[
          { value: 'zh-CN', label: t('settingsLocaleZhCN'), lang: 'zh-CN' },
          { value: 'en-US', label: t('settingsLocaleEnUS'), lang: 'en' },
        ]}
        onChange={setLocale}
      />
    </div>
  )
}

const themeOptions: { value: ThemePreference; label: TranslationKey; icon: ReactNode }[] = [
  {
    value: 'light',
    label: 'avatarMenuSettingsDialogThemeSelectLightOption',
    icon: <IconLightOutline16 />,
  },
  {
    value: 'dark',
    label: 'avatarMenuSettingsDialogThemeSelectDarkOption',
    icon: <IconDarkOutline16 />,
  },
  {
    value: 'system',
    label: 'avatarMenuSettingsDialogThemeSelectSystemOption',
    icon: <IconFollowsystemOutline16 />,
  },
]

/**
 * 主题项：标题下方浅色 / 深色 / 跟随系统三个选块。
 * 与下方语言选项连续排列。
 */
const ThemeSetting = () => {
  const t = useTranslate()
  const themePreference = useSettings((state) => state.themePreference)
  const label = t('avatarMenuSettingsDialogThemeItemLabel')
  return (
    <div className={styles.theme}>
      {label}
      <div role="radiogroup" aria-label={label} className={styles.themeOptions}>
        {themeOptions.map((option) => (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={themePreference === option.value}
            tabIndex={themePreference === option.value ? 0 : -1}
            onKeyDown={navigateOptions}
            className={clsx(
              styles.themeOption,
              themePreference === option.value && styles.themeOptionSelected
            )}
            onClick={() => setThemePreference(option.value)}
          >
            {option.icon}
            {t(option.label)}
          </button>
        ))}
      </div>
    </div>
  )
}

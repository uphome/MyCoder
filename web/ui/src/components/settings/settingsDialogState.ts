import { create } from 'zustand'

/** 分开显示浏览器偏好与只读的服务信息。 */
export type SettingsSection = 'general' | 'data'

/** 打开时允许直接定位到指定分组。 */
export const useSettingsDialog = create(() => ({
  open: false,
  section: 'general' as SettingsSection,
}))

export const openSettings = (section: SettingsSection) =>
  useSettingsDialog.setState({ open: true, section })

export const closeSettings = () => useSettingsDialog.setState({ open: false })

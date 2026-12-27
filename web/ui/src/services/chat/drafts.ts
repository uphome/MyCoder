import { create } from 'zustand'

// 上游的附件预览组件仍使用这个类型。MyCoder 的提交协议只接收文本，不启动上传任务。
export type DraftAttachment = {
  id: string
  file: File
  isImage: boolean
  previewUrl: string | null
}

type Draft = { text: string }
const EMPTY_DRAFT: Draft = { text: '' }

/** 草稿按会话隔离，切走后仍留在当前标签页内存里。null 对应尚未创建的新对话。 */
export const useDrafts = create<{ drafts: Map<string | null, Draft> }>(() => ({
  drafts: new Map(),
}))

export const getDraft = (sessionId: string | null): Draft =>
  useDrafts.getState().drafts.get(sessionId) ?? EMPTY_DRAFT

export const setDraftText = (sessionId: string | null, text: string) =>
  useDrafts.setState((state) => {
    const drafts = new Map(state.drafts)
    if (text) {
      drafts.set(sessionId, { text })
    } else {
      drafts.delete(sessionId)
    }
    return { drafts }
  })

export const clearDraft = (sessionId: string | null) => setDraftText(sessionId, '')

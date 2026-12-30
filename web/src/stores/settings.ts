import { defineStore } from 'pinia'
import type { Language } from '../i18n'

export type Theme = 'system' | 'light' | 'dark'

export const useSettingsStore = defineStore('settings', {
  state: () => ({
    theme: 'system' as Theme,
    language: 'system' as Language,
    markdown: true,
    vimMode: false,
    sessionsOpen: true,
    filesOpen: true,
    sessionsWidth: 216,
    filesWidth: 310,
    previewHeight: 260,
    previewFullscreen: false,
    lastSessions: {} as Record<string, string>,
  }),
  persist: true,
})

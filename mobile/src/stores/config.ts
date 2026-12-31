import { defineStore } from 'pinia'
import { getConfig } from '@/api/auth'
import type { AppConfig } from '@/api/types'

export const useConfigStore = defineStore('config', {
  state: () => ({ config: null as AppConfig | null, loaded: false }),
  getters: {
    hasLlm: (s) => !!s.config?.has_llm,
  },
  actions: {
    async load() {
      try {
        this.config = await getConfig()
      } catch {
        this.config = null
      }
      this.loaded = true
    },
  },
})
import { defineStore } from 'pinia'
import { listStrategies, deleteStrategy, pinStrategy } from '@/api/strategy'
import type { Strategy } from '@/api/types'

export const useStrategiesStore = defineStore('strategies', {
  state: () => ({ list: [] as Strategy[], loading: false }),
  actions: {
    async load() {
      this.loading = true
      try {
        this.list = await listStrategies()
      } finally {
        this.loading = false
      }
    },
    async remove(sid: string) {
      await deleteStrategy(sid)
      this.list = this.list.filter((s) => s.id !== sid)
    },
    async pin(sid: string, pinned: boolean) {
      await pinStrategy(sid, pinned)
      const s = this.list.find((x) => x.id === sid)
      if (s) s.pinned = pinned ? 1 : 0
    },
  },
})
import { defineStore } from 'pinia'
import { listShadow, shadowRealtime } from '@/api/shadow'
import type { ShadowAccount } from '@/api/types'

export const useShadowStore = defineStore('shadow', {
  state: () => ({
    accounts: [] as any[],
    time: '' as string,
    session: '' as string,
    bench: null as any,
    loading: false,
    realtime: false,
  }),
  actions: {
    async loadList() {
      this.loading = true
      try {
        this.accounts = await listShadow()
        this.realtime = false
      } finally {
        this.loading = false
      }
    },
    async loadRealtime() {
      this.loading = true
      try {
        const r = await shadowRealtime()
        this.accounts = r.accounts || []
        this.time = r.time || ''
        this.session = r.session || ''
        this.bench = r.bench
        this.realtime = true
      } catch {
        // 实时接口失败（非盘中/出网异常）退回普通列表
        await this.loadList()
      } finally {
        this.loading = false
      }
    },
  },
})
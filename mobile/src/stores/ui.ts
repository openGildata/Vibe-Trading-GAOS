import { defineStore } from 'pinia'

export interface Toast {
  id: number
  msg: string
  type: 'info' | 'err'
}

let seq = 0

export const useUiStore = defineStore('ui', {
  state: () => ({
    toasts: [] as Toast[],
  }),
  actions: {
    toast(msg: string, type: 'info' | 'err' = 'info', ttl = 2800) {
      const id = ++seq
      this.toasts.push({ id, msg, type })
      setTimeout(() => {
        this.toasts = this.toasts.filter((t) => t.id !== id)
      }, ttl)
    },
  },
})
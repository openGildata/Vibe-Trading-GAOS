import { defineStore } from 'pinia'
import * as authApi from '@/api/auth'
import { getToken, setToken, clearToken } from '@/api/session'
import type { User } from '@/api/types'

export const useAuthStore = defineStore('auth', {
  state: () => ({ token: getToken(), user: null as User | null }),
  getters: {
    isLoggedIn: (s) => !!s.token,
    isAdmin: (s) => !!s.user?.is_admin,
  },
  actions: {
    async login(p: authApi.LoginPayload) {
      const out = await authApi.login(p)
      setToken(out.token)
      this.token = out.token
      this.user = out.user
      return out
    },
    async register(p: authApi.RegisterPayload) {
      const out = await authApi.register(p)
      setToken(out.token)
      this.token = out.token
      this.user = out.user
      return out
    },
    async fetchMe() {
      if (!this.token) return null
      try {
        this.user = await authApi.me()
      } catch {
        this.logoutLocal()
      }
      return this.user
    },
    async logout() {
      try {
        await authApi.logout()
      } catch {
        /* 登出接口失败也清本地 */
      }
      this.logoutLocal()
    },
    /** 保存/清除自备聚源问数密钥；同步 user.has_mcp_token，返回掩码状态 */
    async setMcpToken(token: string) {
      const st = await authApi.setMcpToken(token)
      if (this.user) this.user = { ...this.user, has_mcp_token: st.has_mcp_token }
      return st
    },
    logoutLocal() {
      clearToken()
      this.token = ''
      this.user = null
    },
  },
})
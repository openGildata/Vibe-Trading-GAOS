import { describe, it, expect, beforeEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from './auth'
import { getToken } from '@/api/session'

vi.mock('@/api/auth', () => ({
  login: vi.fn(async () => ({ user: { id: 'u1', phone: '13800000000', person_name: '孙力源', org_name: '聚源' }, token: 't1' })),
  register: vi.fn(async () => ({ user: { id: 'u2', phone: '13900000000', person_name: '测试', org_name: '机构' }, token: 't2' })),
  logout: vi.fn(async () => ({ ok: true })),
  me: vi.fn(async () => ({ id: 'u1', phone: '13800000000', person_name: '孙力源', org_name: '聚源' })),
  getConfig: vi.fn(),
}))

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

describe('auth store', () => {
  it('登录写入 token 与用户', async () => {
    const auth = useAuthStore()
    expect(auth.isLoggedIn).toBe(false)
    await auth.login({ phone: '13800000000', password: 'x' })
    expect(auth.isLoggedIn).toBe(true)
    expect(getToken()).toBe('t1')
    expect(auth.user?.person_name).toBe('孙力源')
  })

  it('登出清空本地会话', async () => {
    const auth = useAuthStore()
    await auth.login({ phone: '13800000000', password: 'x' })
    await auth.logout()
    expect(auth.isLoggedIn).toBe(false)
    expect(getToken()).toBe('')
    expect(auth.user).toBeNull()
  })
})
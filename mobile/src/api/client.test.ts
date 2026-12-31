import { describe, it, expect, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { api, get } from './client'
import { setToken, getToken, clearToken } from './session'

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

describe('client 拦截器', () => {
  it('注入 X-Auth-Token 会话头', async () => {
    setToken('abc123')
    let captured: any
    api.defaults.adapter = async (config: any) => {
      captured = config
      return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config }
    }
    await get('/api/strategies')
    const h = captured.headers
    const val = typeof h.get === 'function' ? h.get('X-Auth-Token') : h['X-Auth-Token']
    expect(val).toBe('abc123')
  })

  it('401 清空会话 token', async () => {
    setToken('abc123')
    api.defaults.adapter = async () => {
      const e: any = new Error('请先登录')
      e.response = { status: 401, data: { detail: '请先登录' } }
      throw e
    }
    await expect(get('/api/strategies')).rejects.toThrow('请先登录')
    expect(getToken()).toBe('')
  })

  it('错误信息取后端 detail', async () => {
    clearToken()
    api.defaults.adapter = async () => {
      const e: any = new Error('Request failed')
      e.response = { status: 429, data: { detail: '并发已满，请稍候再试' } }
      throw e
    }
    await expect(get('/api/backtests')).rejects.toThrow('并发已满')
  })
})
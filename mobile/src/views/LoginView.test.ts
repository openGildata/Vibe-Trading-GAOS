import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import LoginView from './LoginView.vue'
import { useConversationStore } from '@/stores/conversation'
import { login } from '@/api/auth'

const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/api/auth', () => ({ login: vi.fn(), register: vi.fn() }))

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  vi.clearAllMocks()
})

const fillAndSubmit = async (w: ReturnType<typeof mount>) => {
  const inputs = w.findAll('input')
  await inputs[0].setValue('13800000000')
  await inputs[1].setValue('password1')
  const btn = w.findAll('button').find((b) => b.text() === '登 录')!
  await btn.trigger('click')
  await new Promise((r) => setTimeout(r, 0))
}

describe('LoginView 换账号登录', () => {
  it('登录成功必须清空上一账号的会话缓存（旧 sid 链接会报策略不存在）', async () => {
    vi.mocked(login).mockResolvedValue({ user: { id: 'u2' }, token: 't2' } as any)
    const conv = useConversationStore()
    conv.sid = 'old-sid'
    conv.strategy = { id: 'old-sid', name: '上一账号的策略' }
    conv.messages = [{ id: 1, role: 'ai', kind: 'text', text: '旧会话' }]
    const w = mount(LoginView)
    await fillAndSubmit(w)
    expect(conv.sid).toBe('')
    expect(conv.strategy).toBeNull()
    expect(conv.messages).toEqual([])
    expect(push).toHaveBeenCalledWith('/')
  })

  it('登录失败不得清空当前会话', async () => {
    vi.mocked(login).mockRejectedValue(new Error('密码错误'))
    const conv = useConversationStore()
    conv.sid = 'old-sid'
    const w = mount(LoginView)
    await fillAndSubmit(w)
    expect(conv.sid).toBe('old-sid')
    expect(push).not.toHaveBeenCalled()
  })
})
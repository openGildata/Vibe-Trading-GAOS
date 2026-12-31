import { describe, it, expect, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import App from './App.vue'
import { useAuthStore } from '@/stores/auth'

const routes = [
  { path: '/', component: { template: '<div>chat</div>' }, meta: { tab: 'chat' } },
  { path: '/login', component: { template: '<div>login</div>' }, meta: { public: true } },
  { path: '/strategy/:sid', component: { template: '<div>strategy</div>' } },
  { path: '/shadow/:aid', component: { template: '<div>shadow</div>' } },
]

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

async function mountAt(path: string) {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  await router.isReady()
  const w = mount(App, { global: { plugins: [router] } })
  await flushPromises()
  return w
}

describe('App 主导航常驻', () => {
  it('详情页（无 meta.tab）也显示主导航，可随时切换', async () => {
    localStorage.setItem('vq_auth_token', 't')
    const w = await mountAt('/strategy/s1')
    expect(w.find('.tabbar').exists()).toBe(true)
    expect(w.findAll('.tabbar button')).toHaveLength(4)
  })

  it('登录页不显示主导航', async () => {
    const w = await mountAt('/login')
    expect(w.find('.tabbar').exists()).toBe(false)
  })
})
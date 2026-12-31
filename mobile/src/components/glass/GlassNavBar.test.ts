import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import GlassNavBar from './GlassNavBar.vue'

const h = vi.hoisted(() => ({ push: vi.fn(), back: vi.fn() }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: h.push, back: h.back }) }))

beforeEach(() => {
  vi.clearAllMocks()
  window.history.replaceState(null, '')
})

describe('GlassNavBar 返回键', () => {
  it('详情页缺省显示返回键（boolean prop 缺省不得 cast 成 false）', () => {
    const w = mount(GlassNavBar, { props: { title: 'x' } })
    expect(w.find('button[aria-label="返回"]').exists()).toBe(true)
  })

  it('有前页时走 history.back', async () => {
    window.history.replaceState({ back: '/library' }, '')
    const w = mount(GlassNavBar, { props: { title: 'x' } })
    await w.find('button[aria-label="返回"]').trigger('click')
    expect(h.back).toHaveBeenCalled()
    expect(h.push).not.toHaveBeenCalled()
  })

  it('深链无前页时回退父级路由而不是无反应', async () => {
    const w = mount(GlassNavBar, { props: { title: 'x', fallback: '/library' } })
    await w.find('button[aria-label="返回"]').trigger('click')
    expect(h.push).toHaveBeenCalledWith('/library')
    expect(h.back).not.toHaveBeenCalled()
  })

  it('显式 back=false 的 tab 页不显示返回键', () => {
    const w = mount(GlassNavBar, { props: { title: 'x', back: false } })
    expect(w.find('button[aria-label="返回"]').exists()).toBe(false)
  })
})
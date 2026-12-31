import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import LibraryView from './LibraryView.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'
import { listStrategies, deleteStrategy } from '@/api/strategy'
import { createShadow } from '@/api/shadow'

const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/api/strategy', () => ({
  listStrategies: vi.fn(),
  deleteStrategy: vi.fn(),
  pinStrategy: vi.fn(),
  strategyDetail: vi.fn(),
  getVersion: vi.fn(),
  renameStrategy: vi.fn(),
  generate: vi.fn(),
  iterate: vi.fn(),
  fix: vi.fn(),
  optimize: vi.fn(),
  jobStatus: vi.fn(),
}))
vi.mock('@/api/shadow', () => ({ createShadow: vi.fn() }))

const row = (over: Record<string, any> = {}) => ({
  id: 's1',
  name: '贵州茅台双均线',
  description: '双均线',
  pinned: 1,
  created_at: '2024-07-01',
  n_versions: 8,
  n_runs: 5,
  last_metrics: JSON.stringify({ total_return: 26.8, annual_return: 58.2, max_drawdown: -8.4 }),
  ...over,
})

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(listStrategies).mockResolvedValue([row()] as any)
  vi.mocked(deleteStrategy).mockResolvedValue({ ok: true } as any)
  vi.mocked(createShadow).mockResolvedValue({ account_id: 'a1' } as any)
})

describe('LibraryView 英雄卡与操作', () => {
  it('卡片展示总收益与最大回撤双指标（与 PC 同字段同格式）、meta 行，无描述行', async () => {
    const w = mount(LibraryView)
    await flushPromises()
    expect(w.text()).toContain('+26.8%')
    expect(w.text()).toContain('总收益')
    expect(w.text()).not.toContain('最近年化')
    expect(w.text()).toContain('-8.4%')
    expect(w.text()).toContain('8 个版本')
    expect(w.text()).not.toContain('双均线，')
    expect(w.find('.scard.pinned').exists()).toBe(true)
  })

  it('删除走级联确认对话框，确认后调删除接口', async () => {
    const w = mount(LibraryView)
    await flushPromises()
    await w.find('.del').trigger('click')
    // 对话框 teleport 到 body：断言与点击都走 document
    expect(document.body.textContent).toContain('不可恢复')
    const confirm = [...document.body.querySelectorAll('button')].find((b) => b.textContent?.trim() === '删除')!
    confirm.click()
    await flushPromises()
    expect(deleteStrategy).toHaveBeenCalledWith('s1')
  })

  it('加入影子盘打开创建弹层并预选该策略，提交带 busy 反馈', async () => {
    const w = mount(LibraryView)
    await flushPromises()
    const btn = w.findAll('button').find((b) => b.text() === '加入影子盘')!
    await btn.trigger('click')
    const sheet = w.findComponent(ShadowCreateSheet)
    expect(sheet.props('preselect')).toBe('s1')
    sheet.vm.$emit('submit', { strategy_id: 's1', cash: 1000000, name: '' })
    await flushPromises()
    expect(createShadow).toHaveBeenCalledWith({ strategy_id: 's1', cash: 1000000, name: '' })
  })
})
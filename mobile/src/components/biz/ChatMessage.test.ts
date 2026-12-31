import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import ChatMessage from './ChatMessage.vue'
import type { ChatMsg } from '@/stores/conversation'

const push = vi.fn()
const h = vi.hoisted(() => ({ cfg: { shannon_available: false } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/stores/conversation', () => ({ useConversationStore: () => ({ sid: 's1' }) }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => ({ config: h.cfg }) }))

beforeEach(() => {
  push.mockClear()
  h.cfg.shannon_available = false
})

const stepsMsg = (busy: boolean): ChatMsg => ({
  id: 1,
  role: 'ai',
  kind: 'steps',
  busy,
  steps: [
    { kind: 'gen', text: '第 1 轮生成代码' },
    { kind: 'done', text: '沙箱校验通过' },
  ],
})

// jsdom 的 getComputedStyle 有缓存，v-show 切换后 isVisible() 不可靠：直接断言 aria-expanded 与内联 display
const collapsed = (w: ReturnType<typeof mount>) => {
  const head = w.find('.trace-head')
  const body = w.find('.trace-body')
  expect(head.attributes('aria-expanded')).toBe('false')
  expect(body.attributes('style') || '').toContain('display: none')
}
const expanded = (w: ReturnType<typeof mount>) => {
  const head = w.find('.trace-head')
  const body = w.find('.trace-body')
  expect(head.attributes('aria-expanded')).toBe('true')
  expect(body.attributes('style') || '').not.toContain('display: none')
}

describe('ChatMessage 执行轨迹折叠', () => {
  it('已完成轨迹第一层默认展开，单步仍折叠，整层可收起/展开', async () => {
    const w = mount(ChatMessage, { props: { msg: stepsMsg(false) } })
    expanded(w)
    expect(w.find('.proc-text').text()).toContain('生成完成 · 1 轮推理')
    expect(w.find('.trace-head .cnt').text()).toBe('2 步')
    expect(w.findAll('.step')).toHaveLength(2)
    const step = w.findAll('.step')[0]
    expect(step.attributes('aria-expanded')).toBe('false')
    expect(step.classes()).not.toContain('open')
    await step.trigger('click')
    expect(w.findAll('.step')[0].attributes('aria-expanded')).toBe('true')
    expect(w.findAll('.step')[0].classes()).toContain('open')
    await w.findAll('.step')[0].trigger('click')
    expect(w.findAll('.step')[0].attributes('aria-expanded')).toBe('false')
    await w.find('.trace-head').trigger('click')
    collapsed(w)
    await w.find('.trace-head').trigger('click')
    expanded(w)
  })

  it('进行中第一层展开，完成后保持展开不自动收起', async () => {
    const w = mount(ChatMessage, { props: { msg: stepsMsg(true) } })
    expanded(w)
    await w.setProps({ msg: stepsMsg(false) })
    expanded(w)
  })

  it('寻优明细默认收起，展开后有指标对比与候选排行', async () => {
    const msg: ChatMsg = {
      id: 2,
      role: 'ai',
      kind: 'optimize',
      optimize: {
        improved: true,
        base_ver: 1,
        ver: 2,
        run_id: 'r2',
        base: { score: 1.2, metrics: { annual_return: 10, total_return: 20, max_drawdown: -8, sharpe: 0.9 } },
        best: { score: 1.8, metrics: { annual_return: 15, total_return: 30, max_drawdown: -6, sharpe: 1.3 } },
        changes: { fast: [5, 10] },
        trials: [
          { label: 'fast=10', score: 1.8, ok: true, metrics: { annual_return: 15, max_drawdown: -6, sharpe: 1.3 } },
          { label: 'fast=8', score: 1.1, ok: false, error: '样本不足' },
        ],
        caveat: '样本内调参，注意过拟合',
      },
    }
    const w = mount(ChatMessage, { props: { msg } })
    expect(w.text()).toContain('fast 5 → 10')
    const heads = w.findAll('.trace-head')
    expect(heads).toHaveLength(1)
    collapsed(w)
    await heads[0].trigger('click')
    expanded(w)
    expect(w.text()).toContain('候选排行')
    expect(w.findAll('.cmp-row')).toHaveLength(4)
    expect(w.findAll('.cand')).toHaveLength(2)
    expect(w.text()).toContain('样本不足')
    expect(w.text()).toContain('样本内调参')
  })

  it('查看报告跳转策略详情的报告 tab（报告已并入策略页）', async () => {
    const msg: ChatMsg = {
      id: 3,
      role: 'ai',
      kind: 'run',
      run: { id: 'r1', strategy_id: 's1', version_ver: 3, start_dt: '20250101', end_dt: '20251231' } as any,
      metrics: { total_return: 26.8, n_trades: 12 },
    }
    const w = mount(ChatMessage, { props: { msg } })
    const btn = w.findAll('button').find((b) => b.text() === '查看报告')!
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/strategy/s1', query: { tab: 'report', run: 'r1' } })
  })

  it('寻优后的查看新报告同样跳策略页报告 tab', async () => {
    const msg: ChatMsg = {
      id: 4,
      role: 'ai',
      kind: 'optimize',
      optimize: { improved: true, base_ver: 1, ver: 2, run_id: 'r2', trials: [] },
    }
    const w = mount(ChatMessage, { props: { msg } })
    const btn = w.findAll('button').find((b) => b.text() === '查看新报告')!
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/strategy/s1', query: { tab: 'report', run: 'r2' } })
  })

  it('生成/迭代完成后的引导消息渲染立即回测按钮并抛出 backtest', async () => {
    const msg: ChatMsg = {
      id: 5,
      role: 'ai',
      kind: 'text',
      text: '策略代码已就绪，立即回测看看历史表现？',
      cta: 'backtest',
    }
    const w = mount(ChatMessage, { props: { msg } })
    const btn = w.findAll('button').find((b) => b.text() === '立即回测')!
    await btn.trigger('click')
    expect(w.emitted('backtest')).toHaveLength(1)
  })
})

describe('ChatMessage 风险诊断引导', () => {
  const runMsg: ChatMsg = {
    id: 6,
    role: 'ai',
    kind: 'run',
    run: { id: 'r1', strategy_id: 's1', version_ver: 3, start_dt: '20250101', end_dt: '20251231' } as any,
    metrics: { total_return: 26.8, n_trades: 12 },
  }

  it('服务开通时显示风险诊断按钮，点击跳策略详情诊断 tab', async () => {
    h.cfg.shannon_available = true
    const w = mount(ChatMessage, { props: { msg: runMsg } })
    const btn = w.findAll('button').find((b) => b.text() === '✦ 风险诊断')!
    expect(btn.exists()).toBe(true)
    expect(w.text()).toContain('风格画像 · 风险归因 · 压力测试')
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/strategy/s1', query: { tab: 'diag', run: 'r1' } })
  })

  it('服务未开通时不显示风险诊断按钮，仍保留查看报告/加入影子盘', async () => {
    const w = mount(ChatMessage, { props: { msg: runMsg } })
    expect(w.findAll('button').some((b) => b.text() === '✦ 风险诊断')).toBe(false)
    expect(w.findAll('button').some((b) => b.text() === '查看报告')).toBe(true)
    expect(w.findAll('button').some((b) => b.text() === '加入影子盘')).toBe(true)
  })

  it('开通态加入影子盘仍抛 add-shadow', async () => {
    h.cfg.shannon_available = true
    const w = mount(ChatMessage, { props: { msg: runMsg } })
    await w.findAll('button').find((b) => b.text() === '加入影子盘')!.trigger('click')
    expect(w.emitted('add-shadow')).toHaveLength(1)
  })
})

})
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import ChatView from './ChatView.vue'
import BacktestForm from '@/components/biz/BacktestForm.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'
import { useConversationStore } from '@/stores/conversation'
import { useStrategiesStore } from '@/stores/strategies'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/api/strategy', () => ({
  strategyDetail: vi.fn(),
  getVersion: vi.fn(),
  renameStrategy: vi.fn(),
  pinStrategy: vi.fn(),
  listStrategies: vi.fn(async () => []),
  deleteStrategy: vi.fn(),
  generate: vi.fn(),
  iterate: vi.fn(),
  fix: vi.fn(),
  optimize: vi.fn(),
  jobStatus: vi.fn(),
}))
vi.mock('@/api/shadow', () => ({ createShadow: vi.fn() }))

// jsdom 无布局：给 .chat-scroll 伪造 scrollHeight/clientHeight，并模拟浏览器对 scrollTop 的 clamp
const SH = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight')!
const CH = Object.getOwnPropertyDescriptor(Element.prototype, 'clientHeight')!
const ST = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')!
beforeEach(() => {
  setActivePinia(createPinia())
  Object.defineProperty(Element.prototype, 'scrollHeight', {
    configurable: true,
    get(this: Element) {
      if (!this.classList.contains('chat-scroll')) return 0
      return this.querySelector('.msg') ? 1000 : 400
    },
  })
  Object.defineProperty(Element.prototype, 'clientHeight', {
    configurable: true,
    get(this: Element) {
      return this.classList.contains('chat-scroll') ? 400 : 0
    },
  })
  Object.defineProperty(Element.prototype, 'scrollTop', {
    configurable: true,
    get(this: any) {
      return this.__st || 0
    },
    set(this: any, v: number) {
      this.__st = Math.max(0, Math.min(v, this.scrollHeight - this.clientHeight))
    },
  })
})
afterEach(() => {
  Object.defineProperty(Element.prototype, 'scrollHeight', SH)
  Object.defineProperty(Element.prototype, 'clientHeight', CH)
  Object.defineProperty(Element.prototype, 'scrollTop', ST)
})

describe('ChatView 进入时的滚动落点', () => {
  it('带历史消息进入（库页对话迭代/在对话中打开/Tab 返回）挂载即滚到底', async () => {
    const conv = useConversationStore()
    conv.messages = [
      { id: 1, role: 'user', kind: 'text', text: '双均线策略' },
      { id: 2, role: 'ai', kind: 'text', text: '已生成' },
      { id: 3, role: 'ai', kind: 'text', text: '回测完成' },
    ]
    const w = mount(ChatView)
    await flushPromises()
    await nextTick()
    const el = w.find('.chat-scroll').element
    expect(el.scrollTop).toBeGreaterThanOrEqual(600)
  })

  it('空会话进入停在顶部（欢迎页）', async () => {
    const w = mount(ChatView)
    await flushPromises()
    await nextTick()
    expect(w.find('.chat-scroll').element.scrollTop).toBe(0)
  })

  it('欢迎态聚源 MCP 墨金横幅在聊天输入框上方，无标语、推荐卡无水印', async () => {
    const w = mount(ChatView)
    await flushPromises()
    const input = w.find('.chat-input')
    const banner = input.find('.mcp-banner')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('聚源 MCP')
    expect(banner.text()).toContain('PRO DATA')
    expect(banner.text()).toContain('实时')
    const html = input.html()
    expect(html.indexOf('mcp-banner')).toBeLessThan(html.indexOf('input-row'))
    expect(w.find('.welcome').html()).not.toContain('mcp-banner')
    expect(w.text()).not.toContain('回测与影子盘同一数据源')
    expect(w.find('.ex-wm').exists()).toBe(false)
  })

  it('发送问题后（消息入列）MCP 横幅隐藏，新对话重置后恢复', async () => {
    const conv = useConversationStore()
    const w = mount(ChatView)
    await flushPromises()
    expect(w.find('.chat-input .mcp-banner').exists()).toBe(true)
    // send() 的第一步就是 push 用户消息：横幅应随之隐藏
    conv.messages.push({ id: 1, role: 'user', kind: 'text', text: '双均线策略' })
    await nextTick()
    expect(w.find('.mcp-banner').exists()).toBe(false)
    conv.reset()
    await nextTick()
    expect(w.find('.chat-input .mcp-banner').exists()).toBe(true)
  })

  it('带历史消息进入（对话迭代/在对话中打开）不显示 MCP 横幅', async () => {
    const conv = useConversationStore()
    conv.sid = 's1'
    conv.messages = [{ id: 1, role: 'ai', kind: 'text', text: '已生成' }]
    const w = mount(ChatView)
    await flushPromises()
    expect(w.find('.mcp-banner').exists()).toBe(false)
  })

  it('引导消息的立即回测点击后打开回测表单', async () => {
    const conv = useConversationStore()
    conv.sid = 's1'
    conv.messages = [{ id: 1, role: 'ai', kind: 'text', text: '策略代码已就绪，立即回测看看历史表现？', cta: 'backtest' }]
    const w = mount(ChatView)
    await flushPromises()
    const btn = w.findAll('button').find((b) => b.text() === '立即回测')!
    await btn.trigger('click')
    await nextTick()
    expect(w.findComponent(BacktestForm).exists()).toBe(true)
  })

  it('回测卡片加入影子盘：store 列表非空但不含当前策略时，仍默认选中当前策略', async () => {
    const conv = useConversationStore()
    conv.sid = 's1'
    conv.strategy = { id: 's1', name: '测试策略' }
    conv.messages = [
      { id: 1, role: 'ai', kind: 'run', run: { id: 'r1', strategy_id: 's1', version_ver: 3, start_dt: '20250101', end_dt: '20251231' }, metrics: { total_return: 26.8, n_trades: 12 } } as any,
    ]
    // 缓存列表非空、却缺当前策略 s1（如刚生成的新策略尚未刷新进列表）
    const strat = useStrategiesStore()
    strat.list = [{ id: 'other', name: '别的策略' } as any]
    const w = mount(ChatView)
    await flushPromises()
    await w.findAll('button').find((b) => b.text() === '加入影子盘')!.trigger('click')
    await nextTick()
    const sel = w.findComponent(ShadowCreateSheet).find('select')
    expect((sel.element as HTMLSelectElement).value).toBe('s1')
    expect(sel.text()).toContain('测试策略')
  })
})
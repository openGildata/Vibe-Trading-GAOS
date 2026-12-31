import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ChatMessage from './ChatMessage.vue'
import { useConversationStore } from '@/stores/conversation'
import { strategyDetail } from '@/api/strategy'
import { createBacktest, getBacktest } from '@/api/backtest'

const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/api/strategy', () => ({
  strategyDetail: vi.fn(),
  getVersion: vi.fn(),
  generate: vi.fn(),
  iterate: vi.fn(),
  fix: vi.fn(),
  optimize: vi.fn(),
  jobStatus: vi.fn(),
}))
vi.mock('@/api/backtest', () => ({ createBacktest: vi.fn(), getBacktest: vi.fn() }))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

// 回归：回测卡「查看报告」必须跳真实策略 id，而不是 /strategy/undefined → 404。
// 实时回测卡来自 runBacktest（getBacktest 含 strategy_id）；回放卡来自详情 runs 列清单
// （不含 strategy_id，openStrategy 统一补齐），只摆最新一条成功回测，避免倒序展示历史版本。
describe('聊天回测卡的报告链接', () => {
  it('实时回测完成后查看报告跳真实策略 id', async () => {
    vi.mocked(createBacktest).mockResolvedValue({ run_id: 'r1', status: 'running' })
    vi.mocked(getBacktest).mockResolvedValue({
      id: 'r1', strategy_id: 's1', version_id: 'v3', status: 'done',
      start_dt: '20240101', end_dt: '20240630', version_ver: 3, version_source: 'ai',
      metrics: { total_return: 26.8, n_trades: 12 },
    } as any)
    const conv = useConversationStore()
    conv.sid = 's1'
    await conv.runBacktest({ version_id: 'v3', start: '20240101', end: '20240630', cash: 1e6, benchmark: '000300.SH' })
    const runMsg = conv.messages.find((m) => m.kind === 'run')!
    expect(runMsg).toBeTruthy()

    const w = mount(ChatMessage, { props: { msg: runMsg } })
    const btn = w.findAll('button').find((b) => b.text() === '查看报告')!
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/strategy/s1', query: { tab: 'report', run: 'r1' } })
  })

  it('重新打开策略（回放）补最新一条成功回测卡，查看报告跳真实策略 id', async () => {
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: '贵州茅台双均线', description: '双均线' },
      versions: [{ id: 'v3', ver: 3, source: 'ai', code_hash: 'abc', created_at: '2024-07-03' }],
      runs: [{ id: 'r1', version_id: 'v3', status: 'done', start_dt: '20240101', end_dt: '20240630', created_at: '2024-07-01', metrics_json: '{"total_return":26.8,"n_trades":12}', duration_sec: 18.3, version_source: 'ai', version_ver: 3 }],
      latest_code: 'c',
      latest_version_id: 'v3',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    await conv.openStrategy('s1')
    const runMsgs = conv.messages.filter((m) => m.kind === 'run')
    expect(runMsgs).toHaveLength(1)
    expect(conv.messages[conv.messages.length - 2].text).toContain('1 条回测记录')
    expect(conv.lastRun?.strategy_id).toBe('s1')

    const w = mount(ChatMessage, { props: { msg: runMsgs[0] } })
    const btn = w.findAll('button').find((b) => b.text() === '查看报告')!
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/strategy/s1', query: { tab: 'report', run: 'r1' } })
  })
})
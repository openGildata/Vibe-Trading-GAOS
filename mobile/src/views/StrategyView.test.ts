import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import StrategyView from './StrategyView.vue'
import BacktestForm from '@/components/biz/BacktestForm.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'
import { useConversationStore } from '@/stores/conversation'
import { useStrategiesStore } from '@/stores/strategies'
import { useConfigStore } from '@/stores/config'
import { strategyDetail, getVersion } from '@/api/strategy'
import { createBacktest, getBacktest, startDiagnosis, getDiagnosis } from '@/api/backtest'
import { jobStatus } from '@/api/strategy'
import { parseRun } from '@/utils/json'

const h = vi.hoisted(() => ({ query: {} as Record<string, string>, push: vi.fn() }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { sid: 's1' }, query: h.query }),
  useRouter: () => ({ push: h.push, replace: vi.fn() }),
}))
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
vi.mock('@/api/backtest', () => ({ createBacktest: vi.fn(), getBacktest: vi.fn(), startDiagnosis: vi.fn(), getDiagnosis: vi.fn() }))
vi.mock('@/api/shadow', () => ({ createShadow: vi.fn() }))
vi.mock('@/components/biz/EquityChart.vue', () => ({ default: { name: 'EquityChart', template: '<div class="eq-stub"></div>' } }))

const detail = (runs: any[]) => ({
  strategy: { id: 's1', name: '测试策略', description: '双均线', gen_trace: '[]', pinned: 0 },
  versions: [{ id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-01' }],
  runs,
  latest_code: '# code',
  latest_version_id: 'v3',
  params: '{"fast":10}',
})
const runRow = (over: Record<string, any> = {}) => ({
  id: 'r1',
  strategy_id: 's1',
  version_id: 'v3',
  status: 'done',
  start_dt: '20250101',
  end_dt: '20251231',
  init_cash: 1000000,
  duration_sec: 18.3,
  version_ver: 3,
  metrics_json: JSON.stringify({ total_return: 26.8, annual_return: 58.2, max_drawdown: -8.4, sharpe: 1.92, excess_return: 15.3, n_trades: 12, n_days: 120 }),
  equity_curve_json: '[]',
  trades_json: '[]',
  positions_json: '[]',
  params_snapshot: JSON.stringify({ benchmark: '000300.SH' }),
  ...over,
})

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  // reset 清掉上一用例残留的 mockResolvedValueOnce 队列，避免拒绝值泄漏到下一用例
  vi.mocked(strategyDetail).mockReset()
  vi.mocked(getBacktest).mockReset()
  vi.mocked(createBacktest).mockReset()
  vi.mocked(getDiagnosis).mockReset()
  vi.mocked(startDiagnosis).mockReset()
  h.query = {}
  vi.mocked(strategyDetail).mockResolvedValue(detail([]) as any)
  vi.mocked(getDiagnosis).mockResolvedValue({ status: null, diagnosis: null } as any)
})

describe('StrategyView 回测交互', () => {
  it('进入详情加载期间显示骨架屏，不闪暂无数据/空态，底栏暂不出现', async () => {
    let resolveDetail: (v: any) => void = () => {}
    let firstCall = true
    vi.mocked(strategyDetail).mockImplementation(() => {
      if (firstCall) {
        firstCall = false
        return new Promise((r) => (resolveDetail = r))
      }
      return Promise.resolve(detail([runRow()]) as any)
    })
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    const w = mount(StrategyView)
    await nextTick()
    expect(w.find('.skel').exists()).toBe(true)
    expect(w.text()).not.toContain('暂无代码')
    expect(w.text()).not.toContain('还没有回测记录')
    expect(w.find('.dock').exists()).toBe(false)
    resolveDetail(detail([runRow()]))
    await flushPromises()
    expect(w.find('.skel').exists()).toBe(false)
    expect(w.find('.dock').exists()).toBe(true)
  })
  it('提交回测后立即在本页报告 tab 显示运行中，不阻塞跳转（回归：旧实现 await 整个回测才跳转，期间无任何反馈）', async () => {
    vi.mocked(createBacktest).mockResolvedValue({ run_id: 'r9', status: 'running' })
    // 永不返回的轮询结果：模拟回测仍在跑，验证提交当下就有反馈
    vi.mocked(getBacktest).mockImplementation(() => new Promise(() => {}))
    const w = mount(StrategyView)
    await flushPromises()

    await w.findAll('button').find((b) => b.text() === '运行回测')!.trigger('click')
    const form = w.findComponent(BacktestForm)
    const payload = { version_id: 'v3', start: '20250101', end: '20251231', cash: 1000000, benchmark: '000300.SH' }
    form.vm.$emit('submit', payload)
    await flushPromises()

    expect(createBacktest).toHaveBeenCalledWith(payload)
    expect(w.findAll('.tabs button')[1].classes()).toContain('on')
    expect(w.text()).toContain('回测运行中')
    expect(h.push).not.toHaveBeenCalled()
  })

  it('报告 tab 内联渲染完整报告，不再跳独立报告页', async () => {
    h.query = { tab: 'report', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([runRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()

    expect(w.findAll('.tabs button')[1].classes()).toContain('on')
    expect(w.text()).toContain('总收益')
    expect(w.text()).toContain('净值曲线')
    expect(w.text()).toContain('成交明细')
    expect(w.text()).toContain('参数寻优')
    expect(h.push).not.toHaveBeenCalled()
  })

  it('回测完成后刷新记录列表失败，不把成功报告打成失败卡', async () => {
    vi.mocked(strategyDetail)
      .mockResolvedValueOnce(detail([]) as any)
      .mockResolvedValueOnce(detail([]) as any)
      .mockRejectedValueOnce(new Error('策略不存在'))
    vi.mocked(createBacktest).mockResolvedValue({ run_id: 'r1', status: 'running' })
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()
    await w.findAll('button').find((b) => b.text() === '运行回测')!.trigger('click')
    const form = w.findComponent(BacktestForm)
    form.vm.$emit('submit', { version_id: 'v3', start: '20250101', end: '20251231', cash: 1000000, benchmark: '000300.SH' })
    await flushPromises()
    expect(w.text()).toContain('净值曲线')
    expect(w.text()).not.toContain('回测失败')
  })

  it('失败报告底栏提供 AI 修复重跑，点击立即跳聊天页看进度', async () => {
    h.query = { tab: 'report', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([runRow({ status: 'failed' })]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow({ status: 'failed', error: '取数失败：接口超时' })) as any)
    const w = mount(StrategyView)
    await flushPromises()

    expect(w.text()).toContain('回测失败')
    expect(w.text()).toContain('取数失败：接口超时')
    const fix = w.findAll('.dock button').find((b) => b.text().includes('AI 修复重跑'))!
    await fix.trigger('click')
    expect(h.push).toHaveBeenCalledWith('/')
  })

  it('报告 tab 不再有重复的 run 切换行，报告跟随顶部版本切换且切回命中缓存', async () => {
    const twoVersions = [
      { id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-03' },
      { id: 'v2', ver: 2, source: 'ai', code_hash: 'h2', created_at: '2025-01-02' },
    ]
    vi.mocked(strategyDetail).mockResolvedValue({
      ...detail([runRow(), runRow({ id: 'r2', version_id: 'v2', version_ver: 2 })]),
      versions: twoVersions,
    } as any)
    vi.mocked(getBacktest).mockImplementation(async (rid: string) =>
      parseRun(runRow(rid === 'r2' ? { id: 'r2', version_id: 'v2', version_ver: 2 } : {})) as any)
    const w = mount(StrategyView)
    await flushPromises()
    await w.findAll('.tabs button')[1].trigger('click')

    expect(w.find('.run-seg').exists()).toBe(false)
    expect(getBacktest).toHaveBeenCalledWith('r1')
    await w.findAll('.vseg button').find((b) => b.text().startsWith('v2'))!.trigger('click')
    await flushPromises()
    expect(getBacktest).toHaveBeenCalledWith('r2')
    const calls = vi.mocked(getBacktest).mock.calls.length
    await w.findAll('.vseg button').find((b) => b.text().startsWith('v3'))!.trigger('click')
    await flushPromises()
    // 切回已看过的版本：缓存直接出报告，不再发请求
    expect(vi.mocked(getBacktest).mock.calls.length).toBe(calls)
    expect(w.text()).toContain('总收益')
  })

  it('切到没有回测的版本显示该版本空态与运行回测入口', async () => {
    vi.mocked(strategyDetail).mockResolvedValue({
      ...detail([runRow()]),
      versions: [
        { id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-03' },
        { id: 'v2', ver: 2, source: 'ai', code_hash: 'h2', created_at: '2025-01-02' },
      ],
    } as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()
    await w.findAll('.tabs button')[1].trigger('click')
    await w.findAll('.vseg button').find((b) => b.text().startsWith('v2'))!.trigger('click')
    await flushPromises()
    expect(w.text()).toContain('该版本还没有回测记录')
    expect(w.findAll('.dock button').some((b) => b.text() === '运行回测')).toBe(true)
  })

  it('深链 run 属于旧版本时顶部版本同步切到该版本', async () => {
    h.query = { tab: 'report', run: 'r2' }
    vi.mocked(strategyDetail).mockResolvedValue({
      ...detail([runRow(), runRow({ id: 'r2', version_id: 'v2', version_ver: 2 })]),
      versions: [
        { id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-03' },
        { id: 'v2', ver: 2, source: 'ai', code_hash: 'h2', created_at: '2025-01-02' },
      ],
    } as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow({ id: 'r2', version_id: 'v2', version_ver: 2 })) as any)
    vi.mocked(getVersion).mockResolvedValue({ id: 'v2', code: '# v2', params: {} } as any)
    const w = mount(StrategyView)
    await flushPromises()
    const conv = useConversationStore()
    expect(conv.curVersionId).toBe('v2')
    expect(getBacktest).toHaveBeenCalledWith('r2')
    expect(w.findAll('.vseg button').find((b) => b.text().startsWith('v2'))!.classes()).toContain('on')
  })

  it('报告 tab 加入影子盘：store 列表非空但不含当前策略时，仍默认选中当前策略', async () => {
    h.query = { tab: 'report', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([runRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    // 缓存列表非空、却缺当前策略 s1（如刚生成的新策略尚未刷新进列表）
    const strat = useStrategiesStore()
    strat.list = [{ id: 'other', name: '别的策略' } as any]
    const w = mount(StrategyView)
    await flushPromises()
    await w.findAll('.dock button').find((b) => b.text() === '加入影子盘')!.trigger('click')
    await nextTick()
    const sel = w.findComponent(ShadowCreateSheet).find('select')
    expect((sel.element as HTMLSelectElement).value).toBe('s1')
    expect(sel.text()).toContain('测试策略')
  })
})

describe('StrategyView 风险诊断 tab', () => {
  const posRow = (over: Record<string, any> = {}) =>
    runRow({ positions_json: JSON.stringify([{ code: '600519.SH', name: '贵州茅台', shares: 100 }]), ...over })
  const enableShannon = () => {
    useConfigStore().config = { model: 'm', has_llm: true, shannon_available: true }
  }

  it('深链 tab=diag 直达诊断 tab，未诊断显示 hero 与开始诊断底栏', async () => {
    enableShannon()
    h.query = { tab: 'diag', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([posRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(posRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()

    expect(w.findAll('.tabs button')[2].classes()).toContain('on')
    expect(getDiagnosis).toHaveBeenCalledWith('r1')
    expect(w.text()).toContain('一键组合风险体检')
    expect(w.findAll('.dock button').some((b) => b.text().includes('开始风险诊断'))).toBe(true)
  })

  it('开始诊断：POST 后轮询到 done 原地出 KPI，底栏变重新诊断', async () => {
    enableShannon()
    h.query = { tab: 'diag', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([posRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(posRow()) as any)
    vi.mocked(getDiagnosis)
      .mockResolvedValueOnce({ status: null, diagnosis: null } as any)
      .mockResolvedValue({
        status: 'done',
        diagnosis: { risk_score: 62.4, risk_split: { factor_pct: 58, specific_pct: 42 }, worst_scenario: { total_loss: -0.183, name: '2015 股灾', type: 'historical' }, n_positions: 1, report_url: '/api/reports/risk_r1.html' },
      } as any)
    vi.mocked(startDiagnosis).mockResolvedValue({ status: 'running' })
    const w = mount(StrategyView)
    await flushPromises()

    await w.findAll('.dock button').find((b) => b.text().includes('开始风险诊断'))!.trigger('click')
    await flushPromises()

    expect(startDiagnosis).toHaveBeenCalledWith('r1')
    expect(w.text()).toContain('62.4')
    expect(w.text()).toContain('-18.3%')
    expect(w.findAll('.dock button').some((b) => b.text().includes('重新诊断'))).toBe(true)
  })

  it('诊断跟随顶部版本切换：切版本取该版本回测的诊断', async () => {
    enableShannon()
    h.query = { tab: 'diag', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue({
      ...detail([posRow(), posRow({ id: 'r2', version_id: 'v2', version_ver: 2 })]),
      versions: [
        { id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-03' },
        { id: 'v2', ver: 2, source: 'ai', code_hash: 'h2', created_at: '2025-01-02' },
      ],
    } as any)
    vi.mocked(getBacktest).mockImplementation(async (rid: string) =>
      parseRun(posRow(rid === 'r2' ? { id: 'r2', version_id: 'v2', version_ver: 2 } : {})) as any)
    const w = mount(StrategyView)
    await flushPromises()
    expect(getDiagnosis).toHaveBeenCalledWith('r1')

    await w.findAll('.vseg button').find((b) => b.text().startsWith('v2'))!.trigger('click')
    await flushPromises()
    expect(getDiagnosis).toHaveBeenCalledWith('r2')
  })

  it('诊断失败：展示错误且底栏提供重试', async () => {
    enableShannon()
    h.query = { tab: 'diag', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([posRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(posRow()) as any)
    vi.mocked(getDiagnosis).mockResolvedValue({ status: 'failed', diagnosis: { error: 'MCPError: 服务超时' } } as any)
    const w = mount(StrategyView)
    await flushPromises()

    expect(w.text()).toContain('诊断失败')
    expect(w.text()).toContain('MCPError: 服务超时')
    expect(w.findAll('.dock button').some((b) => b.text().includes('重试诊断'))).toBe(true)
  })

  it('期末空仓：底栏禁用说明，不出开始诊断', async () => {
    enableShannon()
    h.query = { tab: 'diag', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([runRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(runRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()

    expect(w.text()).toContain('期末空仓，暂无法诊断')
    expect(w.findAll('.dock button').some((b) => b.text().includes('开始风险诊断'))).toBe(false)
  })

  it('回测报告内的风险诊断按钮切到诊断 tab（扩展位已激活）', async () => {
    enableShannon()
    h.query = { tab: 'report', run: 'r1' }
    vi.mocked(strategyDetail).mockResolvedValue(detail([posRow()]) as any)
    vi.mocked(getBacktest).mockResolvedValue(parseRun(posRow()) as any)
    const w = mount(StrategyView)
    await flushPromises()

    await w.findAll('button').find((b) => b.text() === '✦ 风险诊断')!.trigger('click')
    expect(w.findAll('.tabs button')[2].classes()).toContain('on')
    expect(w.text()).toContain('一键组合风险体检')
  })
})

})
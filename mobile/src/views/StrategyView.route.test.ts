import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import StrategyView from './StrategyView.vue'
import { strategyDetail } from '@/api/strategy'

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

const detail = {
  strategy: { id: 's1', name: '测试策略', description: '', gen_trace: '[]', pinned: 0 },
  versions: [{ id: 'v3', ver: 3, source: 'ai', code_hash: 'h', created_at: '2025-01-01' }],
  runs: [],
  latest_code: '# code',
  latest_version_id: 'v3',
  params: '{}',
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(strategyDetail).mockResolvedValue(detail as any)
})

describe('StrategyView 路由离开守卫', () => {
  it('离开策略路由时不得请求 /api/strategies/undefined（回归：watch(sid) 带空参触发 load）', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div>chat</div>' } },
        { path: '/strategy/:sid', component: StrategyView },
      ],
    })
    await router.push('/strategy/s1')
    await router.isReady()
    mount(StrategyView, { global: { plugins: [router] } })
    await flushPromises()
    vi.mocked(strategyDetail).mockClear()

    await router.push('/')
    await flushPromises()

    const bad = vi.mocked(strategyDetail).mock.calls.filter((c) => !c[0] || c[0] === 'undefined')
    expect(bad).toEqual([])
  })
})
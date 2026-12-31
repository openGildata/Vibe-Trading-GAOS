import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { watch } from 'vue'
import { useConversationStore } from './conversation'
import { generate, iterate, jobStatus, strategyDetail, getVersion } from '@/api/strategy'

vi.mock('@/api/strategy', () => ({
  generate: vi.fn(),
  jobStatus: vi.fn(),
  iterate: vi.fn(),
  fix: vi.fn(),
  optimize: vi.fn(),
  strategyDetail: vi.fn(),
  getVersion: vi.fn(),
}))
vi.mock('@/api/backtest', () => ({ createBacktest: vi.fn(), getBacktest: vi.fn() }))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.useFakeTimers()
})
afterEach(() => vi.useRealTimers())

describe('conversation 步骤流式更新', () => {
  it('轮询中步骤增长必须触发响应式更新（改代理而非原始对象）', async () => {
    vi.mocked(generate).mockResolvedValue({ job_id: 'j1', status: 'running' })
    vi.mocked(jobStatus)
      .mockResolvedValueOnce({ id: 'j1', status: 'running', steps: [{ kind: 'info', text: 'a' }] })
      .mockResolvedValueOnce({
        id: 'j1',
        status: 'running',
        steps: [
          { kind: 'info', text: 'a' },
          { kind: 'gen', text: 'b' },
        ],
      })
      .mockResolvedValueOnce({ id: 'j1', status: 'failed', error: 'boom', steps: [] })

    const conv = useConversationStore()
    const seen: number[] = []
    const stop = watch(
      () => conv.messages[conv.messages.length - 1]?.steps?.length ?? 0,
      (n) => seen.push(n),
      { flush: 'sync' },
    )
    const p = conv.generate('测试 prompt')
    await vi.advanceTimersByTimeAsync(6000)
    await p
    stop()

    expect(seen).toEqual(expect.arrayContaining([1, 2]))
    expect(conv.messages[conv.messages.length - 1].text).toBe('boom')
    expect(conv.busy).toBe(false)
  })

  it('详情接口的 params 为 JSON 字符串时解析成对象（避免逐字符 chips）', async () => {
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [{ id: 'v1', ver: 1, source: 'ai', code_hash: 'h', created_at: '2024-01-01' }],
      runs: [],
      latest_code: 'code',
      latest_version_id: 'v1',
      params: '{"fast":10,"slow":20}',
    } as any)
    const conv = useConversationStore()
    await conv.openStrategy('s1')
    expect(conv.params).toEqual({ fast: 10, slow: 20 })
    expect(Object.keys(conv.params)).toEqual(['fast', 'slow'])
  })

  it('生成完成重建消息后 busy 必须复位（发送按钮停转）', async () => {
    vi.mocked(generate).mockResolvedValue({ job_id: 'j1', status: 'running' })
    vi.mocked(jobStatus).mockResolvedValueOnce({ id: 'j1', status: 'done', steps: [], result: { strategy_id: 's1' } })
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [],
      runs: [],
      latest_code: 'c',
      latest_version_id: '',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    const p = conv.generate('双均线')
    await vi.advanceTimersByTimeAsync(100)
    await p
    expect(conv.sid).toBe('s1')
    expect(conv.busy).toBe(false)
  })

  it('详情接口 runs 不含 strategy_id（真实列清单），lastRun 与回放回测卡都必须补齐策略 id', async () => {
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [],
      // 与 app/db.py strategy_detail 的 SELECT 列一致：没有 strategy_id
      runs: [{ id: 'r1', version_id: 'v3', status: 'done', start_dt: '20240101', end_dt: '20240630', created_at: '2024-07-01', metrics_json: '{"total_return":26.8}', duration_sec: 18.3, version_source: 'ai', version_ver: 3 }],
      latest_code: 'c',
      latest_version_id: 'v3',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    await conv.openStrategy('s1')
    expect(conv.lastRun?.strategy_id).toBe('s1')
    // 进详情再返回对话页时，已回测过的策略要有报告入口：回放补最新一条成功回测卡
    const runMsgs = conv.messages.filter((m) => m.kind === 'run')
    expect(runMsgs).toHaveLength(1)
    expect(runMsgs[0].run?.strategy_id).toBe('s1')
    expect(runMsgs[0].run?.id).toBe('r1')
    expect(runMsgs[0].metrics).toEqual({ total_return: 26.8 })
    const summary = conv.messages[conv.messages.length - 2]
    expect(summary.kind).toBe('text')
    expect(summary.text).toContain('1 条回测记录')
  })

  it('只有失败/运行中回测时回放不摆回测卡', async () => {
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [],
      runs: [
        { id: 'r2', version_id: 'v1', status: 'running', start_dt: '20240101', end_dt: '20240630', created_at: '2024-07-02', metrics_json: '{}', duration_sec: 0, version_source: 'ai', version_ver: 1 },
        { id: 'r1', version_id: 'v1', status: 'failed', start_dt: '20240101', end_dt: '20240630', created_at: '2024-07-01', metrics_json: '{}', duration_sec: 1, version_source: 'ai', version_ver: 1 },
      ],
      latest_code: 'c',
      latest_version_id: 'v1',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    await conv.openStrategy('s1')
    expect(conv.messages.find((m) => m.kind === 'run')).toBeUndefined()
    expect(conv.lastRun).toBeNull()
  })

  it('回放按发生顺序分段：步骤 → 寻优卡 → 后续步骤，末尾载入摘要＋最新回测卡，不按类别重排', async () => {
    const optRec = { improved: true, ver: 2, base_ver: 1, trials: [], base: { score: 116 }, best: { score: 202 } }
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: {
        id: 's1', name: 'x', description: 'd',
        gen_trace: JSON.stringify([
          { kind: 'gen', text: '第 1 轮推理' },
          { kind: 'optimize_record', text: JSON.stringify(optRec) },
          { kind: 'done', text: '新版本 v2 与回测记录已入库' },
        ]),
      },
      versions: [{ id: 'v2', ver: 2, source: 'optimize', code_hash: 'h', created_at: '2025-01-02' }],
      // 接口按 created_at DESC 返回：v2 的回测在前
      runs: [
        { id: 'r2', version_id: 'v2', status: 'done', start_dt: '20250101', end_dt: '20251231', created_at: '2025-01-02', metrics_json: '{}', duration_sec: 1, version_source: 'optimize', version_ver: 2 },
        { id: 'r1', version_id: 'v1', status: 'done', start_dt: '20250101', end_dt: '20251231', created_at: '2025-01-01', metrics_json: '{}', duration_sec: 1, version_source: 'ai', version_ver: 1 },
      ],
      latest_code: 'c',
      latest_version_id: 'v2',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    await conv.openStrategy('s1')
    expect(conv.messages.map((m) => `${m.role}:${m.kind}`)).toEqual([
      'user:text', 'ai:steps', 'ai:optimize', 'ai:steps', 'ai:text', 'ai:run',
    ])
    expect(conv.messages[2].optimize).toEqual(optRec)
    const summary = conv.messages[conv.messages.length - 2]
    expect(summary.text).toContain('最新版本 v2')
    expect(summary.text).toContain('2 条回测记录')
    // 多条历史只摆最新一条成功回测（r2），避免倒序摆卡把新旧版本顺序倒挂
    const runMsgs = conv.messages.filter((m) => m.kind === 'run')
    expect(runMsgs).toHaveLength(1)
    expect(runMsgs[0].run?.id).toBe('r2')
    expect(runMsgs[0].run?.version_ver).toBe(2)
  })

  it('新对话 reset 后，旧 job 完成不得把旧策略写回新会话', async () => {
    vi.mocked(generate).mockResolvedValue({ job_id: 'j1', status: 'running' })
    vi.mocked(jobStatus)
      .mockResolvedValueOnce({ id: 'j1', status: 'running', steps: [] })
      .mockResolvedValueOnce({ id: 'j1', status: 'done', steps: [], result: { strategy_id: 's9' } })
    const conv = useConversationStore()
    const p = conv.generate('旧会话的生成')
    await vi.advanceTimersByTimeAsync(0)
    conv.reset()
    await vi.advanceTimersByTimeAsync(2500)
    await p
    expect(conv.messages).toEqual([])
    expect(conv.sid).toBe('')
    expect(conv.busy).toBe(false)
    expect(strategyDetail).not.toHaveBeenCalled()
  })

  it('生成完成后追加「立即回测」引导消息', async () => {
    vi.mocked(generate).mockResolvedValue({ job_id: 'j1', status: 'running' })
    vi.mocked(jobStatus).mockResolvedValueOnce({ id: 'j1', status: 'done', steps: [], result: { strategy_id: 's1' } })
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [],
      runs: [],
      latest_code: 'c',
      latest_version_id: '',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    const p = conv.generate('双均线')
    await vi.advanceTimersByTimeAsync(100)
    await p
    const last = conv.messages[conv.messages.length - 1]
    expect(last.cta).toBe('backtest')
    expect(last.text).toContain('立即回测')
  })

  it('迭代完成后追加带新版本号的「立即回测」引导消息', async () => {
    vi.mocked(iterate).mockResolvedValue({ job_id: 'j2', status: 'running' })
    vi.mocked(jobStatus).mockResolvedValueOnce({ id: 'j2', status: 'done', steps: [{ kind: 'done', text: '新版本 v2 已入库' }] })
    vi.mocked(strategyDetail).mockResolvedValue({
      strategy: { id: 's1', name: 'x', description: 'd' },
      versions: [{ id: 'v2', ver: 2, source: 'ai', code_hash: 'h', created_at: '2025-01-02' }],
      runs: [],
      latest_code: 'c',
      latest_version_id: 'v2',
      params: '{}',
    } as any)
    const conv = useConversationStore()
    conv.sid = 's1'
    const p = conv.iterate('加止损')
    await vi.advanceTimersByTimeAsync(100)
    await p
    const last = conv.messages[conv.messages.length - 1]
    expect(last.cta).toBe('backtest')
    expect(last.text).toContain('v2')
  })

  it('selectVersion 乐观高亮、缓存命中不再请求、失败回退', async () => {
    vi.mocked(getVersion).mockResolvedValue({ id: 'v2', code: '# c2', params: { fast: 5 } } as any)
    const conv = useConversationStore()
    conv.curVersionId = 'v1'
    const p = conv.selectVersion('v2')
    expect(conv.curVersionId).toBe('v2')
    await p
    expect(conv.curCode).toBe('# c2')
    expect(conv.params).toEqual({ fast: 5 })
    await conv.selectVersion('v2')
    expect(getVersion).toHaveBeenCalledTimes(1)
    vi.mocked(getVersion).mockRejectedValueOnce(new Error('版本不存在'))
    await expect(conv.selectVersion('v9')).rejects.toThrow('版本不存在')
    expect(conv.curVersionId).toBe('v2')
  })

  it('终态回测进缓存可直接命中，running 不进缓存', () => {
    const conv = useConversationStore()
    conv.rememberRun({ id: 'r1', status: 'running' } as any)
    expect(conv.cachedRun('r1')).toBeNull()
    conv.rememberRun({ id: 'r1', status: 'done' } as any)
    expect(conv.cachedRun('r1')?.status).toBe('done')
    conv.reset()
    expect(conv.cachedRun('r1')).toBeNull()
  })
})

})
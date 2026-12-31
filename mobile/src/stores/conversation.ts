import { defineStore } from 'pinia'
import {
  strategyDetail,
  getVersion,
  generate,
  iterate,
  fix,
  optimize,
  jobStatus,
  type OptimizePayload,
} from '@/api/strategy'
import { createBacktest, getBacktest, type BacktestPayload } from '@/api/backtest'
import { poll } from '@/api/poll'
import { safeParse, parseRun } from '@/utils/json'
import type { JobStep, Run, Version } from '@/api/types'

export interface ChatMsg {
  id: number
  role: 'user' | 'ai'
  kind: 'text' | 'steps' | 'run' | 'optimize'
  text?: string
  steps?: JobStep[]
  run?: Run
  metrics?: any
  optimize?: any
  failedRun?: Run
  busy?: boolean
  cta?: 'backtest'
}

let mid = 0
const msg = (m: Omit<ChatMsg, 'id'>): ChatMsg => ({ id: ++mid, ...m })

// 策略详情接口的 params 是 params_json 原始字符串（版本接口才是对象），统一归一化
const toParams = (p: any): Record<string, any> =>
  typeof p === 'string' ? safeParse<Record<string, any>>(p, {}) : p || {}

function rebuild(d: any): ChatMsg[] {
  const out: ChatMsg[] = []
  const desc = d?.strategy?.description
  if (desc) out.push(msg({ role: 'user', kind: 'text', text: desc }))
  const trace: JobStep[] = safeParse(d?.strategy?.gen_trace, [])
  // 对齐 PC replayTraceBlocks：步骤段与优化结果卡按发生顺序分段回放；
  // 历史回测不全摆卡（接口按时间倒序返回，全摆会把新旧版本顺序倒挂），只在末尾补最新一条成功回测卡
  let buf: JobStep[] = []
  for (const s of trace) {
    if (s.kind === 'optimize_record') {
      if (buf.length) {
        out.push(msg({ role: 'ai', kind: 'steps', steps: buf }))
        buf = []
      }
      const rec = safeParse(s.text, null)
      if (!rec) continue
      out.push(msg({ role: 'ai', kind: 'optimize', optimize: rec }))
    } else buf.push(s)
  }
  if (buf.length) out.push(msg({ role: 'ai', kind: 'steps', steps: buf }))
  const lv = d?.versions?.[0]
  const runs = d?.runs || []
  out.push(msg({
    role: 'ai',
    kind: 'text',
    text: `已载入策略 · 最新版本 v${lv?.ver || 1} · ${runs.length} 条回测记录${desc ? '' : '（该策略未记录原始需求）'}`,
  }))
  // 进详情再返回对话页时消息被重建，已回测过的策略须保留报告入口：
  // 补最新一条成功回测卡（runs 按时间倒序，find 即最新），复用实时回测卡的查看报告/体检/诊断入口
  const done = runs.find((r: any) => r.status === 'done')
  if (done) {
    const run = parseRun(done)
    out.push(msg({ role: 'ai', kind: 'run', run, metrics: run.metrics }))
  }
  return out
}

export const useConversationStore = defineStore('conversation', {
  state: () => ({
    sid: '' as string,
    strategy: null as any,
    versions: [] as Version[],
    curVersionId: '' as string,
    curCode: '' as string,
    params: {} as Record<string, any>,
    messages: [] as ChatMsg[],
    busy: false,
    lastRun: null as Run | null,
    // 版本代码与终态回测不可变，缓存后切换版本/报告免请求
    versionCache: {} as Record<string, { code: string; params: Record<string, any> }>,
    runCache: {} as Record<string, Run>,
    // 会话序号：仅 reset 递增。不能用「消息是否还在数组里」判断会话是否被重置——
    // generate 完成时 openStrategy 会重建 messages，旧消息脱离数组但会话并未重置
    sessionSeq: 0,
  }),
  getters: {
    curVersion: (s) => s.versions.find((v) => v.id === s.curVersionId) || null,
    latestVer: (s) => (s.versions.length ? s.versions[0].ver : 0),
  },
  actions: {
    reset() {
      this.sid = ''
      this.strategy = null
      this.versions = []
      this.curVersionId = ''
      this.curCode = ''
      this.params = {}
      this.messages = []
      this.lastRun = null
      this.versionCache = {}
      this.runCache = {}
      this.busy = false
      this.sessionSeq++
    },
    async openStrategy(sid: string) {
      const d = await strategyDetail(sid)
      // 详情接口 runs 列清单不含 strategy_id（app/db.py），入口统一补齐，否则报告链接跳 /strategy/undefined
      const runs = (d.runs || []).map((r: any) => ({ ...r, strategy_id: r.strategy_id || sid }))
      this.sid = sid
      this.strategy = d.strategy
      this.versions = d.versions || []
      this.curVersionId = d.latest_version_id || this.versions[0]?.id || ''
      this.curCode = d.latest_code || ''
      this.params = toParams(d.params)
      this.messages = rebuild({ ...d, runs })
      const done = runs.find((r: any) => r.status === 'done')
      this.lastRun = done ? parseRun(done) : null
    },
    async selectVersion(vid: string) {
      // 乐观高亮：不等接口返回，切换手感即时；失败再回退
      const prev = this.curVersionId
      this.curVersionId = vid
      const hit = this.versionCache[vid]
      if (hit) {
        this.curCode = hit.code
        this.params = hit.params
        return
      }
      try {
        const v = await getVersion(vid)
        this.versionCache[vid] = { code: v.code || '', params: toParams(v.params) }
        // 快速连点时旧请求后到：只认当前选中的版本
        if (this.curVersionId === vid) {
          this.curCode = this.versionCache[vid].code
          this.params = this.versionCache[vid].params
        }
      } catch (e) {
        this.curVersionId = prev
        throw e
      }
    },
    cachedRun(rid: string): Run | null {
      const r = this.runCache[rid]
      return r && ['done', 'failed', 'timeout'].includes(r.status) ? r : null
    },
    rememberRun(run: Run) {
      if (['done', 'failed', 'timeout'].includes(run.status)) this.runCache[run.id] = run
    },
    async refreshDetail() {
      if (!this.sid) return
      const d = await strategyDetail(this.sid)
      this.strategy = d.strategy
      this.versions = d.versions || []
      this.curVersionId = d.latest_version_id || this.versions[0]?.id || ''
      this.curCode = d.latest_code || ''
      this.params = toParams(d.params)
    },
    async generate(prompt: string) {
      this.busy = true
      const seq = this.sessionSeq
      this.messages.push(msg({ role: 'user', kind: 'text', text: prompt }))
      this.messages.push(msg({ role: 'ai', kind: 'steps', steps: [], busy: true }))
      // 取数组里的响应式代理再改：改 push 前的原始对象不会触发视图更新
      const m = this.messages[this.messages.length - 1]
      try {
        const { job_id } = await generate(prompt)
        const job = await poll(() => jobStatus(job_id), (j) => j.status !== 'running', {
          interval: 2000,
          onUpdate: (j) => (m.steps = j.steps || []),
        })
        // 会话已被 reset（新对话）：旧 job 的结果不得写回新会话
        if (seq !== this.sessionSeq) return
        if (job.status === 'done' && job.result?.strategy_id) {
          await this.openStrategy(job.result.strategy_id)
          this.messages.push(msg({ role: 'ai', kind: 'text', text: '策略代码已就绪，立即回测看看历史表现？', cta: 'backtest' }))
        } else {
          m.busy = false
          m.kind = 'text'
          m.text = job.error || '生成失败'
        }
      } catch (e: any) {
        m.busy = false
        m.kind = 'text'
        m.text = String(e?.message || e)
      } finally {
        if (seq === this.sessionSeq) this.busy = false
      }
    },
    async iterate(prompt: string) {
      if (!this.sid) return
      this.busy = true
      const seq = this.sessionSeq
      this.messages.push(msg({ role: 'user', kind: 'text', text: prompt }))
      this.messages.push(msg({ role: 'ai', kind: 'steps', steps: [], busy: true }))
      const m = this.messages[this.messages.length - 1]
      try {
        const { job_id } = await iterate(this.sid, prompt)
        const job = await poll(() => jobStatus(job_id), (j) => j.status !== 'running', {
          interval: 2000,
          onUpdate: (j) => (m.steps = j.steps || []),
        })
        if (seq !== this.sessionSeq) return
        m.busy = false
        if (job.status === 'done') {
          m.steps = job.steps || []
          await this.refreshDetail()
          this.messages.push(msg({ role: 'ai', kind: 'text', text: `迭代完成，新版本 v${this.latestVer} 已保存，立即回测看看效果？`, cta: 'backtest' }))
        } else {
          m.kind = 'text'
          m.text = job.error || '迭代失败'
        }
      } catch (e: any) {
        m.busy = false
        m.kind = 'text'
        m.text = String(e?.message || e)
      } finally {
        if (seq === this.sessionSeq) this.busy = false
      }
    },
    async runBacktest(payload: BacktestPayload) {
      this.busy = true
      const seq = this.sessionSeq
      this.messages.push(
        msg({
          role: 'ai',
          kind: 'steps',
          busy: true,
          steps: [{ kind: 'info', text: '回测运行中…（首次需从聚源取数，10-30 秒）' }],
        }),
      )
      const m = this.messages[this.messages.length - 1]
      try {
        const { run_id } = await createBacktest(payload)
        const run = await poll(
          () => getBacktest(run_id),
          (r) => ['done', 'failed', 'timeout'].includes(r.status),
          { interval: 3000 },
        )
        if (seq !== this.sessionSeq) return
        m.busy = false
        if (run.status === 'done') {
          m.kind = 'run'
          m.run = run
          m.metrics = run.metrics
          this.lastRun = run
        } else {
          m.kind = 'text'
          m.text = `回测失败：${String(run.error || run.status).split('\n')[0]}`
          m.failedRun = run
        }
        this.rememberRun(run)
      } catch (e: any) {
        m.busy = false
        m.kind = 'text'
        m.text = String(e?.message || e)
      } finally {
        if (seq === this.sessionSeq) this.busy = false
      }
    },
    async fixRun(m: ChatMsg) {
      const run = m.failedRun
      if (!run) return
      this.busy = true
      const seq = this.sessionSeq
      this.messages.push(
        msg({
          role: 'ai',
          kind: 'steps',
          busy: true,
          steps: [{ kind: 'info', text: '🛠 AI 修复中：分析报错 → 生成修复代码 → 沙箱校验…（约 10-60 秒）' }],
        }),
      )
      const fm = this.messages[this.messages.length - 1]
      try {
        const res = await fix(run.strategy_id, run.id)
        if (seq !== this.sessionSeq) return
        fm.busy = false
        fm.steps = [{ kind: 'done', text: `🛠 修复完成 · 新版本 v${res.ver}（${res.rounds} 轮）· 自动重跑回测…` }]
        await this.refreshDetail()
        this.curVersionId = res.version_id
        const bench = run.params_snapshot?.benchmark || '000300.SH'
        await this.runBacktest({
          version_id: res.version_id,
          start: run.start_dt,
          end: run.end_dt,
          cash: run.init_cash,
          benchmark: bench,
        })
      } catch (e: any) {
        fm.busy = false
        fm.kind = 'text'
        fm.text = `修复失败：${String(e?.message || e)}`
      } finally {
        if (seq === this.sessionSeq) this.busy = false
      }
    },
    async optimize(payload: OptimizePayload = {}) {
      if (!this.sid) return
      this.busy = true
      const seq = this.sessionSeq
      this.messages.push(
        msg({
          role: 'ai',
          kind: 'steps',
          busy: true,
          steps: [{ kind: 'info', text: '参数寻优中：同区间扰动参数逐组真实重跑…' }],
        }),
      )
      const m = this.messages[this.messages.length - 1]
      try {
        const { job_id } = await optimize(this.sid, payload)
        const job = await poll(() => jobStatus(job_id), (j) => j.status !== 'running', {
          interval: 2500,
          onUpdate: (j) => (m.steps = j.steps || []),
        })
        if (seq !== this.sessionSeq) return
        m.busy = false
        if (job.status === 'done' && job.result) {
          m.kind = 'optimize'
          m.optimize = job.result
          await this.refreshDetail()
        } else {
          m.kind = 'text'
          m.text = job.error || '寻优失败'
        }
      } catch (e: any) {
        m.busy = false
        m.kind = 'text'
        m.text = String(e?.message || e)
      } finally {
        if (seq === this.sessionSeq) this.busy = false
      }
    },
  },
})
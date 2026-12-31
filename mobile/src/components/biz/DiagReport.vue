<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue'
import type { DiagnosisInfo, Run } from '@/api/types'
import { fmtDate, pnlClass } from '@/utils/format'
import { reportUrlSafe } from '@/utils/reportUrl'
import { applyMobileReportTheme } from '@/utils/reportMobileTheme'

const props = defineProps<{
  run: Run | null
  diag: DiagnosisInfo | null
  loading?: boolean
  shannonAvailable?: boolean
}>()

// 文案与因子中文名对齐 PC static/index.html（diagHero / diagKpis / diagNoPos）
const F_CN: Record<string, string> = {
  BETA: '贝塔', VALUE: '价值', GROWTH: '成长', QUALITY: '质量',
  MOMENTUM_12M: '动量12M', MOMENTUM_6M: '动量6M', VOLATILITY: '波动率',
  LIQUIDITY: '流动性', SIZE: '规模', LEVERAGE: '杠杆',
}
const F_TYPE: Record<string, string> = {
  historical: '历史回放', hypothetical: '假设冲击', covariance_stress: '协方差压力',
}
const POS_CN: Record<string, string> = { overweight: '超配', underweight: '低配', neutral: '中性' }
const SRC_CN: Record<string, string> = { optimize: '⚡ 参数寻优' }

const x = computed<Record<string, any>>(() => props.diag?.diagnosis || {})
const state = computed(() => {
  if (!props.run || props.run.status !== 'done') return 'no-run'
  if (props.loading && !props.diag) return 'loading'
  const st = props.diag?.status
  if (st === 'running') return 'running'
  if (st === 'failed') return 'failed'
  if (st === 'done' && props.diag?.diagnosis) return 'done'
  if (!props.run.positions?.length) return 'no-pos'
  if (!props.shannonAvailable) return 'unavailable'
  return 'hero'
})

const srcLabel = computed(() => {
  const s = props.run?.version_source || ''
  return SRC_CN[s] ? `（${SRC_CN[s]}）` : ''
})
const riskScore = computed(() => (x.value.risk_score != null ? Number(x.value.risk_score).toFixed(1) : '—'))
const marketMedian = computed(() =>
  x.value.market_risk?.median != null ? `市场中位 ${Number(x.value.market_risk.median).toFixed(1)}` : '模型相对分',
)
const splitText = computed(() => {
  const rs = x.value.risk_split || {}
  return rs.factor_pct != null ? `${rs.factor_pct}% / ${rs.specific_pct}%` : '—'
})
const worst = computed(() => x.value.worst_scenario || {})
const worstLoss = computed(() => {
  const v = worst.value.total_loss
  return v != null ? `${(v * 100).toFixed(1)}%` : '—'
})
const worstSub = computed(() => {
  const w = worst.value
  const tl = w.type ? F_TYPE[w.type] || w.type : ''
  const name = String(w.name || '')
  if (!name) return tl || '—'
  // 情景名自带类型括号（如「2008金融危机（历史回放）」）时不再追加，避免重复文案多占一行
  return tl && !name.includes(tl) ? `${name} · ${tl}` : name
})
const styleTags = computed(() =>
  (x.value.style_tags || []).map((t: any) => {
    const pos = POS_CN[t.positioning] || ''
    const e = t.exposure == null ? '' : ` ${t.exposure >= 0 ? '+' : ''}${Number(t.exposure).toFixed(2)}σ`
    return `${F_CN[t.factor] || t.factor} ${pos}${e}`.trim()
  }),
)
const notes = computed<string[]>(() => x.value.notes || [])
const reportUrl = computed(() => reportUrlSafe(x.value.report_url))

// iframe 高度随报告内容自适应（同源可读 scrollHeight）；报告内部渲染有延迟，补一次延时测量
const frameEl = ref<HTMLIFrameElement>()
const frameH = ref(600)
let fitTimer: ReturnType<typeof setTimeout> | undefined
function fitFrame() {
  try {
    const h = frameEl.value?.contentDocument?.documentElement.scrollHeight
    if (h) frameH.value = Math.max(600, h + 16)
  } catch {
    frameH.value = 1600
  }
}
// 报告为 PC 暗色存量 HTML：暗色原文在解析阶段即首绘，覆盖等到 load 才注入会闪暗色。
// 故注入完成前 iframe 保持 opacity:0（外层浅色容器 + spin 作即时反馈），注入后再淡入。
const frameReady = ref(false)
function onFrameLoad() {
  if (reportUrl.value === 'about:blank') {
    frameReady.value = true
    return
  }
  applyMobileReportTheme(frameEl.value)
  frameReady.value = true
  fitFrame()
}
watch(reportUrl, (u) => {
  if (u === 'about:blank') return
  frameReady.value = false
  frameH.value = 600
  clearTimeout(fitTimer)
  fitTimer = setTimeout(fitFrame, 600)
})
onBeforeUnmount(() => clearTimeout(fitTimer))
</script>

<template>
  <div v-if="state === 'no-run'" class="gl card note" style="padding: 22px">
    暂无风险诊断<br />先运行回测（需期末持仓）
  </div>
  <div v-else-if="state === 'loading'" class="gl card note load"><span class="spin"></span> 诊断信息加载中…</div>

  <template v-else>
    <div v-if="state !== 'no-pos'" class="sub ver-line">
      <span class="seg">诊断对象：版本 v{{ run?.version_ver ?? '—' }}{{ srcLabel }}</span>
      <span class="seg">· 回测 {{ fmtDate(run?.start_dt) }} ~ {{ fmtDate(run?.end_dt) }}</span>
    </div>

    <div v-if="state === 'running'" class="gl card running">
      <span class="spin"></span>
      <div>
        <div class="h">香农风险管理进行中</div>
        <div class="sub" style="margin-top: 3px">持仓诊断 → 市场风格 → 压力测试（约 30-90 秒）…</div>
      </div>
    </div>

    <div v-else-if="state === 'failed'" class="gl card">
      <span class="dh-badge">✦ 香农风险管理</span>
      <div class="h up" style="margin: 8px 0 6px">诊断失败</div>
      <div class="err-box">{{ String(x.error || '未知错误') }}</div>
      <div class="note" style="margin-top: 10px">可在下方底栏重试诊断</div>
    </div>

    <template v-else-if="state === 'done'">
      <div class="kpis">
        <div class="dk">
          <div class="k">组合风险分</div>
          <div class="v">{{ riskScore }}</div>
          <div class="s">{{ marketMedian }}</div>
        </div>
        <div class="dk">
          <div class="k">风格 / 个股自身风险</div>
          <div class="v split">{{ splitText }}</div>
          <div class="s">
            <span v-if="x.diagnosis_date">{{ x.diagnosis_date }}</span>
            <span>{{ x.n_positions ?? '—' }} 只持仓</span>
          </div>
        </div>
        <div class="dk">
          <div class="k">最坏情景</div>
          <div class="v" :class="pnlClass(worst.total_loss)">{{ worstLoss }}</div>
          <div class="s">{{ worstSub }}</div>
        </div>
      </div>
      <div v-if="styleTags.length" class="diag-tags">
        <span class="lbl">主要风格：</span>
        <span class="tags-row">
          <span v-for="t in styleTags" :key="t" class="chip chip-acc">{{ t }}</span>
        </span>
      </div>
      <div v-for="(n, i) in notes" :key="i" class="diag-note">⚠ {{ n }}</div>
      <div class="toolbar">
        <span>完整报告（风格画像 · 风险归因 · 压力测试）</span>
      </div>
      <div class="frame-wrap" :class="{ ready: frameReady }">
        <div class="frame-ph"><span class="spin"></span></div>
        <iframe
          ref="frameEl"
          class="diag-frame"
          :src="reportUrl"
          :style="{ height: frameH + 'px' }"
          title="香农风险诊断报告"
          @load="onFrameLoad"
        ></iframe>
      </div>
    </template>

    <div v-else-if="state === 'no-pos'" class="gl card hero">
      <span class="dh-badge">✦ 香农风险管理</span>
      <h3>期末空仓，暂无法诊断</h3>
      <p>风险诊断基于<b>回测期末持仓快照</b>——本次回测结束时未持有任何股票，没有可分析的对象。</p>
      <div class="dh-feats">
        <div class="dh-f"><b>为什么会空仓</b><span>策略可能始终未触发买入，或期末前已全部卖出</span></div>
        <div class="dh-f"><b>如何继续诊断</b><span>调整买入条件 / 放宽信号阈值 / 更换回测区间，重新生成并回测</span></div>
      </div>
      <div class="dh-note">确保期末仍持有仓位后，即可一键完成风格画像 · 风险归因 · 压力测试</div>
    </div>

    <div v-else-if="state === 'unavailable'" class="gl card note" style="padding: 22px">
      香农风险管理服务未配置（VQ_SHANNON_URL），诊断功能未开通
    </div>

    <div v-else class="gl card hero">
      <span class="dh-badge">✦ 香农风险管理</span>
      <h3>一键组合风险体检</h3>
      <p>基于回测期末持仓，从三个维度客观刻画组合的风险特征：</p>
      <div class="dh-feats">
        <div class="dh-f"><b>风格画像</b><span>大盘/小盘、估值/成长等 10 因子暴露与人话档位</span></div>
        <div class="dh-f"><b>风险归因</b><span>风险来自风格押注还是个股自身，Top 贡献个股</span></div>
        <div class="dh-f"><b>压力测试</b><span>历史股灾回放与假设冲击下的情景损益估算</span></div>
      </div>
      <div class="dh-note">数据由香农风险管理（ShannonAnalyze）提供 · 仅描述风险特征，不构成投资建议<br />点击下方底栏「开始风险诊断」发起</div>
    </div>
  </template>
</template>

<style scoped>
.load {
  padding: 30px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
.ver-line {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 6px;
  line-height: 1.6;
}
/* 只在段间断行：日期区间不被切半 */
.ver-line .seg {
  white-space: nowrap;
}
.running {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 18px;
}
.dh-badge {
  display: inline-flex;
  font-size: 11.5px;
  font-weight: 750;
  color: var(--ink);
  background: rgba(27, 34, 48, 0.08);
  border: 1px solid rgba(27, 34, 48, 0.16);
  padding: 4px 11px;
  border-radius: var(--r-pill);
}
.hero h3 {
  font-size: 17px;
  font-weight: 800;
  margin: 10px 0 6px;
}
.hero p {
  font-size: 12.5px;
  color: var(--ink-2);
  line-height: 1.65;
}
.dh-feats {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 12px 0;
}
.dh-f {
  border-radius: 14px;
  padding: 10px 12px;
  background: rgba(255, 255, 255, 0.5);
  border: 1px solid var(--glass-border);
}
.dh-f b {
  font-size: 13px;
  display: block;
  margin-bottom: 2px;
}
.dh-f span {
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.55;
  display: block;
}
.dh-note {
  font-size: 11px;
  color: var(--muted);
  text-align: center;
  line-height: 1.7;
}
.err-box {
  font-size: 12.5px;
  color: var(--up);
  line-height: 1.6;
  background: var(--up-soft);
  border: 1px solid rgba(229, 72, 77, 0.25);
  border-radius: 12px;
  padding: 9px 12px;
  white-space: pre-wrap;
  word-break: break-all;
}
.kpis {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  align-items: stretch;
}
/* 三卡同节奏：标签预留两行高、数值统一水平带、副文案贴底，三条水平线跨卡对齐 */
.dk {
  border-radius: 16px;
  padding: 11px 8px 10px;
  text-align: center;
  background: var(--glass-bg);
  border: 1px solid var(--glass-border);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.8), 0 4px 12px rgba(28, 48, 90, 0.08);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.dk .k {
  font-size: 10.5px;
  color: var(--muted);
  line-height: 1.4;
  min-height: 2.8em;
}
.dk .v {
  font-size: 17px;
  font-weight: 800;
  height: 22px;
  display: flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
}
.dk .v.split {
  font-size: 13px;
}
.dk .s {
  font-size: 10px;
  color: var(--muted);
  line-height: 1.45;
  margin-top: auto;
}
.dk .s span {
  display: block;
}
.diag-tags {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-2);
}
.diag-tags .lbl {
  flex: none;
}
/* 标签独立行后 chips 齐左排布：常见 3 因子一行放下，更多时换行也成排不挂缩进 */
.tags-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.tags-row .chip {
  font-size: 11.5px;
  padding: 3px 10px;
}
.diag-note {
  font-size: 11.5px;
  color: var(--warn);
  background: var(--warn-soft);
  border: 1px solid rgba(224, 138, 47, 0.3);
  border-radius: 12px;
  padding: 8px 11px;
  line-height: 1.6;
}
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--ink-2);
}
.frame-wrap {
  position: relative;
  border: 1px solid var(--glass-border);
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.72);
  overflow: hidden;
}
.frame-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
}
.frame-wrap.ready .frame-ph {
  display: none;
}
.diag-frame {
  display: block;
  width: 100%;
  border: none;
  background: transparent;
  opacity: 0;
  transition: opacity 0.2s ease;
}
.frame-wrap.ready .diag-frame {
  opacity: 1;
}
</style>
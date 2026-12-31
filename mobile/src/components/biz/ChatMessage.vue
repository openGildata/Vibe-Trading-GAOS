<script setup lang="ts">
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import GlassButton from '@/components/glass/GlassButton.vue'
import VIcon from '@/components/glass/VIcon.vue'
import { fmtPct, fmtNum, pnlClass, fmtDate } from '@/utils/format'
import { useConversationStore } from '@/stores/conversation'
import { useConfigStore } from '@/stores/config'
import type { ChatMsg } from '@/stores/conversation'
import aiAvatar from '@/assets/ai-avatar.png'

const props = defineProps<{ msg: ChatMsg }>()
const emit = defineEmits<{ (e: 'fix', m: ChatMsg): void; (e: 'add-shadow', run: any): void; (e: 'backtest'): void }>()
const router = useRouter()
const conv = useConversationStore()
const cfg = useConfigStore()
const shannonAvailable = computed(() => !!cfg.config?.shannon_available)

const steps = computed(() => props.msg.steps || [])
// 第一层（步骤列表）默认展开，完成后也不收起；第二层（单步全文）仍单行截断、点按展开
const traceOpen = ref(true)
const detailOpen = ref(false)
// 每条步骤默认单行截断，点按才展开完整文本，避免长步骤占满屏
const openSteps = ref(new Set<number>())
function toggleStep(i: number) {
  if (openSteps.value.has(i)) openSteps.value.delete(i)
  else openSteps.value.add(i)
}

const genRounds = computed(() => steps.value.filter((s) => s.kind === 'gen').length)
const lastStep = computed(() => steps.value[steps.value.length - 1]?.text || '')
const statusText = computed(() => {
  if (props.msg.busy) return lastStep.value || '处理中…'
  if (genRounds.value) return `生成完成 · ${genRounds.value} 轮推理${genRounds.value > 1 ? '（含自修复）' : ''}`
  return lastStep.value || '执行完成'
})

const opt = computed<any>(() => props.msg.optimize || {})
const trials = computed<any[]>(() => opt.value.trials || [])
const rank = computed(() =>
  [...trials.value].sort((a, b) => (b.score ?? -9e9) - (a.score ?? -9e9)).slice(0, 6),
)
const changes = computed(() =>
  Object.entries(opt.value.changes || opt.value.best?.changes || {}).map(([k, v]: [string, any]) => ({
    k,
    text: `${k} ${v?.[0]} → ${v?.[1]}`,
  })),
)
const cmpRows = computed(() => {
  const b = opt.value.base?.metrics || {}
  const m = opt.value.best?.metrics || {}
  const defs: [string, string, boolean][] = [
    ['年化收益', 'annual_return', true],
    ['总收益', 'total_return', true],
    ['最大回撤', 'max_drawdown', true],
    ['夏普', 'sharpe', false],
  ]
  return defs.map(([label, k, isPct]) => {
    const x = b[k]
    const y = m[k]
    const d = typeof x === 'number' && typeof y === 'number' ? y - x : null
    return {
      label,
      base: isPct ? fmtPct(x) : fmtNum(x),
      best: isPct ? fmtPct(y) : fmtNum(y),
      delta: d == null ? '--' : `${d > 0 ? '+' : ''}${d.toFixed(isPct ? 1 : 2)}${isPct ? 'pp' : ''}`,
      cls: pnlClass(d),
    }
  })
})


function goStrategy(tab: string, strategyId?: string, rid?: string) {
  const target = strategyId || conv.sid
  router.push({ path: '/strategy/' + target, query: rid ? { tab, run: rid } : { tab } })
}
</script>

<template>
  <div v-if="msg.role === 'user'" class="msg user">
    <div class="bub">{{ msg.text }}</div>
  </div>
  <div v-else class="msg ai">
    <div class="who"><img class="ai-avatar" :src="aiAvatar" alt="AI" />Vibe-Trading-GAOS Agent</div>
    <div class="bub" style="width: 92%">
      <template v-if="msg.kind === 'steps'">
        <div class="proc">
          <span v-if="msg.busy" class="spin"></span>
          <span v-else class="ok">✓</span>
          <span class="proc-text">{{ statusText }}</span>
        </div>
        <button class="trace-head" :class="{ open: traceOpen }" :aria-expanded="traceOpen" @click="traceOpen = !traceOpen">
          <VIcon class="chev" name="chevron" :size="14" />
          执行步骤
          <span class="cnt">{{ steps.length }} 步</span>
        </button>
        <div v-show="traceOpen" class="trace-body">
          <button
            v-for="(s, i) in steps"
            :key="i"
            class="step"
            :class="{ open: openSteps.has(i) }"
            :aria-expanded="openSteps.has(i)"
            @click="toggleStep(i)"
          >
            <span v-if="s.kind === 'error'" class="err">✕</span>
            <span v-else-if="msg.busy && i === steps.length - 1" class="spin"></span>
            <span v-else class="ok">✓</span>
            <span class="txt">{{ s.text }}</span>
          </button>
          <div v-if="msg.busy && !steps.length" class="step"><span class="spin"></span><span class="txt">处理中…</span></div>
        </div>
      </template>

      <template v-else-if="msg.kind === 'text'">
        <div class="err-text" :class="{ up: msg.failedRun }">{{ msg.text }}</div>
        <GlassButton v-if="msg.failedRun" sm variant="pri" style="margin-top: 10px" @click="emit('fix', msg)">
          🛠 AI 修复重跑
        </GlassButton>
        <GlassButton v-else-if="msg.cta === 'backtest'" sm variant="pri" style="margin-top: 10px" @click="emit('backtest')">
          立即回测
        </GlassButton>
      </template>

      <template v-else-if="msg.kind === 'run'">
        <div class="spread">
          <span class="h">回测完成 · v{{ msg.run?.version_ver }}</span>
          <span class="chip" :class="pnlClass(msg.metrics?.total_return)">{{ fmtPct(msg.metrics?.total_return) }}</span>
        </div>
        <div class="sub run-sub">
          {{ fmtDate(msg.run?.start_dt) }} ~ {{ fmtDate(msg.run?.end_dt) }} · {{ msg.metrics?.n_trades ?? 0 }} 笔交易
        </div>
        <div class="row" style="gap: 8px">
          <GlassButton sm variant="pri" style="flex: 1" @click="goStrategy('report', msg.run?.strategy_id, msg.run?.id)">查看报告</GlassButton>
        </div>
        <div class="row" style="gap: 8px; margin-top: 8px">
          <GlassButton v-if="shannonAvailable" sm style="flex: 1" @click="goStrategy('diag', msg.run?.strategy_id, msg.run?.id)">✦ 风险诊断</GlassButton>
          <GlassButton sm style="flex: 1" @click="emit('add-shadow', msg.run)">加入影子盘</GlassButton>
        </div>
        <div class="note diag-hint">
          <template v-if="shannonAvailable"><br />✦ 风险诊断＝期末持仓风格画像 · 风险归因 · 压力测试</template>
        </div>
      </template>

      <template v-else-if="msg.kind === 'optimize'">
        <div class="spread">
          <span class="h">参数寻优</span>
          <span class="chip" :class="opt.improved ? 'chip-up' : 'chip-acc'">
            {{ opt.improved ? '已提升' : '已是邻域最优' }}
          </span>
        </div>
        <div class="sub run-sub">
          评估 {{ trials.length }} 个候选 · 评分 {{ fmtNum(opt.base?.score) }} → {{ fmtNum(opt.best?.score) }}
          <template v-if="opt.improved"> · 新版本 v{{ opt.ver }}</template>
        </div>
        <div v-if="changes.length" class="chg-row">
          <span v-for="c in changes" :key="c.k" class="chip chip-gold">{{ c.text }}</span>
        </div>
        <div v-if="!opt.improved" class="note reason">{{ opt.reason || '未发现明显更优的参数组合' }}</div>

        <button
          v-if="trials.length"
          class="trace-head"
          :class="{ open: detailOpen }"
          :aria-expanded="detailOpen"
          @click="detailOpen = !detailOpen"
        >
          <VIcon class="chev" name="chevron" :size="14" />
          寻优明细
          <span class="cnt">{{ trials.length }} 个候选</span>
        </button>
        <div v-show="detailOpen" class="trace-body">
          <template v-if="opt.improved">
            <div class="cmp-head">
              <span>指标</span><span>基线 v{{ opt.base_ver }}</span><span>优化后 v{{ opt.ver }}</span><span>变化</span>
            </div>
            <div v-for="r in cmpRows" :key="r.label" class="cmp-row">
              <span class="cmp-k">{{ r.label }}</span>
              <span class="muted">{{ r.base }}</span>
              <span class="cmp-b" :class="r.cls">{{ r.best }}</span>
              <span :class="r.cls">{{ r.delta }}</span>
            </div>
            <div class="sect">候选排行（同区间重跑）</div>
          </template>
          <div v-for="(t, i) in rank" :key="i" class="cand">
            <div class="spread">
              <span class="cand-label">{{ t.label }}</span>
              <span class="cand-score" :class="pnlClass((t.score ?? 0) - (opt.base?.score ?? 0))">{{ fmtNum(t.score) }}</span>
            </div>
            <div v-if="t.ok" class="sub cand-m">
              年化 {{ fmtPct(t.metrics?.annual_return) }} · 回撤 {{ fmtPct(t.metrics?.max_drawdown) }} · 夏普 {{ fmtNum(t.metrics?.sharpe) }}
            </div>
            <div v-else class="sub cand-m up">{{ String(t.error || '样本不足').slice(0, 40) }}</div>
          </div>
        </div>

        <div v-if="opt.improved" class="row" style="gap: 8px; margin-top: 10px">
          <GlassButton sm variant="pri" style="flex: 1" @click="router.push({ path: '/strategy/' + conv.sid, query: { tab: 'report', run: opt.run_id } })">查看新报告</GlassButton>
        </div>
        <div v-if="opt.caveat" class="note caveat">⚠ {{ opt.caveat }}</div>
      </template>

    </div>
  </div>
</template>

<style scoped>
.step {
  width: 100%;
  background: none;
  border: none;
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  padding: 4px 0;
}
.step:active {
  opacity: 0.65;
}
.step .txt {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.5;
}
.step.open .txt {
  white-space: normal;
  overflow: visible;
}
.proc {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
  padding-bottom: 6px;
}
.proc .ok {
  color: var(--down);
  font-weight: 800;
}
.proc-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.5;
}
.err-text {
  white-space: pre-wrap;
  line-height: 1.65;
}
.run-sub {
  margin: 6px 0 10px;
  line-height: 1.6;
}
.chg-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 4px;
}
.reason {
  text-align: left;
  margin: 4px 0;
  line-height: 1.6;
}
.cmp-head,
.cmp-row {
  display: grid;
  grid-template-columns: 62px 1fr 1fr 56px;
  gap: 6px;
  align-items: center;
  font-size: 12px;
  padding: 5px 0;
  text-align: right;
}
.cmp-head {
  color: var(--muted);
  font-size: 11px;
  border-bottom: 1px solid rgba(120, 140, 180, 0.18);
}
.cmp-head > span:first-child,
.cmp-k {
  text-align: left;
}
.cmp-row {
  border-bottom: 1px solid rgba(120, 140, 180, 0.1);
}
.cmp-row:last-of-type {
  border-bottom: none;
}
.cmp-k {
  color: var(--ink-2);
}
.cmp-b {
  font-weight: 750;
}
.sect {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--muted);
  margin: 10px 0 4px;
}
.cand {
  padding: 7px 0;
  border-bottom: 1px solid rgba(120, 140, 180, 0.12);
}
.cand:last-child {
  border-bottom: none;
}
.cand-label {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--ink);
  word-break: break-all;
}
.cand-score {
  font-size: 12.5px;
  font-weight: 750;
  flex: none;
  margin-left: 8px;
}
.cand-m {
  margin-top: 3px;
  line-height: 1.55;
}
.caveat {
  text-align: left;
  margin-top: 10px;
  line-height: 1.6;
}
.diag-hint {
  text-align: left;
  margin-top: 8px;
  line-height: 1.6;
}
</style>
<script setup lang="ts">
import { ref, computed } from 'vue'
import { fmtPct, fmtNum, pnlClass, fmtDate } from '@/utils/format'
import type { Run } from '@/api/types'
import GlassButton from '@/components/glass/GlassButton.vue'
import MetricGrid from './MetricGrid.vue'
import EquityChart from './EquityChart.vue'
import TradeList from './TradeList.vue'
import PositionList from './PositionList.vue'

const props = defineProps<{ run: Run }>()
const emit = defineEmits<{ (e: 'diagnose'): void }>()
const tab = ref<'trades' | 'positions'>('trades')

const benchLabel = computed(() => (props.run.params_snapshot?.benchmark === '000001.SH' ? '上证综指' : '沪深300'))
const metrics = computed(() => props.run.metrics || {})
const items = computed(() => [
  { label: '总收益', value: fmtPct(metrics.value.total_return), tone: pnlClass(metrics.value.total_return) as any },
  { label: '年化', value: fmtPct(metrics.value.annual_return), tone: pnlClass(metrics.value.annual_return) as any },
  { label: '最大回撤', value: fmtPct(metrics.value.max_drawdown), tone: 'down' as any },
  { label: '夏普', value: fmtNum(metrics.value.sharpe), tone: '' as any },
  { label: '超额', value: fmtPct(metrics.value.excess_return), tone: pnlClass(metrics.value.excess_return) as any },
  { label: '交易笔数', value: String(metrics.value.n_trades ?? '--'), tone: '' as any },
])
</script>

<template>
  <div class="sub rhead">
    v{{ run.version_ver }} · {{ fmtDate(run.start_dt) }} ~ {{ fmtDate(run.end_dt) }} · 基准{{ benchLabel }}
  </div>
  <MetricGrid :items="items" />
  <div class="gl card">
    <div class="spread" style="margin-bottom: 8px">
      <span class="h">净值曲线</span>
      <span class="sub">用时 {{ run.duration_sec }}s · {{ metrics.n_days }} 交易日</span>
    </div>
    <EquityChart :curve="run.curve" :bench-label="benchLabel" :height="220" />
  </div>
  <div class="tabs">
    <button :class="{ on: tab === 'trades' }" @click="tab = 'trades'">成交明细</button>
    <button :class="{ on: tab === 'positions' }" @click="tab = 'positions'">期末持仓</button>
  </div>
  <TradeList v-if="tab === 'trades'" :trades="run.trades" />
  <PositionList v-else :positions="run.positions" />
  <div class="row" style="gap: 7px">
    <GlassButton style="flex: 1" @click="emit('diagnose')">✦ 风险诊断</GlassButton>
  </div>
</template>

<style scoped>
.rhead {
  text-align: center;
  line-height: 1.6;
}
</style>
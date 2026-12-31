<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute } from 'vue-router'
import { shadowIntraday } from '@/api/shadow'
import { useUiStore } from '@/stores/ui'
import { fmtMoney, fmtPct, pnlClass } from '@/utils/format'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import VIcon from '@/components/glass/VIcon.vue'
import IntradayChart from '@/components/biz/IntradayChart.vue'
import PositionList from '@/components/biz/PositionList.vue'

const route = useRoute()
const ui = useUiStore()
const aid = computed(() => String(route.params.aid || ''))
const d = ref<any>(null)
const loading = ref(true)
const selStock = ref('')
let timer: any = null

const stockCodes = computed(() => Object.keys(d.value?.stocks || {}))
const stock = computed(() => d.value?.stocks?.[selStock.value])

async function load(silent = false) {
  if (!aid.value) return
  if (!silent) loading.value = true
  try {
    d.value = await shadowIntraday(aid.value)
    if (!selStock.value && stockCodes.value.length) selStock.value = stockCodes.value[0]
  } catch (e: any) {
    if (!silent) ui.toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}
onMounted(() => {
  load()
  timer = setInterval(() => {
    if (!document.hidden) load(true)
  }, 30000)
})
watch(aid, (v) => {
  if (v) load()
})
onBeforeUnmount(() => timer && clearInterval(timer))
</script>

<template>
  <div class="app-shell">
    <GlassNavBar title="盘中分时" :fallback="'/shadow/' + aid">
      <template #right>
        <button class="icbtn" aria-label="刷新" :disabled="loading" @click="load()">
          <span v-if="loading" class="spin"></span>
          <VIcon v-else name="refresh" :size="18" />
        </button>
      </template>
    </GlassNavBar>
    <div class="app-body has-tab">
      <div v-if="loading" class="gl card note load"><span class="spin"></span> 加载中…</div>
      <template v-else-if="d">
        <div class="spread">
          <span class="chip" :class="d.rt ? 'chip-up' : 'chip-acc'">{{ d.rt ? '● 实时' : '快照' }} · {{ d.quote_time || d.session }}</span>
          <span class="sub">每 30 秒刷新</span>
        </div>
        <div class="gl card">
          <div class="spread" style="margin-bottom: 8px">
            <span class="h">分时估值</span>
            <span class="pnl" :class="pnlClass(d.pnl_today)">
              {{ d.pnl_today != null ? fmtMoney(d.pnl_today) + ' · ' + fmtPct(d.pnl_today_pct) : '--' }}
            </span>
          </div>
          <IntradayChart :times="d.times || []" :equity-pct="d.equity_pct || []" :bench-pct="d.bench_pct || []" :height="220" />
        </div>

        <div class="h">实时持仓</div>
        <PositionList :positions="d.positions || []" />

        <template v-if="stockCodes.length">
          <div class="h" style="margin-top: 2px">个股分时</div>
          <div class="row stock-row">
            <span v-for="c in stockCodes" :key="c" class="chip tap" :class="{ 'chip-acc': c === selStock }" @click="selStock = c">
              {{ d.stocks[c].name || c }}
            </span>
          </div>
          <div v-if="stock" class="gl card">
            <IntradayChart :times="stock.times || []" :equity-pct="stock.pct || []" :show-b="false" :label-a="stock.name || selStock" :height="170" />
          </div>
        </template>
        <div class="note">收盘后显示最近交易日快照 · 估值按持仓逐分钟 forward-fill</div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.load {
  padding: 30px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
.pnl {
  font-size: 15px;
  font-weight: 800;
}
.stock-row {
  gap: 7px;
  overflow-x: auto;
  scrollbar-width: none;
  padding-bottom: 2px;
}
.stock-row::-webkit-scrollbar {
  display: none;
}
.stock-row .chip {
  flex: none;
}
</style>
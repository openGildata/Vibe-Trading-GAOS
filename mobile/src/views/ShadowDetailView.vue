<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { shadowDetail, runShadow, syncShadow, pauseShadow, deleteShadow } from '@/api/shadow'
import { useUiStore } from '@/stores/ui'
import { fmtMoney, fmtPct, pnlClass } from '@/utils/format'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import GlassDialog from '@/components/glass/GlassDialog.vue'
import VIcon from '@/components/glass/VIcon.vue'
import MetricGrid from '@/components/biz/MetricGrid.vue'
import EquityChart from '@/components/biz/EquityChart.vue'
import PositionList from '@/components/biz/PositionList.vue'
import TradeList from '@/components/biz/TradeList.vue'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const aid = computed(() => String(route.params.aid || ''))
const d = ref<any>(null)
const loading = ref(true)
const tab = ref<'positions' | 'trades'>('positions')
const moreOpen = ref(false)
const deleteOpen = ref(false)
const caveatOpen = ref(false)
const caveatText = ref('')
const running = ref(false)

const lag = computed(() => (d.value?.latest_ver || 0) - (d.value?.version_no || 0))
const retTotal = computed(() => {
  const eq = d.value?.equity ?? d.value?.cash
  return d.value?.base_cash ? (eq / d.value.base_cash - 1) * 100 : null
})
const items = computed(() => [
  { label: '总资产', value: fmtMoney(d.value?.equity ?? d.value?.cash), tone: '' as any },
  { label: '总收益', value: fmtPct(retTotal.value), tone: pnlClass(retTotal.value) as any },
  { label: '持仓市值', value: fmtMoney(d.value?.market_value), tone: '' as any },
  { label: '可用现金', value: fmtMoney(d.value?.cash), tone: '' as any },
])

async function load() {
  // 离开本路由时 watch 会带空 aid 触发：挡住，避免请求 /api/shadow/undefined 并弹错误 toast
  if (!aid.value) return
  loading.value = true
  try {
    d.value = await shadowDetail(aid.value)
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}
onMounted(load)
watch(aid, (v) => {
  if (v) load()
})

async function run() {
  running.value = true
  try {
    const r = await runShadow(aid.value)
    if (r?.caveats?.length) {
      caveatText.value = r.caveats.map((c: string, i: number) => `${i + 1}. ${c}`).join('\n')
      caveatOpen.value = true
    } else ui.toast('运行完成')
    await load()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    running.value = false
  }
}
async function sync() {
  try {
    const r = await syncShadow(aid.value)
    ui.toast(r.changed ? `已同步到 v${r.ver}` : '已是最新版本')
    moreOpen.value = false
    await load()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
async function togglePause() {
  try {
    await pauseShadow(aid.value, d.value?.status !== 'active')
    moreOpen.value = false
    await load()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
async function doDelete() {
  try {
    await deleteShadow(aid.value)
    ui.toast('影子账户已删除')
    router.push('/shadow')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
</script>

<template>
  <div class="app-shell">
    <GlassNavBar :title="d?.name || '影子盘详情'" fallback="/shadow">
      <template #right>
        <button class="icbtn" @click="moreOpen = true"><VIcon name="more" :size="18" /></button>
      </template>
    </GlassNavBar>
    <div class="app-body has-tab">
      <div v-if="loading" class="gl card note load"><span class="spin"></span> 加载中…</div>
      <template v-else-if="d">
        <div class="sub dhead">
          {{ d.strategy_name }} v{{ d.version_no }} · 初始 {{ fmtMoney(d.base_cash) }} · {{ d.status === 'active' ? '运行中' : '已暂停' }}
        </div>
        <div v-if="lag > 0" class="gl card spread lagcard">
          <span class="chip chip-warn">落后 {{ lag }} 版</span>
          <GlassButton sm @click="sync">同步到最新</GlassButton>
        </div>
        <MetricGrid :items="items" :cols="2" />
        <div class="gl card">
          <div class="spread" style="margin-bottom: 8px">
            <span class="h">净值曲线</span>
            <GlassButton sm @click="router.push('/shadow/' + aid + '/intraday')">盘中分时 ›</GlassButton>
          </div>
          <EquityChart :curve="d.curve || []" bench-label="基准" :height="200" />
        </div>
        <div class="tabs">
          <button :class="{ on: tab === 'positions' }" @click="tab = 'positions'">持仓</button>
          <button :class="{ on: tab === 'trades' }" @click="tab = 'trades'">成交流水</button>
        </div>
        <PositionList v-if="tab === 'positions'" :positions="d.positions || []" />
        <TradeList v-else :trades="d.trades || []" />
        <div class="row" style="gap: 8px">
          <GlassButton variant="pri" style="flex: 1.4" :disabled="running" @click="run">{{ running ? '运行中…' : '运行 / 补跑' }}</GlassButton>
          <GlassButton style="flex: 1" @click="moreOpen = true">更多操作</GlassButton>
        </div>
        <div class="note">暂停 / 同步 / 删除在「更多操作」里</div>
      </template>

      <GlassSheet v-model="moreOpen" title="账户操作">
        <div style="display: flex; flex-direction: column; gap: 8px">
          <GlassButton block @click="sync">同步到最新版本</GlassButton>
          <GlassButton block @click="togglePause">{{ d?.status === 'active' ? '暂停账户' : '恢复运行' }}</GlassButton>
          <GlassButton block @click="moreOpen = false; router.push('/shadow/' + aid + '/intraday')">查看盘中分时</GlassButton>
          <GlassButton block variant="danger" @click="moreOpen = false; deleteOpen = true">删除账户</GlassButton>
        </div>
      </GlassSheet>
      <GlassDialog v-model="deleteOpen" title="删除影子账户" danger confirm-text="删除"
        message="持仓、成交流水与净值曲线将一并清除，不可恢复。确定删除？" @confirm="doDelete" />
      <GlassDialog v-model="caveatOpen" title="运行提示" confirm-text="知道了" info-only :message="caveatText" />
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
.dhead {
  text-align: center;
  line-height: 1.6;
}
.lagcard {
  padding: 12px 15px;
}
</style>
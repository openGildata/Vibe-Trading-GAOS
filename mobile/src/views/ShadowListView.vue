<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useShadowStore } from '@/stores/shadow'
import { useStrategiesStore } from '@/stores/strategies'
import { useUiStore } from '@/stores/ui'
import { runShadow, syncShadow, createShadow } from '@/api/shadow'
import { fmtMoney, fmtPct, pnlClass } from '@/utils/format'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import GlassDialog from '@/components/glass/GlassDialog.vue'
import VIcon from '@/components/glass/VIcon.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'

const router = useRouter()
const store = useShadowStore()
const strategies = useStrategiesStore()
const ui = useUiStore()

const createOpen = ref(false)
const creating = ref(false)
const running = ref<Set<string>>(new Set())
const caveatOpen = ref(false)
const caveatText = ref('')
let timer: any = null

const totalEquity = computed(() => store.accounts.reduce((s, a) => s + (a.equity_rt ?? a.equity ?? a.cash ?? 0), 0))
const totalPnl = computed(() => store.accounts.reduce((s, a) => s + (a.pnl_today ?? 0), 0))

async function refresh() {
  await store.loadRealtime()
}
onMounted(() => {
  refresh()
  if (!strategies.list.length) strategies.load()
  timer = setInterval(() => {
    if (!document.hidden && running.value.size === 0) refresh()
  }, 30000)
})
onBeforeUnmount(() => timer && clearInterval(timer))

async function run(a: any) {
  if (running.value.has(a.id)) return
  running.value.add(a.id)
  try {
    const r = await runShadow(a.id)
    if (r?.caveats?.length) {
      caveatText.value = r.caveats.map((c: string, i: number) => `${i + 1}. ${c}`).join('\n')
      caveatOpen.value = true
    } else {
      ui.toast('运行完成')
    }
    await refresh()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    running.value.delete(a.id)
  }
}
async function sync(a: any) {
  try {
    const r = await syncShadow(a.id)
    ui.toast(r.changed ? `已同步到 v${r.ver}` : '已是最新版本')
    await refresh()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
async function submitCreate(p: any) {
  creating.value = true
  try {
    await createShadow(p)
    createOpen.value = false
    ui.toast('影子账户已创建')
    await refresh()
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    creating.value = false
  }
}
const lag = (a: any) => (a.latest_ver || 0) - (a.version_no || 0)
</script>

<template>
  <div class="app-shell">
    <GlassNavBar title="影子盘" :back="false" left>
      <template #right>
        <span v-if="store.time" class="chip chip-acc">盘中 {{ store.time.slice(11, 16) || store.time }}</span>
        <button class="icbtn" aria-label="刷新" :disabled="store.loading" @click="refresh">
          <span v-if="store.loading" class="spin"></span>
          <VIcon v-else name="refresh" :size="18" />
        </button>
      </template>
    </GlassNavBar>
    <div class="app-body has-tab">
      <div class="hero">
        <div class="sub hero-k">实时总资产 · {{ store.accounts.length }} 个账户</div>
        <div class="hero-v">{{ fmtMoney(totalEquity) }}</div>
        <div class="row hero-p">
          <span class="ink2">今日盈亏 <b :class="pnlClass(totalPnl)">{{ fmtMoney(totalPnl) }}</b></span>
        </div>
      </div>

      <div v-if="store.loading && !store.accounts.length" class="note load"><span class="spin"></span> 加载中…</div>
      <div v-else-if="!store.accounts.length" class="gl card empty">
        <div class="note">还没有影子账户</div>
        <GlassButton variant="pri" block @click="createOpen = true">加入影子盘</GlassButton>
      </div>

      <div v-for="a in store.accounts" :key="a.id" class="gl card acard">
        <div class="spread">
          <span class="h aname">{{ a.name }}</span>
          <span class="chip" :class="a.status === 'active' ? 'chip-up' : 'chip-warn'">{{ a.status === 'active' ? '运行中' : '已暂停' }}</span>
        </div>
        <div class="sub ameta">
          v{{ a.version_no }} · 持仓 {{ a.n_pos ?? a.positions?.length ?? 0 }} · 初始 {{ fmtMoney(a.base_cash) }}
        </div>
        <div class="spread">
          <div>
            <div class="sub">实时净值</div>
            <div class="av">{{ fmtMoney(a.equity_rt ?? a.equity ?? a.cash) }}</div>
          </div>
          <div style="text-align: right">
            <div class="sub">今日盈亏</div>
            <div class="av" :class="pnlClass(a.pnl_today_pct)">
              {{ a.pnl_today_pct != null ? fmtPct(a.pnl_today_pct) : '--' }}
            </div>
          </div>
        </div>
        <div class="divider" style="margin: 11px 0"></div>
        <div class="row" style="gap: 8px">
          <GlassButton sm variant="pri" style="flex: 1" :disabled="running.has(a.id)" @click="run(a)">
            {{ running.has(a.id) ? '运行中…' : '运行' }}
          </GlassButton>
          <GlassButton sm style="flex: 1" @click="router.push('/shadow/' + a.id)">详情</GlassButton>
          <GlassButton sm style="flex: 1" @click="router.push('/shadow/' + a.id + '/intraday')">分时</GlassButton>
        </div>
        <button v-if="lag(a) > 0" class="chip chip-warn tap lag-btn" @click="sync(a)">
          <VIcon name="sync" :size="13" /> 落后 {{ lag(a) }} 版 · 点击同步
        </button>
      </div>
      <div class="note">盘中每 30 秒自动刷新 · 右上角可手动刷新</div>
    </div>

    <button class="fab" aria-label="加入影子盘" @click="createOpen = true"><VIcon name="plus" :size="24" /></button>

    <GlassSheet v-model="createOpen" title="加入影子盘">
      <ShadowCreateSheet :strategies="strategies.list" :busy="creating" @submit="submitCreate" />
    </GlassSheet>
    <GlassDialog v-model="caveatOpen" title="运行提示" confirm-text="知道了" info-only :message="caveatText" />
  </div>
</template>

<style scoped>
.hero {
  border-radius: 22px;
  padding: 16px;
  background: var(--glass-bg-strong);
  border: 1px solid rgba(255, 255, 255, 0.92);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 1), 0 12px 28px rgba(28, 48, 90, 0.16), 0 0 0 1px rgba(27, 34, 48, 0.12);
}
.hero-k {
  color: var(--ink-2);
}
.hero-v {
  font-size: 28px;
  font-weight: 850;
  letter-spacing: 0.2px;
  margin: 5px 0 6px;
}
.hero-p {
  gap: 8px;
  font-size: 13px;
}
.load {
  padding: 22px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
.empty {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 22px 16px;
}
.acard {
  display: flex;
  flex-direction: column;
}
.aname {
  font-size: 15.5px;
  line-height: 1.4;
}
.ameta {
  margin: 5px 0 10px;
  line-height: 1.6;
}
.av {
  font-size: 17px;
  font-weight: 800;
  margin-top: 2px;
}
.lag-btn {
  align-self: flex-start;
  margin-top: 10px;
}
.fab {
  position: fixed;
  right: 16px;
  bottom: calc(var(--tabbar-h) + 26px + var(--safe-bottom));
  width: 54px;
  height: 54px;
  border-radius: 19px;
  color: var(--ink);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 25;
  background: var(--glass-bg-strong);
  border: 1px solid rgba(255, 255, 255, 0.95);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 1), 0 12px 26px rgba(28, 48, 90, 0.22), 0 0 0 1px rgba(27, 34, 48, 0.16);
  cursor: pointer;
  transition: transform 0.12s ease;
}
.fab:active {
  transform: scale(0.93);
}
</style>
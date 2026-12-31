<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useConversationStore } from '@/stores/conversation'
import { useStrategiesStore } from '@/stores/strategies'
import { useUiStore } from '@/stores/ui'
import { useConfigStore } from '@/stores/config'
import { strategyDetail, renameStrategy, pinStrategy } from '@/api/strategy'
import { createBacktest, getBacktest, startDiagnosis, getDiagnosis, type BacktestPayload } from '@/api/backtest'
import { createShadow } from '@/api/shadow'
import { poll } from '@/api/poll'
import { safeParse } from '@/utils/json'
import { fmtPct, pnlClass, fmtDate } from '@/utils/format'
import type { DiagnosisInfo, Run } from '@/api/types'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import GlassDialog from '@/components/glass/GlassDialog.vue'
import VIcon from '@/components/glass/VIcon.vue'
import VersionSwitcher from '@/components/biz/VersionSwitcher.vue'
import CodeView from '@/components/biz/CodeView.vue'
import BacktestForm from '@/components/biz/BacktestForm.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'
import RunReport from '@/components/biz/RunReport.vue'
import DiagReport from '@/components/biz/DiagReport.vue'

const route = useRoute()
const router = useRouter()
const conv = useConversationStore()
const strategies = useStrategiesStore()
const ui = useUiStore()
const cfg = useConfigStore()

const sid = computed(() => String(route.params.sid || ''))
const loading = ref(true)
const TABS = ['code', 'report', 'diag'] as const
type Tab = (typeof TABS)[number]
const tab = ref<Tab>('code')
const runs = ref<any[]>([])
const activeRid = ref('')
const activeRun = ref<Run | null>(null)
const runLoading = ref(false)
const diag = ref<DiagnosisInfo | null>(null)
const diagLoading = ref(false)
const diagStarting = ref(false)
const btOpen = ref(false)
const iterateOpen = ref(false)
const iterPrompt = ref('')
const shadowOpen = ref(false)
const shadowCreating = ref(false)
const moreOpen = ref(false)
const renameOpen = ref(false)
const newName = ref('')
const deleteOpen = ref(false)
// 轮询结果只认最新一次选择/提交，避免快速切换时旧结果覆盖新报告
let runSeq = 0
let diagSeq = 0
let stopped = false

function applyQueryTab() {
  const q = String(route.query.tab || '')
  if ((TABS as readonly string[]).includes(q)) tab.value = q as Tab
}

const isRunning = computed(() => ['pending', 'running'].includes(activeRun.value?.status || ''))
const isFailed = computed(() => ['failed', 'timeout'].includes(activeRun.value?.status || ''))
const shannonAvailable = computed(() => !!cfg.config?.shannon_available)

// 影子盘弹框的候选策略：preselect 指向当前策略 sid，但 store 缓存列表可能非空却缺当前策略
// （如刚生成、尚未刷新进列表），此时下拉没有匹配 option 会选不中。这里保证当前策略恒在候选里。
const shadowStrategies = computed(() => {
  const list = strategies.list
  if (list.some((s) => s.id === sid.value)) return list
  return [{ id: sid.value, name: conv.strategy?.name } as any, ...list]
})

async function load() {
  // 离开本路由时 params.sid 消失，watch 会带着空 sid 触发一次 load：必须挡住，否则请求 /api/strategies/undefined
  if (!sid.value) return
  loading.value = true
  try {
    await conv.openStrategy(sid.value)
    const d = await strategyDetail(sid.value)
    runs.value = d.runs || []
    newName.value = conv.strategy?.name || ''
    applyQueryTab()
    const qrid = String(route.query.run || '')
    const qrun = runs.value.find((r) => r.id === qrid)
    if (qrun) {
      // 深链指定回测时顶部版本同步到该回测的版本，保持单一切换器口径一致
      if (qrun.version_id !== conv.curVersionId) {
        conv.selectVersion(qrun.version_id).catch((e: any) => ui.toast(e.message, 'err'))
      }
      selectRun(qrun.id)
    } else {
      pickRunForVersion(conv.curVersionId)
    }
  } catch (e: any) {
    ui.toast(e.message, 'err')
    router.replace('/library')
  } finally {
    loading.value = false
  }
}
onMounted(load)
watch(sid, (v) => {
  if (v) load()
})
watch(
  () => route.query.run,
  (q) => {
    applyQueryTab()
    const rid = String(q || '')
    const r = runs.value.find((x) => x.id === rid)
    if (r && rid !== activeRid.value) {
      if (r.version_id !== conv.curVersionId) {
        conv.selectVersion(r.version_id).catch((e: any) => ui.toast(e.message, 'err'))
      }
      selectRun(rid)
    }
  },
)
onBeforeUnmount(() => {
  stopped = true
})

// 报告跟随顶部版本切换器：取该版本最新一次回测（runs 按创建时间倒序）
function pickRunForVersion(vid: string) {
  const r = runs.value.find((x) => x.version_id === vid)
  if (r) {
    selectRun(r.id)
  } else {
    activeRid.value = ''
    activeRun.value = null
    runLoading.value = false
  }
}

async function selectRun(rid: string) {
  activeRid.value = rid
  // 终态回测不可变：命中缓存立即出报告，切换无加载等待
  const hit = conv.cachedRun(rid)
  if (hit) {
    activeRun.value = hit
    runLoading.value = false
    return
  }
  activeRun.value = null
  const seq = ++runSeq
  runLoading.value = true
  try {
    let r = await getBacktest(rid)
    if (['pending', 'running'].includes(r.status)) {
      r = await poll(() => getBacktest(rid), (x) => ['done', 'failed', 'timeout'].includes(x.status), {
        interval: 3000,
        onUpdate: (x) => {
          if (seq === runSeq && !stopped) activeRun.value = x
        },
      })
    }
    if (seq === runSeq && !stopped) {
      activeRun.value = r
      conv.rememberRun(r)
    }
  } catch (e: any) {
    if (seq === runSeq && !stopped) ui.toast(e.message, 'err')
  } finally {
    if (seq === runSeq) runLoading.value = false
  }
}

async function onSelectVersion(vid: string) {
  // 报告切换与版本代码 fetch 并行，互不阻塞
  pickRunForVersion(vid)
  try {
    await conv.selectVersion(vid)
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}

// 诊断跟随当前选中回测（顶部版本切换器 → 该版本最新回测），与报告 tab 同一口径
watch(
  () => (activeRun.value?.status === 'done' ? activeRun.value.id : ''),
  (rid) => {
    diagSeq++
    diag.value = null
    diagLoading.value = false
    if (rid) loadDiagnosis(rid)
  },
)

async function loadDiagnosis(rid: string) {
  const seq = ++diagSeq
  diagLoading.value = true
  try {
    let d = await getDiagnosis(rid)
    if (d.status === 'running') {
      // 5s 轮询 + 5 分钟熔断，与 PC pollDiagnosis 一致
      d = await poll(() => getDiagnosis(rid), (x) => x.status !== 'running', {
        interval: 5000,
        max: 60,
        onUpdate: (x) => {
          if (seq === diagSeq && !stopped) diag.value = x
        },
      })
    }
    if (seq === diagSeq && !stopped) diag.value = d
  } catch (e: any) {
    if (seq === diagSeq && !stopped) ui.toast(String(e?.message || e), 'err')
  } finally {
    if (seq === diagSeq) diagLoading.value = false
  }
}

async function doDiagnose() {
  const rid = activeRid.value
  if (!rid || activeRun.value?.status !== 'done' || diagStarting.value) return
  diagStarting.value = true
  try {
    await startDiagnosis(rid)
    if (stopped) return
    diag.value = { status: 'running' }
    loadDiagnosis(rid)
  } catch (e: any) {
    if (!stopped) ui.toast(String(e?.message || e), 'err')
  } finally {
    diagStarting.value = false
  }
}

async function submitBacktest(p: BacktestPayload) {
  btOpen.value = false
  // 留在本页：立即切到报告 tab 显示运行中，轮询完成后原地出报告
  tab.value = 'report'
  const seq = ++runSeq
  activeRid.value = ''
  activeRun.value = {
    id: '',
    strategy_id: sid.value,
    version_id: p.version_id,
    status: 'running',
    start_dt: p.start,
    end_dt: p.end,
    init_cash: p.cash,
    version_ver: conv.curVersion?.ver,
    metrics: {},
    curve: [],
    trades: [],
    positions: [],
    params_snapshot: { benchmark: p.benchmark },
  } as Run
  try {
    const { run_id } = await createBacktest(p)
    if (seq !== runSeq || stopped) return
    activeRid.value = run_id
    const run = await poll(() => getBacktest(run_id), (r) => ['done', 'failed', 'timeout'].includes(r.status), {
      interval: 3000,
      onUpdate: (r) => {
        if (seq === runSeq && !stopped) activeRun.value = r
      },
    })
    if (seq !== runSeq || stopped) return
    activeRun.value = run
    conv.rememberRun(run)
    // 刷新记录列表失败不应把已成功的回测打成失败卡（如策略恰被删除）
    try {
      const d = await strategyDetail(sid.value)
      if (seq === runSeq && !stopped) runs.value = d.runs || []
    } catch {
      /* 保留报告本体 */
    }
  } catch (e: any) {
    if (seq !== runSeq || stopped) return
    activeRun.value = { ...(activeRun.value as Run), status: 'failed', error: String(e?.message || e) }
    ui.toast(String(e?.message || e), 'err')
  }
}

async function submitIterate() {
  const p = iterPrompt.value.trim()
  if (!p) return
  iterateOpen.value = false
  iterPrompt.value = ''
  // 不 await：立即跳聊天页看流式进度，await 会把跳转阻塞到任务结束（看起来像没反应）
  conv.iterate(p)
  router.push('/')
}
function doOptimize() {
  moreOpen.value = false
  conv.optimize(tab.value === 'report' && activeRid.value ? { run_id: activeRid.value } : {})
  router.push('/')
}
function doFix() {
  if (!activeRun.value) return
  conv.fixRun({ failedRun: activeRun.value } as any)
  router.push('/')
}
async function submitShadow(p: any) {
  shadowCreating.value = true
  try {
    await createShadow(p)
    shadowOpen.value = false
    ui.toast('影子账户已创建')
    router.push('/shadow')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    shadowCreating.value = false
  }
}
async function doRename() {
  try {
    await renameStrategy(sid.value, newName.value.trim())
    renameOpen.value = false
    await conv.refreshDetail()
    ui.toast('已重命名')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
async function togglePin() {
  try {
    await pinStrategy(sid.value, !conv.strategy?.pinned)
    await conv.refreshDetail()
    moreOpen.value = false
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
async function doDelete() {
  try {
    await strategies.remove(sid.value)
    ui.toast('策略已删除')
    router.push('/library')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
</script>

<template>
  <div class="app-shell">
    <GlassNavBar :title="conv.strategy?.name || '策略详情'" fallback="/library">
      <template #right>
        <button class="icbtn" @click="moreOpen = true"><VIcon name="more" :size="18" /></button>
      </template>
    </GlassNavBar>

    <div class="app-body">
      <template v-if="loading">
        <div class="skel skel-vers"></div>
        <div class="row" style="gap: 6px">
          <span class="skel skel-pill"></span>
          <span class="skel skel-pill" style="width: 96px"></span>
        </div>
        <div class="gl card skel-card">
          <span class="skel skel-line" style="width: 46%"></span>
          <span class="skel skel-line" style="width: 82%"></span>
          <span class="skel skel-line" style="width: 68%"></span>
          <span class="skel skel-line" style="width: 90%"></span>
          <span class="skel skel-line" style="width: 55%"></span>
          <span class="skel skel-line" style="width: 74%"></span>
        </div>
        <div class="note load-note"><span class="spin"></span> 加载策略…</div>
      </template>

      <template v-else>
      <VersionSwitcher :versions="conv.versions" :model-value="conv.curVersionId" @update:model-value="onSelectVersion" />
      <div class="tabs dtabs">
        <button :class="{ on: tab === 'code' }" @click="tab = 'code'">策略代码</button>
        <button :class="{ on: tab === 'report' }" @click="tab = 'report'">回测报告</button>
        <button :class="{ on: tab === 'diag' }" @click="tab = 'diag'">风险诊断</button>
      </div>

      <template v-if="tab === 'code'">
        <CodeView :code="conv.curCode" style="flex: 1 0 auto" />
      </template>

      <template v-else-if="tab === 'report'">
        <div v-if="runLoading && !activeRun" class="gl card note load"><span class="spin"></span> 加载中…</div>
        <RunReport v-else-if="activeRun && activeRun.status === 'done'" :run="activeRun" @diagnose="tab = 'diag'" />
        <div v-else-if="activeRun && isRunning" class="gl card runcard">
          <div class="row" style="gap: 8px">
            <span class="spin"></span>
            <span class="h">回测运行中…</span>
          </div>
          <div class="sub" style="margin-top: 6px">
            v{{ activeRun.version_ver }} · {{ fmtDate(activeRun.start_dt) }} ~ {{ fmtDate(activeRun.end_dt) }}
          </div>
          <div class="note" style="text-align: left; margin-top: 8px">首次需从聚源取数，约 10-30 秒，完成后此处自动展示报告</div>
        </div>
        <div v-else-if="activeRun && isFailed" class="gl card" style="text-align: center; padding: 24px">
          <div class="h up" style="margin-bottom: 8px">回测{{ activeRun.status === 'timeout' ? '超时' : '失败' }}</div>
          <div class="sub" style="text-align: left; white-space: pre-wrap; line-height: 1.6">{{ String(activeRun.error || activeRun.status).split('\n')[0] }}</div>
        </div>
        <div v-else class="gl card note" style="padding: 22px">
          该版本还没有回测记录
          <GlassButton variant="pri" block style="margin-top: 12px" @click="btOpen = true">运行回测</GlassButton>
        </div>
      </template>

      <template v-else-if="tab === 'diag'">
        <div v-if="runLoading && !activeRun" class="gl card note load"><span class="spin"></span> 加载中…</div>
        <DiagReport v-else :run="activeRun" :diag="diag" :loading="diagLoading" :shannon-available="shannonAvailable" />
      </template>

      </template>
    </div>

    <div v-if="!loading" class="dock">
      <div v-if="tab === 'code'" class="row" style="gap: 7px">
        <GlassButton sm variant="pri" style="flex: 1.3" @click="btOpen = true">运行回测</GlassButton>
        <GlassButton sm style="flex: 1" @click="iterateOpen = true">迭代</GlassButton>
        <GlassButton sm style="flex: 1" @click="doOptimize">寻优</GlassButton>
        <GlassButton sm style="flex: 1.3" @click="shadowOpen = true">加入影子盘</GlassButton>
      </div>
      <template v-else-if="tab === 'report'">
        <div v-if="activeRun && activeRun.status === 'done'" class="row" style="gap: 7px">
          <GlassButton sm style="flex: 1" @click="btOpen = true">新回测</GlassButton>
          <GlassButton sm variant="pri" style="flex: 1.2" @click="doOptimize">参数寻优</GlassButton>
          <GlassButton sm style="flex: 1.2" @click="shadowOpen = true">加入影子盘</GlassButton>
        </div>
        <div v-else-if="activeRun && isFailed" class="row" style="gap: 7px">
          <GlassButton sm style="flex: 1" @click="btOpen = true">新回测</GlassButton>
          <GlassButton sm variant="pri" style="flex: 1.6" @click="doFix">🛠 AI 修复重跑</GlassButton>
        </div>
        <GlassButton v-else-if="activeRun && isRunning" block disabled>回测运行中…</GlassButton>
        <GlassButton v-else variant="pri" block @click="btOpen = true">运行回测</GlassButton>
      </template>
      <template v-else-if="tab === 'diag'">
        <template v-if="activeRun && activeRun.status === 'done'">
          <div v-if="diag && diag.status === 'done'" class="row" style="gap: 7px">
            <GlassButton sm style="flex: 1" @click="btOpen = true">新回测</GlassButton>
            <GlassButton sm variant="pri" style="flex: 1.2" :disabled="diagStarting" @click="doDiagnose">
              {{ diagStarting ? '启动中…' : '⟳ 重新诊断' }}
            </GlassButton>
            <GlassButton sm style="flex: 1.2" @click="shadowOpen = true">加入影子盘</GlassButton>
          </div>
          <GlassButton v-else-if="diag && diag.status === 'running'" block disabled>诊断中…</GlassButton>
          <div v-else-if="diag && diag.status === 'failed'" class="row" style="gap: 7px">
            <GlassButton sm style="flex: 1" @click="btOpen = true">新回测</GlassButton>
            <GlassButton sm variant="pri" style="flex: 1.6" :disabled="diagStarting" @click="doDiagnose">
              {{ diagStarting ? '启动中…' : '重试诊断' }}
            </GlassButton>
          </div>
          <GlassButton v-else-if="!activeRun.positions?.length" block disabled>期末空仓，暂无法诊断</GlassButton>
          <GlassButton v-else-if="!shannonAvailable" block disabled>诊断服务未开通</GlassButton>
          <GlassButton v-else variant="pri" block :disabled="diagStarting || diagLoading" @click="doDiagnose">
            {{ diagStarting ? '启动中…' : '🛡 开始风险诊断' }}
          </GlassButton>
        </template>
        <GlassButton v-else variant="pri" block @click="btOpen = true">运行回测</GlassButton>
      </template>
    </div>

    <GlassSheet v-model="btOpen" title="运行回测">
      <BacktestForm :version-id="conv.curVersionId" @submit="submitBacktest" />
    </GlassSheet>

    <GlassSheet v-model="iterateOpen" title="对话式迭代">
      <div style="display: flex; flex-direction: column; gap: 12px">
        <div class="sub">在现有 v{{ conv.latestVer }} 基础上按新指令修改，保存为新版本（旧版本保留）。</div>
        <textarea class="input" v-model="iterPrompt" rows="3" placeholder="例如：把短均线改成 10 日，再加 8% 止损"></textarea>
        <GlassButton variant="pri" block @click="submitIterate">生成新版本</GlassButton>
      </div>
    </GlassSheet>

    <GlassSheet v-model="shadowOpen" title="加入影子盘">
      <ShadowCreateSheet :strategies="shadowStrategies" :preselect="sid" :busy="shadowCreating" @submit="submitShadow" />
    </GlassSheet>

    <GlassSheet v-model="moreOpen" title="策略操作">
      <div style="display: flex; flex-direction: column; gap: 8px">
        <GlassButton block @click="moreOpen = false; router.push('/')">在对话中打开</GlassButton>
        <GlassButton block @click="moreOpen = false; renameOpen = true">重命名</GlassButton>
        <GlassButton block @click="togglePin">{{ conv.strategy?.pinned ? '取消置顶' : '置顶' }}</GlassButton>
        <GlassButton block variant="danger" @click="moreOpen = false; deleteOpen = true">删除策略</GlassButton>
      </div>
    </GlassSheet>

    <GlassSheet v-model="renameOpen" title="重命名">
      <div style="display: flex; flex-direction: column; gap: 12px">
        <input class="input" v-model="newName" maxlength="60" />
        <GlassButton variant="pri" block @click="doRename">保存</GlassButton>
      </div>
    </GlassSheet>

    <GlassDialog v-model="deleteOpen" title="删除策略" danger confirm-text="删除"
      message="将级联删除该策略的版本、回测记录、影子账户与诊断报告，不可恢复。确定删除？" @confirm="doDelete" />
  </div>
</template>

<style scoped>
/* 三个页签等分收窄：375px 宽下不换行也不横滚（横滚会把字形切半） */
.tabs.dtabs > button {
  flex: 1 1 0;
  min-width: 0;
  padding: 8px 4px;
  font-size: 13px;
  white-space: nowrap;
}
/* 320px 小屏：三个页签在 13px 下收紧字号与间距，避免溢出胶囊 */
@media (max-width: 360px) {
  .tabs.dtabs {
    gap: 4px;
  }
  .tabs.dtabs > button {
    font-size: 12px;
    padding: 8px 2px;
  }
  /* 底栏按钮（加入影子盘等）在 320px 会折行，收紧内边距保单行 */
  .dock .btn-sm {
    padding: 0 6px;
  }
}
.dock {
  flex: none;
  /* 主导航常驻后底栏需让出 tabbar 高度，悬浮在其上方 */
  margin-bottom: calc(var(--tabbar-h) + 20px + var(--safe-bottom));
  padding: 10px 14px calc(10px + var(--safe-bottom));
  background: var(--glass-bg-strong);
  border-top: 1px solid rgba(255, 255, 255, 0.7);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.9), 0 -8px 24px rgba(28, 48, 90, 0.12);
  position: relative;
  z-index: 15;
}
.load {
  padding: 30px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
.runcard {
  padding: 18px;
}
/* 进入详情时的骨架屏：玻璃底 + 扫光，加载完成前不闪空态文案 */
.skel {
  position: relative;
  overflow: hidden;
  background: rgba(255, 255, 255, 0.5);
  border: 1px solid rgba(255, 255, 255, 0.65);
  border-radius: 10px;
}
.skel::after {
  content: '';
  position: absolute;
  inset: 0;
  transform: translateX(-100%);
  background: linear-gradient(100deg, transparent 20%, rgba(255, 255, 255, 0.8) 50%, transparent 80%);
  animation: skel-sweep 1.2s ease-in-out infinite;
}
@keyframes skel-sweep {
  to {
    transform: translateX(100%);
  }
}
@media (prefers-reduced-motion: reduce) {
  .skel::after {
    animation: none;
  }
}
.skel-vers {
  height: 74px;
  border-radius: 18px;
}
.skel-pill {
  width: 72px;
  height: 26px;
  border-radius: 999px;
}
.skel-card {
  flex: none;
  min-height: 340px;
  display: flex;
  flex-direction: column;
  gap: 11px;
  padding: 16px;
}
.skel-line {
  height: 12px;
}
.load-note {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
</style>
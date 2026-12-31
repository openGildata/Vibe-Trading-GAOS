<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useStrategiesStore } from '@/stores/strategies'
import { useConversationStore } from '@/stores/conversation'
import { useUiStore } from '@/stores/ui'
import { createShadow } from '@/api/shadow'
import { safeParse } from '@/utils/json'
import { fmtDate, pnlClass } from '@/utils/format'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import GlassDialog from '@/components/glass/GlassDialog.vue'
import VIcon from '@/components/glass/VIcon.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'

const router = useRouter()
const store = useStrategiesStore()
const conv = useConversationStore()
const ui = useUiStore()
const q = ref('')
const onlyPinned = ref(false)
const shadowOpen = ref(false)
const shadowSid = ref('')
const creating = ref(false)
const deleteOpen = ref(false)
const deleteSid = ref('')

const filtered = computed(() => {
  let list = store.list
  if (onlyPinned.value) list = list.filter((s) => s.pinned)
  const kw = q.value.trim().toLowerCase()
  if (kw) list = list.filter((s) => (s.name + ' ' + (s.description || '')).toLowerCase().includes(kw))
  return list
})

function metrics(s: any): Record<string, any> {
  return safeParse<any>(s.last_metrics, null) || {}
}
// 与 PC 版策略卡一致：总收益字段、符号+原值（后端已 round 两位），不补零
function pcPct(v: any): string {
  if (v == null || !isFinite(Number(v))) return '--'
  return `${Number(v) > 0 ? '+' : ''}${v}%`
}

async function openChat(sid: string) {
  try {
    await conv.openStrategy(sid)
    router.push('/')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}
function openShadow(sid: string) {
  shadowSid.value = sid
  shadowOpen.value = true
}
async function submitShadow(p: any) {
  creating.value = true
  try {
    await createShadow(p)
    shadowOpen.value = false
    ui.toast('影子账户已创建')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    creating.value = false
  }
}
function askDelete(s: any) {
  deleteSid.value = s.id
  deleteOpen.value = true
}
async function doDelete() {
  try {
    await store.remove(deleteSid.value)
    ui.toast('策略已删除')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  }
}

onMounted(() => store.load())
</script>

<template>
  <div class="app-shell">
    <GlassNavBar title="策略库" :back="false" left>
      <template #right>
        <button class="icbtn act" title="新建策略" @click="conv.reset(); router.push('/')"><VIcon name="plus" :size="18" /></button>
      </template>
    </GlassNavBar>
    <div class="app-body has-tab">
      <input class="input search" v-model="q" placeholder="搜索策略名称 / 描述" />
      <div class="row" style="gap: 7px">
        <span class="chip tap" :class="{ 'chip-acc': !onlyPinned }" @click="onlyPinned = false">全部 {{ store.list.length }}</span>
        <span class="chip tap" :class="{ 'chip-acc': onlyPinned }" @click="onlyPinned = true">已置顶</span>
      </div>

      <div v-if="store.loading" class="note load"><span class="spin"></span> 加载中…</div>
      <div v-else-if="!filtered.length" class="gl card empty">
        <div class="note">{{ q || onlyPinned ? '没有匹配的策略' : '还没有策略' }}</div>
        <GlassButton variant="pri" block @click="conv.reset(); router.push('/')">生成第一个策略</GlassButton>
      </div>

      <div v-for="s in filtered" :key="s.id" class="gl card tap scard" :class="{ pinned: s.pinned }" @click="router.push('/strategy/' + s.id)">
        <div class="nhead">
          <span class="nname">
            <VIcon v-if="s.pinned" class="pin" name="pin" :size="12" />
            <span class="txt">{{ s.name }}</span>
          </span>
          <span class="nstats">
            <span class="nstat">
              <span class="v" :class="metrics(s).total_return != null ? pnlClass(metrics(s).total_return) : 'flat'">{{ pcPct(metrics(s).total_return) }}</span>
              <span class="k">总收益</span>
            </span>
            <span class="nstat">
              <span class="v" :class="metrics(s).max_drawdown != null ? 'down' : 'flat'">{{ pcPct(metrics(s).max_drawdown) }}</span>
              <span class="k">最大回撤</span>
            </span>
          </span>
        </div>
        <div class="nmeta">
          {{ s.n_versions }} 个版本<span class="dot"></span>{{ s.n_runs }} 次回测<span class="dot"></span>{{ fmtDate(s.created_at) }} 创建
        </div>
        <div class="nacts">
          <GlassButton sm variant="pri" style="flex: 1.25" @click.stop="openChat(s.id)">对话迭代</GlassButton>
          <GlassButton sm style="flex: 1" @click.stop="openShadow(s.id)">加入影子盘</GlassButton>
          <button class="icbtn del" title="删除策略" @click.stop="askDelete(s)"><VIcon name="trash" :size="16" /></button>
        </div>
      </div>
    </div>

    <GlassSheet v-model="shadowOpen" title="加入影子盘">
      <ShadowCreateSheet :strategies="store.list" :preselect="shadowSid" :busy="creating" @submit="submitShadow" />
    </GlassSheet>

    <GlassDialog v-model="deleteOpen" title="删除策略" danger confirm-text="删除"
      message="将级联删除该策略的版本、回测记录、影子账户与诊断报告，不可恢复。确定删除？" @confirm="doDelete" />
  </div>
</template>

<style scoped>
.search {
  height: 44px;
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
.scard {
  display: flex;
  flex-direction: column;
  gap: 9px;
  overflow: hidden;
}
.scard.pinned::before {
  content: '';
  position: absolute;
  left: 0;
  top: 14px;
  bottom: 14px;
  width: 3px;
  border-radius: 3px;
  background: linear-gradient(180deg, #e7c069, var(--brand));
}
.nhead {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.nname {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 15.5px;
  font-weight: 800;
  line-height: 1.4;
}
.nname .pin {
  color: var(--brand);
  flex: none;
}
.nname .txt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.nstats {
  display: flex;
  gap: 14px;
  flex: none;
}
.nstat {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
}
.nstat .v {
  font-size: 19px;
  font-weight: 850;
  letter-spacing: -0.2px;
  line-height: 1.15;
}
.nstat .k {
  font-size: 10.5px;
  color: var(--muted);
  margin-top: 2px;
}
.flat {
  color: var(--muted);
}
.nmeta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
}
.nmeta .dot {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: rgba(120, 140, 180, 0.45);
}
.nacts {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 2px;
}
.nacts :deep(.btn) {
  white-space: nowrap;
  padding: 0 12px;
}
.del {
  flex: none;
  width: 38px;
  height: 38px;
  color: var(--up);
}
</style>
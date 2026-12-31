<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useConversationStore } from '@/stores/conversation'
import { useStrategiesStore } from '@/stores/strategies'
import { useUiStore } from '@/stores/ui'
import { createShadow } from '@/api/shadow'
import { growTextarea } from '@/utils/dom'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import VIcon from '@/components/glass/VIcon.vue'
import ChatMessage from '@/components/biz/ChatMessage.vue'
import BacktestForm from '@/components/biz/BacktestForm.vue'
import ShadowCreateSheet from '@/components/biz/ShadowCreateSheet.vue'
import type { ChatMsg } from '@/stores/conversation'
import aiAvatar from '@/assets/ai-avatar.png'
import logoUrl from '@/assets/logo-juyuan-mark.png'

const router = useRouter()
const auth = useAuthStore()
const conv = useConversationStore()
const strategies = useStrategiesStore()
const ui = useUiStore()

const prompt = ref('')
const scrollEl = ref<HTMLElement>()
const inputEl = ref<HTMLTextAreaElement>()
const btOpen = ref(false)
const shadowOpen = ref(false)
const shadowCreating = ref(false)
const shadowSid = ref('')

// 影子盘弹框候选策略：preselect 指向当前策略，但 store 缓存列表可能非空却缺当前策略
// （如刚生成、尚未刷新进列表），下拉没有匹配 option 会选不中。保证当前策略恒在候选里。
const shadowStrategies = computed(() => {
  const list = strategies.list
  const cur = conv.strategy
  if (cur && !list.some((s) => s.id === cur.id)) {
    return [{ id: cur.id, name: cur.name } as any, ...list]
  }
  return list
})

// 与 PC 版欢迎页四张推荐卡片一致（标签/名称/说明/完整 prompt）
const examples = [
  {
    tag: '板块轮动',
    name: '十大板块动量轮动',
    desc: 'AI 按行业筛龙头组池，每10日轮动最强2板块',
    prompt:
      '板块轮动策略：先用智能选股工具按银行、白酒、电池、算力硬件、光伏、电力、有色金属、证券、家电、医药十个行业各筛出1只大市值非ST龙头，组成10只候选池（不要写死具体股票，用工具实时筛选）；每10个交易日按近20日涨幅选出最强的2只各45%仓位，跌出前2的卖出，回测2025年全年',
  },
  {
    tag: 'MACD金叉',
    name: 'MACD 12/26/9 单标的',
    desc: 'AI 筛算力高市值龙头，金叉买入死叉清仓',
    prompt:
      'MACD金叉单标的策略：先用智能选股工具按「AI算力/光模块方向、总市值最大、非ST、上市超1年」筛出1只龙头作为标的（不要写死具体股票）；MACD参数12/26/9，DIF上穿DEA时全仓买入，DIF下穿DEA时清仓，回测2025年全年',
  },
  {
    tag: '布林带',
    name: '布林带突破单标的',
    desc: 'AI 筛高流动性龙头，上轨入场回踩中轨离场',
    prompt:
      '布林带突破单标的策略：先用智能选股工具按「日成交额最大、非ST、上市超1年」筛出1只高流动性龙头作为标的（不要写死具体股票）；收盘价突破20日布林上轨（2倍标准差）买入，跌回中轨卖出，回测2025年全年',
  },
  {
    tag: '组合轮动',
    name: '科技十强动量轮动',
    desc: 'AI 筛科技龙头组池，每5日轮动最强3只',
    prompt:
      '科技动量轮动策略：先用选股工具筛出10只科技龙头（大市值、非ST，可从沪深300信息技术与半导体类成分中取）组成候选池（不要写死具体股票）；每5个交易日按近20日涨幅排序，持有最强的3只各30%仓位，跌出前3的卖出，若最强3只动量均为负则空仓，回测2025年全年',
  },
]

const title = computed(() => conv.strategy?.name || 'AI策略')

function scrollBottom() {
  nextTick(() => {
    if (scrollEl.value) scrollEl.value.scrollTop = scrollEl.value.scrollHeight
  })
}
watch(() => conv.messages.length, scrollBottom)
watch(() => conv.messages[conv.messages.length - 1]?.steps?.length, scrollBottom)

async function send() {
  const p = prompt.value.trim()
  if (!p) return
  if (conv.busy) return ui.toast('AI 正在处理，请稍候…', 'err')
  prompt.value = ''
  autoGrow()
  if (conv.sid) await conv.iterate(p)
  else await conv.generate(p)
}

function autoGrow() {
  nextTick(() => {
    if (inputEl.value) growTextarea(inputEl.value)
  })
}

function fill(t: string) {
  prompt.value = t
  autoGrow()
  inputEl.value?.focus()
}

function newChat() {
  conv.reset()
}

function onFix(m: ChatMsg) {
  conv.fixRun(m)
}

function openShadow(run: any) {
  shadowSid.value = run?.strategy_id || conv.sid
  shadowOpen.value = true
}

async function submitShadow(p: any) {
  shadowCreating.value = true
  try {
    await createShadow(p)
    shadowOpen.value = false
    ui.toast('影子账户已创建')
    strategies.load()
    router.push('/shadow')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    shadowCreating.value = false
  }
}

async function submitBacktest(p: any) {
  btOpen.value = false
  await conv.runBacktest(p)
}

onMounted(() => {
  if (!strategies.list.length) strategies.load()
  // 路由无 keep-alive，每次进入都重挂载；不滚到底就会停在历史顶部看不到最新消息
  scrollBottom()
})
</script>

<template>
  <div class="chat-page">
    <GlassNavBar :title="title" :back="false" left>
      <template #right>
        <button class="icbtn" title="策略库" @click="router.push('/library')"><VIcon name="library" :size="18" /></button>
        <button class="icbtn act" title="新对话" @click="newChat"><VIcon name="plus" :size="18" /></button>
      </template>
    </GlassNavBar>

    <div class="chat-scroll" ref="scrollEl">
      <div v-if="!conv.messages.length" class="welcome">
        <div class="welcome-head">
          <div class="avatar-wrap">
            <span class="halo"></span>
            <img class="welcome-avatar" :src="aiAvatar" alt="AI 助手" />
          </div>
          <div class="wt">想从哪儿开始？</div>
          <div class="wp">一句话描述策略想法，AI 生成代码并自动校验，选一张卡片或直接在下方输入</div>
        </div>
        <div class="example-grid">
          <button v-for="(e, i) in examples" :key="i" class="gl card example" @click="fill(e.prompt)">
            <span class="chip chip-gold ex-tag">{{ e.tag }}</span>
            <span class="ex-name">{{ e.name }}</span>
            <span class="ex-desc">{{ e.desc }}</span>
          </button>
        </div>
      </div>

      <ChatMessage v-for="m in conv.messages" :key="m.id" :msg="m" @fix="onFix" @add-shadow="openShadow" @backtest="btOpen = true" />
    </div>

    <div class="chat-input">
      <div v-if="!conv.messages.length" class="gl mcp-banner">
        <div class="mcp-line"></div>
        <div class="mcp-mark"><img :src="logoUrl" alt="聚源" /></div>
        <div class="mcp-main">
          <div class="mcp-word">聚源 MCP<span class="mcp-pro">PRO DATA</span></div>
          <div class="mcp-sub">行情 · 估值 · 财务 · 智能选股 · 全链路实时</div>
        </div>
        <div class="mcp-live"><span class="mcp-dot"></span>实时</div>
      </div>
      <div v-if="!conv.messages.length && auth.user && !auth.user.has_mcp_token" class="gl key-notice" @click="router.push('/mine')">
        <span class="kn-ico">!</span>
        <span class="kn-txt">尚未配置<b>数据源</b>密钥，取数前请先配置个人密钥（额度独立、更稳定）。<br /><em class="kn-gift">新用户可在聚源个人中心注册并申请 MCP 密钥</em></span>
        <span class="kn-go">去配置 ›</span>
      </div>
      <div v-if="conv.sid" class="row act-row">
        <GlassButton sm variant="pri" @click="btOpen = true">运行回测</GlassButton>
        <GlassButton sm @click="conv.optimize()">寻优</GlassButton>
        <GlassButton sm @click="router.push('/strategy/' + conv.sid)">代码详情</GlassButton>
      </div>
      <div class="row input-row">
        <textarea
          class="input"
          ref="inputEl"
          v-model="prompt"
          rows="1"
          placeholder="描述你的策略想法…"
          @input="autoGrow"
          @keydown.enter.exact.prevent="send"
        ></textarea>
        <button class="icbtn act send-btn" :disabled="conv.busy || !prompt.trim()" aria-label="发送" @click="send">
          <span v-if="conv.busy" class="spin"></span>
          <VIcon v-else name="send" :size="20" />
        </button>
      </div>
    </div>

    <GlassSheet v-model="btOpen" title="运行回测">
      <BacktestForm :version-id="conv.curVersionId" @submit="submitBacktest" />
    </GlassSheet>

    <GlassSheet v-model="shadowOpen" title="加入影子盘">
      <ShadowCreateSheet :strategies="shadowStrategies" :preselect="shadowSid" :busy="shadowCreating" @submit="submitShadow" />
    </GlassSheet>
  </div>
</template>

<style scoped>
.chat-page {
  height: 100%;
  display: flex;
  flex-direction: column;
  position: relative;
  z-index: 1;
}
.chat-scroll {
  flex: 1;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.chat-input {
  flex: none;
  padding: 10px 14px calc(var(--tabbar-h) + 22px + var(--safe-bottom));
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.act-row {
  gap: 7px;
  flex-wrap: wrap;
}
.input-row {
  gap: 9px;
  align-items: flex-end;
}
.send-btn {
  width: 46px;
  height: 46px;
}
.welcome {
  display: flex;
  flex-direction: column;
  gap: 15px;
}
.welcome > * {
  animation: vq-rise 0.5s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.welcome > *:nth-child(2) {
  animation-delay: 0.07s;
}
.welcome > *:nth-child(3) {
  animation-delay: 0.14s;
}
.welcome-head {
  text-align: center;
  padding: 6px 6px 0;
}
.avatar-wrap {
  position: relative;
  /* flex 居中：避免 img 的 margin-top 与外框 margin 折叠导致头像贴顶穿框 */
  display: flex;
  align-items: center;
  justify-content: center;
  width: 132px;
  height: 132px;
  margin: 0 auto 16px;
  /* 浮动加在外框整体上：头像与玻璃框同步位移，动画不会穿出框 */
  animation: vq-float 6s ease-in-out infinite;
}
.avatar-wrap::after {
  content: '';
  position: absolute;
  inset: 2px;
  border-radius: 38px;
  pointer-events: none;
  border: 1px solid rgba(255, 255, 255, 0.85);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.95), 0 12px 32px rgba(28, 48, 90, 0.2);
}
.halo {
  position: absolute;
  inset: -9px;
  border-radius: 50%;
  background: conic-gradient(
    from 0deg,
    rgba(200, 145, 47, 0.6),
    rgba(120, 170, 255, 0.55),
    rgba(140, 228, 196, 0.55),
    rgba(198, 178, 255, 0.55),
    rgba(200, 145, 47, 0.6)
  );
  filter: blur(13px);
  opacity: 0.6;
  animation: vq-spin 9s linear infinite;
}
.welcome-avatar {
  position: relative;
  margin: 0;
}
.wt {
  font-size: 24px;
  font-weight: 850;
  letter-spacing: 0.3px;
}
.wp {
  font-size: 13px;
  color: var(--ink-2);
  line-height: 1.65;
  margin-top: 8px;
}
.example-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.example {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  text-align: left;
  padding: 13px;
  cursor: pointer;
  font-family: inherit;
  transition: transform 0.12s ease, box-shadow 0.16s ease;
}
.example:active {
  transform: scale(0.975);
}
.ex-tag {
  font-size: 11px;
  padding: 3px 9px;
}
.ex-name {
  font-size: 13.5px;
  font-weight: 750;
  color: var(--ink);
  line-height: 1.4;
}
.ex-desc {
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.55;
}
/* 聚源 MCP 墨金横幅：欢迎态输入框上方的数据源徽标，发送后隐藏；金仅装饰 */
.mcp-banner {
  border-radius: 16px;
  padding: 8px 12px;
  display: flex;
  align-items: center;
  gap: 9px;
  overflow: hidden;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.9), 0 0 0 1px rgba(200, 145, 47, 0.26),
    0 10px 26px rgba(200, 145, 47, 0.16);
}
.mcp-line {
  position: absolute;
  top: 0;
  left: 8%;
  right: 8%;
  height: 2px;
  border-radius: 2px;
  background: linear-gradient(90deg, transparent, #c8912f 30%, #f0d492 50%, #c8912f 70%, transparent);
}
.mcp-mark {
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--glass-bg-strong);
  border: 1px solid rgba(200, 145, 47, 0.45);
  box-shadow: inset 0 1px 0 #fff, 0 4px 12px rgba(200, 145, 47, 0.25);
}
.mcp-mark img {
  width: 22px;
  height: 22px;
}
.mcp-main {
  flex: 1;
  min-width: 0;
}
.mcp-word {
  font-size: 14px;
  font-weight: 850;
  color: var(--ink);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  row-gap: 2px;
}
.mcp-pro {
  font-size: 8px;
  letter-spacing: 1.4px;
  font-weight: 700;
  color: #9a6c1c;
  background: rgba(200, 145, 47, 0.16);
  border: 1px solid rgba(200, 145, 47, 0.35);
  padding: 1px 6px;
  border-radius: 999px;
}
.mcp-sub {
  font-size: 10.5px;
  color: var(--ink-2);
  margin-top: 2px;
}
.mcp-live {
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  font-weight: 700;
  color: #9a6c1c;
}
.mcp-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--brand);
  animation: mcp-pulse 2s ease-out infinite;
}
@keyframes mcp-pulse {
  0% {
    box-shadow: 0 0 0 0 rgba(200, 145, 47, 0.45);
  }
  100% {
    box-shadow: 0 0 0 9px rgba(200, 145, 47, 0);
  }
}
@media (prefers-reduced-motion: reduce) {
  .mcp-dot {
    animation: none;
  }
}

.key-notice {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 12px;
  margin-bottom: 8px;
  border: 1px solid rgba(27, 34, 48, 0.28);
  border-radius: 14px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-2);
  cursor: pointer;
}
.kn-ico {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #1b2230;
  color: #fff;
  font-weight: 700;
  font-size: 12px;
  line-height: 18px;
  text-align: center;
}
.kn-txt {
  flex: 1;
}
.kn-gift {
  font-style: normal;
  font-weight: 600;
  color: var(--ink-1, #1b2230);
}
.kn-go {
  flex: none;
  color: #1b2230;
  font-weight: 600;
}
</style>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import GlassSheet from '@/components/glass/GlassSheet.vue'
import VIcon from '@/components/glass/VIcon.vue'

const router = useRouter()
const auth = useAuthStore()
const helpOpen = ref(false)
const adminOpen = ref(false)
const mcpOpen = ref(false)
const mcpInput = ref('')
const mcpSaving = ref(false)
const mcpMasked = ref('')
const MCP_CENTER = 'https://www.gildata.com'
const hasMcpKey = computed(() => !!auth.user?.has_mcp_token)

function openMcpKey() {
  mcpInput.value = ''
  mcpOpen.value = true
}

async function saveMcpKey(clear = false) {
  const tok = clear ? '' : mcpInput.value.trim()
  if (!clear && !tok) return
  mcpSaving.value = true
  try {
    const st = await auth.setMcpToken(tok)
    mcpMasked.value = st.has_mcp_token ? st.masked : ''
    mcpInput.value = ''
    mcpOpen.value = false
  } catch {
    /* 错误文案由 client 拦截器统一抛出，这里保持弹窗让用户重试 */
  } finally {
    mcpSaving.value = false
  }
}

const initial = computed(() => (auth.user?.person_name || '用')[0])
const maskedPhone = computed(() => {
  const p = auth.user?.phone || ''
  return p.length >= 7 ? p.slice(0, 3) + '****' + p.slice(-4) : p
})

async function logout() {
  await auth.logout()
  router.push('/login')
}
</script>

<template>
  <div class="app-shell">
    <GlassNavBar title="我的" :back="false" left />
    <div class="app-body has-tab">
      <div class="gl card row" style="gap: 13px">
        <div class="avatar">{{ initial }}</div>
        <div style="flex: 1; min-width: 0">
          <div class="h uname">
            {{ auth.user?.person_name || '未登录' }}
            <span v-if="auth.isAdmin" class="chip chip-gold" style="margin-left: 5px">管理员</span>
          </div>
          <div class="sub" style="margin-top: 5px">{{ auth.user?.org_name }} · {{ maskedPhone }}</div>
        </div>
      </div>

      <div class="gl card modcard">
        <button class="modrow tap" @click="helpOpen = true">
          <span class="modic"><VIcon name="book" :size="18" /></span>
          <span class="modlabel h">使用说明</span>
          <VIcon name="chevron" :size="16" class="muted" />
        </button>
        <button class="modrow tap" @click="openMcpKey">
          <span class="modic"><VIcon name="key" :size="18" /></span>
          <span class="modlabel h">聚源 MCP 密钥</span>
          <span class="sub mcp-flag" :class="{ default: !hasMcpKey }" style="margin-right: 6px">{{ hasMcpKey ? '已配置' : '默认' }}</span>
          <VIcon name="chevron" :size="16" class="muted" />
        </button>
        <button v-if="auth.isAdmin" class="modrow tap" @click="adminOpen = true">
          <span class="modic"><VIcon name="shield" :size="18" /></span>
          <span class="modlabel h">管理控制台</span>
          <VIcon name="chevron" :size="16" class="muted" />
        </button>
      </div>

      <GlassButton variant="danger" block @click="logout">退出登录</GlassButton>
      <div class="note">Vibe-Trading-GAOS · 移动端 v1.0</div>
    </div>

    <GlassSheet v-model="helpOpen" title="使用说明">
      <div class="help">
        <p><b>生成</b>：一句话描述策略想法，AI 自动写代码并安全检查；在对话里继续说即可迭代出新版本。</p>
        <p><b>回测</b>：选版本、设区间与资金，用聚源真实行情跑回测，看收益 / 回撤 / 夏普 / 净值曲线与成交。</p>
        <p><b>寻优 / 修复</b>：策略详情「回测报告」tab 可一键参数寻优；回测失败可 AI 修复重跑。</p>
        <p><b>影子盘</b>：把验证过的策略加入模拟盘，跟实盘行情跑；盘中可看实时分时估值。</p>
        <p class="muted">回测结果基于历史数据，仅供研究学习，不构成任何投资建议。</p>
      </div>
    </GlassSheet>

    <GlassSheet v-model="mcpOpen" title="聚源 MCP 密钥">
      <div class="mcp">
        <p class="mcp-desc">问数与行情取数走聚源 MCP。未配置时无法取数；配置后仅你本人的取数请求使用你的密钥（推荐：个人额度独立、更稳定）。</p>
        <div class="gift">
          <div class="gift-txt">
            <b>新用户福利：注册即送 MCP 聚粒额度</b>
            <span>到聚源个人中心用手机号注册，免费领取，无需付费</span>
          </div>
          <a class="gift-btn" :href="MCP_CENTER" target="_blank" rel="noopener noreferrer">去注册 / 获取密钥 ↗</a>
        </div>
        <div class="mcp-status">
          {{ hasMcpKey ? `当前：已配置个人密钥${mcpMasked ? ' ' + mcpMasked : ''}，取数走你的密钥` : '当前：未配置数据源密钥（取数前请先配置）' }}
        </div>
        <input class="input" v-model="mcpInput" type="password" autocomplete="off" spellcheck="false" maxlength="128"
               placeholder="粘贴你的密钥（不含空格，≤128 位）" />
        <div class="mcp-actions">
          <GlassButton :disabled="mcpSaving || !hasMcpKey" @click="saveMcpKey(true)">清除已保存的密钥</GlassButton>
          <GlassButton variant="pri" :disabled="mcpSaving || !mcpInput.trim()" @click="saveMcpKey()">保存</GlassButton>
        </div>
        <div class="mcp-guide">
          <div class="guide-title">三步搞定，大约 1 分钟</div>
          <ol class="steps">
            <li><b>注册</b>：打开聚源个人中心，用手机号注册 / 登录 —— <em>注册即送 MCP 聚粒额度，免费使用</em></li>
            <li><b>复制密钥</b>：进入「个人中心 · 概览」，找到 MCP 密钥，点击复制</li>
            <li><b>粘贴保存</b>：回到本页，把密钥粘贴到上方输入框，点「保存」—— 立即生效，之后生成策略 / 回测都走你的额度</li>
          </ol>
        </div>
      </div>
    </GlassSheet>

    <GlassSheet v-model="adminOpen" title="管理控制台">
      <div class="sub" style="line-height: 1.7">注册用户与使用记录查询等管理员功能，请在桌面端管理控制台使用。移动端一期聚焦生成 / 回测 / 影子盘。</div>
    </GlassSheet>
  </div>
</template>

<style scoped>
.gift {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 13px;
  margin-bottom: 12px;
  border: 1px solid rgba(27, 34, 48, 0.35);
  border-radius: 14px;
  background: var(--glass-bg);
}
.gift-txt {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.gift-txt b {
  font-size: 14px;
  color: var(--ink-1, #1b2230);
}
.gift-txt span {
  font-size: 12.5px;
  color: var(--ink-2);
}
.gift-btn {
  flex: none;
  padding: 8px 13px;
  border-radius: 999px;
  background: #1b2230;
  color: #fff;
  font-size: 12.5px;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}
.guide-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-1, #1b2230);
  margin-bottom: 6px;
}
.steps {
  margin: 0;
  padding-left: 20px;
  font-size: 13px;
  line-height: 1.8;
  color: var(--ink-2);
}
.steps li {
  margin-bottom: 4px;
}
.steps em {
  font-style: normal;
  font-weight: 600;
  color: var(--ink-1, #1b2230);
}
.mcp-flag.default {
  color: var(--ink-1, #1b2230);
  font-weight: 600;
}
.mcp-desc {
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink-2);
  margin-bottom: 10px;
}
.mcp-status {
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-2);
  background: var(--glass-bg);
  border: 1px solid var(--glass-border);
  border-radius: 12px;
  padding: 9px 12px;
  margin-bottom: 12px;
}
.mcp-actions {
  display: flex;
  gap: 10px;
  margin-top: 12px;
}
.mcp-actions > * {
  flex: 1;
}
.mcp-guide {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid rgba(120, 140, 180, 0.16);
  font-size: 13px;
  line-height: 1.8;
  color: var(--ink-2);
}
.mcp-guide a {
  color: var(--ink-1, #1b2230);
  font-weight: 600;
  text-decoration: none;
}
.avatar {
  width: 52px;
  height: 52px;
  border-radius: 17px;
  background: linear-gradient(135deg, rgba(27, 34, 48, 0.9), rgba(27, 34, 48, 0.72));
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 21px;
  font-weight: 800;
  flex: none;
  border: 1px solid rgba(255, 255, 255, 0.4);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 8px 18px rgba(28, 48, 90, 0.28);
}
.uname {
  font-size: 16.5px;
}
.modcard {
  padding: 4px 15px;
}
.modrow {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 0;
  border-bottom: 1px solid rgba(120, 140, 180, 0.16);
  width: 100%;
  background: none;
  border-left: none;
  border-right: none;
  border-top: none;
  font-family: inherit;
  text-align: left;
  color: inherit;
}
.modrow:last-child {
  border-bottom: none;
}
.modrow.tap {
  cursor: pointer;
  transition: opacity 0.14s ease;
}
.modrow.tap:active {
  opacity: 0.55;
}
.modlabel {
  flex: 1;
}
.modic {
  width: 38px;
  height: 38px;
  border-radius: 13px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  color: var(--ink-2);
  background: var(--glass-bg);
  border: 1px solid var(--glass-border);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.85);
}
.help p {
  font-size: 13.5px;
  line-height: 1.75;
  margin-bottom: 12px;
}
.help p:last-child {
  margin-bottom: 0;
}
</style>
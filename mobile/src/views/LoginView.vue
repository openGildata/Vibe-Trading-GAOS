<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useConversationStore } from '@/stores/conversation'
import { useUiStore } from '@/stores/ui'
import GlassButton from '@/components/glass/GlassButton.vue'
import logoUrl from '@/assets/logo-juyuan-mark.png'

const router = useRouter()
const auth = useAuthStore()
const conv = useConversationStore()
const ui = useUiStore()

const mode = ref<'login' | 'register'>('login')
const phone = ref('')
const password = ref('')
const org = ref('')
const person = ref('')
const loading = ref(false)

async function submit() {
  if (!phone.value) return ui.toast('请输入手机号', 'err')
  loading.value = true
  try {
    if (mode.value === 'register') {
      await auth.register({
        phone: phone.value,
        org_name: org.value,
        person_name: person.value,
        password: password.value,
      })
    } else {
      await auth.login({ phone: phone.value, password: password.value })
    }
    // 换账号登录后清掉上一账号的会话缓存，否则旧 sid 的链接会报「策略不存在」
    conv.reset()
    router.push('/')
  } catch (e: any) {
    ui.toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

</script>

<template>
  <div class="app-body center" style="gap: 20px; padding-top: 24px">
    <div style="text-align: center">
      <img class="logo-img" :src="logoUrl" alt="恒生聚源" />
      <div class="brand">Vibe-Trading-GAOS</div>
      <div class="sub brand-sub">对话式 A 股策略回测工作台</div>
    </div>

    <div class="gl card login-card">
      <template v-if="mode === 'login'">
        <input class="input" v-model="phone" placeholder="手机号" inputmode="tel" autocomplete="tel" maxlength="11" />
        <input class="input" v-model="password" type="password" placeholder="密码" autocomplete="current-password" />
        <GlassButton variant="pri" block :disabled="loading" @click="submit">{{ loading ? '登录中…' : '登 录' }}</GlassButton>
        <div class="spread foot">
          <span class="muted">数据跟随账号保存</span>
          <button class="link" @click="mode = 'register'">立即注册</button>
        </div>
      </template>

      <template v-else>
        <div class="h reg-title">注册账号</div>
        <input class="input" v-model="phone" placeholder="手机号" inputmode="tel" maxlength="11" />
        <input class="input" v-model="org" placeholder="机构 / 公司名称" />
        <input class="input" v-model="person" placeholder="姓名" />
        <input class="input" v-model="password" type="password" placeholder="设置密码（至少 6 位）" />
        <GlassButton variant="pri" block :disabled="loading" @click="submit">{{ loading ? '注册中…' : '注册并进入' }}</GlassButton>
        <div class="spread foot">
          <span class="muted">密码至少 6 位</span>
          <button class="link" @click="mode = 'login'">返回登录</button>
        </div>
      </template>
    </div>
    <div class="note">仅供研究学习，不构成任何投资建议</div>
  </div>
</template>

<style scoped>
.logo-img {
  width: 76px;
  height: 76px;
  object-fit: contain;
  display: block;
  margin: 0 auto 14px;
}
.brand {
  font-size: 22px;
  font-weight: 800;
  letter-spacing: 0.2px;
}
.brand-sub {
  font-size: 13px;
  margin-top: 6px;
}
.login-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
  max-width: 400px;
}
.reg-title {
  font-size: 16px;
}
.foot {
  font-size: 13px;
}
.link {
  color: var(--ink);
  font-weight: 750;
  font-size: 13px;
  background: none;
  border: none;
  cursor: pointer;
  padding: 6px 2px;
  margin: -6px -2px;
}
.link:active {
  opacity: 0.6;
}
</style>
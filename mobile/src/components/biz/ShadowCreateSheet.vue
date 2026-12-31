<script setup lang="ts">
import { reactive, watch } from 'vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import type { Strategy } from '@/api/types'

const props = defineProps<{ strategies: Strategy[]; preselect?: string; busy?: boolean }>()
const emit = defineEmits<{ (e: 'submit', p: any): void }>()

const form = reactive({
  strategy_id: props.preselect || props.strategies[0]?.id || '',
  name: '',
  cash: 1000000,
})
watch(
  () => props.preselect,
  (v) => {
    if (v) form.strategy_id = v
  },
)

function submit() {
  if (!form.strategy_id) return
  emit('submit', { strategy_id: form.strategy_id, cash: Number(form.cash), name: form.name.trim() })
}
</script>

<template>
  <div class="form">
    <div class="field">
      <div class="lbl">选择策略</div>
      <select class="input" v-model="form.strategy_id">
        <option v-for="s in strategies" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select>
    </div>
    <div class="field">
      <div class="lbl">账户名称（留空自动命名）</div>
      <input class="input" v-model="form.name" placeholder="影子·策略名" maxlength="80" />
    </div>
    <div class="field">
      <div class="lbl">虚拟初始资金（元）</div>
      <input class="input" type="number" inputmode="numeric" min="1" step="100000" v-model="form.cash" />
    </div>
    <GlassButton variant="pri" block :disabled="busy || !form.strategy_id" @click="submit">
      <span v-if="busy" class="spin"></span> {{ busy ? '创建中…' : '创建影子账户' }}
    </GlassButton>
    <div class="note">创建即对齐到最近交易日 · 点「运行」按最新行情建仓</div>
  </div>
</template>
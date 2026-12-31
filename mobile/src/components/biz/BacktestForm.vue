<script setup lang="ts">
import { reactive, ref } from 'vue'
import GlassButton from '@/components/glass/GlassButton.vue'
import { fromInputDate, toInputDate, toYMD } from '@/utils/format'

const props = defineProps<{ versionId: string; initial?: any }>()
const emit = defineEmits<{ (e: 'submit', p: any): void }>()

// 与 PC 版一致：提示词未写区间时默认 2025 全年
const form = reactive({
  start: toInputDate(props.initial?.start || '20250101'),
  end: toInputDate(props.initial?.end || '20251231'),
  cash: props.initial?.cash || 1000000,
  benchmark: props.initial?.benchmark || '000300.SH',
})
const err = ref('')

function quick(n: number) {
  const now = new Date()
  const from = new Date(now)
  from.setFullYear(from.getFullYear() - n)
  form.start = toInputDate(toYMD(from))
  form.end = toInputDate(toYMD(now))
  err.value = ''
}

function submit() {
  const s = fromInputDate(form.start)
  const e = fromInputDate(form.end)
  if (!/^\d{8}$/.test(s) || !/^\d{8}$/.test(e)) return (err.value = '请选择回测开始与结束日期')
  if (s >= e) return (err.value = '开始日期需早于结束日期')
  if (!(Number(form.cash) > 0)) return (err.value = '初始资金需大于 0')
  err.value = ''
  emit('submit', {
    version_id: props.versionId,
    start: s,
    end: e,
    cash: Number(form.cash),
    benchmark: form.benchmark,
  })
}
</script>

<template>
  <div class="form">
    <div class="row" style="gap: 10px">
      <div class="field" style="flex: 1">
        <div class="lbl">开始日期</div>
        <input class="input" type="date" v-model="form.start" />
      </div>
      <div class="field" style="flex: 1">
        <div class="lbl">结束日期</div>
        <input class="input" type="date" v-model="form.end" />
      </div>
    </div>
    <div class="row quick">
      <span v-for="n in [1, 2, 3]" :key="n" class="chip tap" @click="quick(n)">近{{ n }}年</span>
      <span class="chip tap" @click="form.start = '2025-01-01'; form.end = '2025-12-31'; err = ''">2025 全年</span>
    </div>
    <div class="field">
      <div class="lbl">初始资金（元）</div>
      <input class="input" type="number" inputmode="numeric" min="1" step="100000" v-model="form.cash" />
    </div>
    <div class="field">
      <div class="lbl">基准指数</div>
      <div class="seg">
        <button :class="{ on: form.benchmark === '000300.SH' }" @click="form.benchmark = '000300.SH'">沪深300</button>
        <button :class="{ on: form.benchmark === '000001.SH' }" @click="form.benchmark = '000001.SH'">上证综指</button>
      </div>
    </div>
    <div v-if="err" class="err-note">{{ err }}</div>
    <GlassButton variant="pri" block @click="submit">运行回测</GlassButton>
    <div class="note">区间 / 资金 / 基准将快照存档，结果可复现</div>
  </div>
</template>

<style scoped>
.quick {
  gap: 7px;
  flex-wrap: wrap;
  margin-top: -4px;
}
</style>
<script setup lang="ts">
export interface MetricItem {
  label: string
  value: string
  tone?: 'up' | 'down' | ''
}
defineProps<{ items: MetricItem[]; cols?: number }>()
</script>

<template>
  <div class="metrics" :style="{ gridTemplateColumns: `repeat(${cols || 3}, 1fr)` }">
    <div v-for="(m, i) in items" :key="i" class="metric">
      <div class="v" :class="[m.tone, { long: m.value.length > 8 }]">{{ m.value }}</div>
      <div class="k">{{ m.label }}</div>
    </div>
  </div>
</template>

<style scoped>
.v.long {
  font-size: 14.5px;
}
</style>
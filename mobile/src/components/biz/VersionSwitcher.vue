<script setup lang="ts">
import type { Version } from '@/api/types'
defineProps<{ versions: Version[]; modelValue: string }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()
</script>

<template>
  <div v-if="versions.length" class="seg vseg">
    <button
      v-for="v in versions"
      :key="v.id"
      :class="{ on: v.id === modelValue }"
      @click="emit('update:modelValue', v.id)"
    >
      v{{ v.ver }}<span v-if="v.ver === versions[0]?.ver" class="newest">最新</span>
    </button>
  </div>
</template>

<style scoped>
/* 换行而非横向滚动：横滚会在容器边缘把版本号字形切半，看起来像乱码 */
.vseg {
  flex-wrap: wrap;
  row-gap: 3px;
}
.vseg > button {
  flex: none;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 9px 14px;
  white-space: nowrap;
}
.newest {
  font-size: 10.5px;
  font-weight: 700;
  opacity: 0.65;
}
</style>
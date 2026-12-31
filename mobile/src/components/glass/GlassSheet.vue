<script setup lang="ts">
import VIcon from './VIcon.vue'

defineProps<{ modelValue: boolean; title?: string }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>()
const close = () => emit('update:modelValue', false)
</script>

<template>
  <teleport to="body">
    <transition name="fade">
      <div v-if="modelValue" class="sheet-mask" @click.self="close">
        <div class="sheet" role="dialog" aria-modal="true" :aria-label="title">
          <div class="sheet-grab"></div>
          <div class="spread" style="margin-bottom: 16px">
            <span class="h sheet-title">{{ title }}</span>
            <button class="icbtn" aria-label="关闭" @click="close"><VIcon name="close" :size="16" /></button>
          </div>
          <slot />
        </div>
      </div>
    </transition>
  </teleport>
</template>

<style scoped>
.sheet-title {
  font-size: 16.5px;
}
</style>
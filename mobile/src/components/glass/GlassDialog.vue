<script setup lang="ts">
import GlassButton from './GlassButton.vue'

defineProps<{
  modelValue: boolean
  title?: string
  message?: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
  infoOnly?: boolean
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'confirm'): void
}>()
const close = () => emit('update:modelValue', false)
const ok = () => {
  emit('confirm')
  close()
}
</script>

<template>
  <teleport to="body">
    <transition name="fade">
      <div v-if="modelValue" class="dialog-mask" @click.self="close">
        <div class="dialog" role="alertdialog" aria-modal="true" :aria-label="title">
          <div class="h dtitle">{{ title }}</div>
          <div class="ink2 dmsg">{{ message }}</div>
          <div class="row" style="gap: 9px; margin-top: 20px">
            <GlassButton v-if="!infoOnly" style="flex: 1" @click="close">{{ cancelText || '取消' }}</GlassButton>
            <GlassButton style="flex: 1" :variant="danger ? 'danger' : 'pri'" @click="ok">{{ confirmText || '确定' }}</GlassButton>
          </div>
        </div>
      </div>
    </transition>
  </teleport>
</template>

<style scoped>
.dtitle {
  font-size: 16.5px;
  margin-bottom: 9px;
}
.dmsg {
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-wrap;
}
</style>
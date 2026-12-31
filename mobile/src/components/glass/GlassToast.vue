<script setup lang="ts">
import { useUiStore } from '@/stores/ui'
const ui = useUiStore()
</script>

<template>
  <div class="toast-wrap">
    <transition-group name="fade">
      <div v-for="t in ui.toasts" :key="t.id" class="toast" :class="{ err: t.type === 'err' }">
        {{ t.msg }}
      </div>
    </transition-group>
  </div>
</template>
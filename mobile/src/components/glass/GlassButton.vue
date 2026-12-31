<script setup lang="ts">
defineProps<{
  variant?: 'pri' | 'ghost' | 'danger'
  sm?: boolean
  block?: boolean
  disabled?: boolean
}>()
</script>

<template>
  <button
    class="btn"
    :class="[`btn-${variant || 'ghost'}`, { 'btn-sm': sm, 'btn-block': block }]"
    :disabled="disabled"
  >
    <slot />
  </button>
</template>
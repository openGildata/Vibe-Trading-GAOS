<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { TABS } from '@/router/tabs'
import VIcon from './VIcon.vue'

const route = useRoute()
const router = useRouter()
const active = (key: string) => route.meta.tab === key
</script>

<template>
  <div class="tabbar" role="tablist">
    <button
      v-for="t in TABS"
      :key="t.key"
      :class="{ on: active(t.key) }"
      :aria-current="active(t.key) ? 'page' : undefined"
      @click="router.push(t.path)"
    >
      <span class="tab-ic"><VIcon :name="t.icon" :size="20" /></span>
      <span class="tab-lb">{{ t.label }}</span>
    </button>
  </div>
</template>
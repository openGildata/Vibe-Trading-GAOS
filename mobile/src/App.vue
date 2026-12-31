<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import GlassTabBar from '@/components/glass/GlassTabBar.vue'
import GlassToast from '@/components/glass/GlassToast.vue'

const route = useRoute()
// 主导航全页面常驻（含详情页），随时可切换；仅登录页隐藏
const showTab = computed(() => !route.meta.public)
</script>

<template>
  <div class="app-shell aurora-bg">
    <router-view v-slot="{ Component }">
      <component :is="Component" />
    </router-view>
    <GlassTabBar v-if="showTab" />
    <GlassToast />
  </div>
</template>
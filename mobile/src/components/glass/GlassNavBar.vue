<script setup lang="ts">
import { useRouter } from 'vue-router'
import VIcon from './VIcon.vue'

// back 缺省为 true：详情页隐藏 tabbar，若无返回键用户会被困住（boolean prop 缺省会被 Vue cast 成 false，故显式默认）
const props = withDefaults(defineProps<{ title?: string; back?: boolean; left?: boolean; fallback?: string }>(), {
  back: true,
  fallback: '/',
})
const router = useRouter()
function goBack() {
  // 深链直接进入时 history 无前页：回退到父级路由而不是无反应
  if (window.history.state?.back) router.back()
  else router.push(props.fallback)
}
</script>

<template>
  <div class="nav">
    <button v-if="back" class="icbtn" aria-label="返回" @click="goBack">
      <VIcon name="back" :size="18" />
    </button>
    <span v-else style="width: 6px"></span>
    <span class="ttl" :class="{ left }" :title="title">{{ title }}</span>
    <slot name="right" />
  </div>
</template>

<style scoped>
.ttl {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
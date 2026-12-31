<script setup lang="ts">
// 报告已并入策略详情页「回测报告」tab；此路由仅兼容旧链接，查到归属后跳转
import { onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getBacktest } from '@/api/backtest'
import GlassNavBar from '@/components/glass/GlassNavBar.vue'

const route = useRoute()
const router = useRouter()
onMounted(async () => {
  try {
    const r = await getBacktest(String(route.params.rid))
    router.replace({ path: `/strategy/${r.strategy_id}`, query: { tab: 'report', run: r.id } })
  } catch {
    router.replace('/')
  }
})
</script>

<template>
  <div class="app-shell">
    <GlassNavBar title="回测报告" />
    <div class="app-body has-tab">
      <div class="gl card note load"><span class="spin"></span> 正在打开报告…</div>
    </div>
  </div>
</template>

<style scoped>
.load {
  padding: 30px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
</style>
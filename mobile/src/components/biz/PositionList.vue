<script setup lang="ts">
import { fmtPct, pnlClass } from '@/utils/format'
defineProps<{ positions: any[]; empty?: string }>()
</script>

<template>
  <div class="gl card list">
    <div v-if="!positions || !positions.length" class="note empty">{{ empty || '暂无持仓' }}</div>
    <div v-for="(p, i) in positions" :key="i" class="prow">
      <div class="spread">
        <span class="nm">{{ p.name || p.code }}</span>
        <span class="pnl" :class="pnlClass(p.pnl_pct)">
          {{ p.pnl_pct != null ? fmtPct(p.pnl_pct) : p.weight != null ? (p.weight * 100).toFixed(1) + '%' : '--' }}
        </span>
      </div>
      <div class="sub pmeta">
        {{ p.code }} · {{ p.shares }} 股 · 市值 ¥{{ Number(p.value || 0).toLocaleString('zh-CN') }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.list {
  padding: 6px 15px;
}
.empty {
  padding: 16px 0;
}
.prow {
  padding: 11px 0;
  border-bottom: 1px solid rgba(120, 140, 180, 0.16);
}
.prow:last-child {
  border-bottom: none;
}
.nm {
  font-size: 14px;
  font-weight: 650;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pnl {
  font-size: 15px;
  font-weight: 800;
  flex: none;
  margin-left: 10px;
}
.pmeta {
  margin-top: 4px;
  line-height: 1.55;
}
</style>
<script setup lang="ts">
import { computed } from 'vue'
import { fmtDate } from '@/utils/format'
const props = defineProps<{ trades: any[]; limit?: number }>()
const max = computed(() => props.limit || 50)
const rows = computed(() => (props.trades || []).slice().reverse().slice(0, max.value))
const hidden = computed(() => Math.max(0, (props.trades || []).length - rows.value.length))
</script>

<template>
  <div class="gl card list">
    <div v-if="!rows.length" class="note empty">暂无成交</div>
    <div v-for="(t, i) in rows" :key="i" class="trow">
      <div class="spread">
        <span class="row tname">
          <span class="chip side" :class="t.side === 'buy' ? 'chip-up' : 'chip-down'">{{ t.side === 'buy' ? '买' : '卖' }}</span>
          <span class="nm">{{ t.name || t.code }}</span>
        </span>
        <span class="px">¥{{ Number(t.price).toFixed(2) }}</span>
      </div>
      <div class="sub tmeta">{{ fmtDate(t.date) }} · {{ t.shares }} 股</div>
    </div>
    <div v-if="hidden" class="note trunc">仅显示最近 {{ rows.length }} 笔，另有 {{ hidden }} 笔未展示</div>
  </div>
</template>

<style scoped>
.list {
  padding: 6px 15px;
}
.empty {
  padding: 16px 0;
}
.trow {
  padding: 11px 0;
  border-bottom: 1px solid rgba(120, 140, 180, 0.16);
}
.trow:last-of-type {
  border-bottom: none;
}
.tname {
  gap: 8px;
  min-width: 0;
}
.side {
  padding: 2px 8px;
  font-size: 11.5px;
  font-weight: 800;
  flex: none;
}
.nm {
  font-size: 14px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.px {
  font-size: 14px;
  font-weight: 750;
  flex: none;
  margin-left: 10px;
}
.tmeta {
  margin-top: 4px;
  padding-left: 34px;
}
.trunc {
  padding: 10px 0 4px;
}
</style>
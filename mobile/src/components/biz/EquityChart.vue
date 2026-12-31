<script setup lang="ts">
import { onMounted, onBeforeUnmount, watch, ref } from 'vue'
import { echarts } from '@/utils/echarts'

const props = defineProps<{ curve: any[]; benchLabel?: string; height?: number }>()
const el = ref<HTMLElement>()
let chart: echarts.ECharts | null = null
let ro: ResizeObserver | null = null

function render() {
  if (!el.value) return
  if (!chart) chart = echarts.init(el.value)
  const curve = props.curve || []
  const bench = props.benchLabel || '基准'
  const bench0 = curve.find((p) => p.bench != null)?.bench
  chart.setOption(
    {
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(255,255,255,.92)',
        borderColor: 'rgba(255,255,255,.9)',
        textStyle: { color: '#1b2230', fontSize: 11 },
        formatter: (params: any) => {
          if (!Array.isArray(params) || !params.length) return ''
          const d = String(params[0].axisValue)
          const title = d.length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}` : d
          const f = (v: number) => Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 0 })
          let h = `<b>${title}</b>`
          for (const p of params) {
            if (p.value == null) continue
            const extra =
              p.seriesName !== '策略' && bench0
                ? `（较期初 ${(p.value >= bench0 ? '+' : '') + ((p.value / bench0 - 1) * 100).toFixed(2)}%）`
                : ''
            h += `<br>${p.marker}${p.seriesName}：¥${f(p.value)}${extra}`
          }
          return h
        },
      },
      legend: { data: ['策略', bench], top: 0, textStyle: { fontSize: 10, color: '#515b6e' }, itemWidth: 14, itemHeight: 3 },
      grid: { left: 48, right: 10, top: 26, bottom: 24 },
      xAxis: {
        type: 'category',
        data: curve.map((p) => p.date),
        axisLabel: { fontSize: 9, color: '#8b93a5', formatter: (v: string) => (v.length === 8 ? v.slice(4, 6) + '-' + v.slice(6, 8) : v) },
        axisLine: { lineStyle: { color: 'rgba(120,140,180,.3)' } },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { fontSize: 9, color: '#8b93a5', formatter: (v: number) => (v / 10000).toFixed(0) + '万' },
        splitLine: { lineStyle: { color: 'rgba(120,140,180,.14)' } },
      },
      series: [
        { name: '策略', type: 'line', data: curve.map((p) => p.equity), showSymbol: false, lineStyle: { width: 2, color: '#e5484d' }, itemStyle: { color: '#e5484d' }, areaStyle: { color: 'rgba(229,72,77,.08)' } },
        { name: bench, type: 'line', data: curve.map((p) => p.bench), showSymbol: false, lineStyle: { width: 1.2, color: '#aab2c0', type: 'dashed' }, itemStyle: { color: '#aab2c0' } },
      ],
    },
    true,
  )
  chart.resize()
}

onMounted(() => {
  render()
  ro = new ResizeObserver(() => chart?.resize())
  if (el.value) ro.observe(el.value)
})
watch(() => props.curve, render, { deep: true })
onBeforeUnmount(() => {
  ro?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="el" :style="{ height: (height || 200) + 'px', width: '100%' }"></div>
</template>
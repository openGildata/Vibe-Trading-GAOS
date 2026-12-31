<script setup lang="ts">
import { onMounted, onBeforeUnmount, watch, ref } from 'vue'
import { echarts } from '@/utils/echarts'

const props = withDefaults(
  defineProps<{
    times: string[]
    equityPct: (number | null)[]
    benchPct?: (number | null)[]
    height?: number
    labelA?: string
    labelB?: string
    showB?: boolean
  }>(),
  { benchPct: () => [], labelA: '账户估值', labelB: '沪深300', showB: true },
)
const el = ref<HTMLElement>()
let chart: echarts.ECharts | null = null
let ro: ResizeObserver | null = null

function render() {
  if (!el.value) return
  if (!chart) chart = echarts.init(el.value)
  chart.setOption(
    {
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(255,255,255,.92)',
        borderColor: 'rgba(255,255,255,.9)',
        textStyle: { color: '#1b2230', fontSize: 11 },
        valueFormatter: (v: any) => (v == null ? '--' : (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%'),
      },
      legend: { data: props.showB ? [props.labelA, props.labelB] : [props.labelA], top: 0, textStyle: { fontSize: 10, color: '#515b6e' }, itemWidth: 14, itemHeight: 3 },
      grid: { left: 42, right: 10, top: 26, bottom: 24 },
      xAxis: {
        type: 'category',
        data: props.times || [],
        boundaryGap: false,
        axisLabel: { fontSize: 9, color: '#8b93a5' },
        axisLine: { lineStyle: { color: 'rgba(120,140,180,.3)' } },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { fontSize: 9, color: '#8b93a5', formatter: (v: number) => v.toFixed(1) + '%' },
        splitLine: { lineStyle: { color: 'rgba(120,140,180,.14)' } },
      },
      series: [
        { name: props.labelA, type: 'line', data: props.equityPct || [], showSymbol: false, connectNulls: true, lineStyle: { width: 2, color: '#e5484d' }, itemStyle: { color: '#e5484d' }, areaStyle: { color: 'rgba(229,72,77,.08)' }, markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: 'rgba(120,140,180,.35)', type: 'dashed' }, data: [{ yAxis: 0 }] } },
        ...(props.showB
          ? [{ name: props.labelB, type: 'line', data: props.benchPct || [], showSymbol: false, connectNulls: true, lineStyle: { width: 1.2, color: '#aab2c0', type: 'dashed' }, itemStyle: { color: '#aab2c0' } }]
          : []),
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
watch(() => [props.times, props.equityPct, props.benchPct], render, { deep: true })
onBeforeUnmount(() => {
  ro?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="el" :style="{ height: (height || 200) + 'px', width: '100%' }"></div>
</template>
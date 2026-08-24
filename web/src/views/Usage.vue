<template>
  <div class="ds-page">
    <h1 class="ds-page-title">用量统计</h1>
    <p class="ds-page-sub">MCP 调用与存储消耗实时概览（进程级采集，约 30s 粒度）</p>

    <div class="ds-toolbar">
      <div v-for="card in cards" :key="card.label" class="stat-card ds-card">
        <div class="num">{{ card.value }}</div>
        <div class="label">{{ card.label }}</div>
      </div>
    </div>

    <div class="chart-row">
      <div class="chart-col chart-col-main">
        <div class="ds-sheet chart-sheet">
          <div class="chart-title">带宽曲线</div>
          <div ref="bandChart" class="chart-box" />
        </div>
      </div>
      <div class="chart-col">
        <div class="ds-sheet chart-sheet">
          <div class="chart-title">存储用量（按部门）</div>
          <div ref="storeChart" class="chart-box" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import * as echarts from 'echarts'
import api from '../api'

const cards = ref([{ label: 'MCP 调用次数', value: 0 }])
const bandChart = ref(null)
const storeChart = ref(null)
const pollTimer = ref(null)
let bandInst = null
let storeInst = null

async function load() {
  const { data } = await api.get('/usage')
  cards.value = [{ label: 'MCP 调用次数', value: data.mcp_calls }]

  // 按固定时间桶聚合原始采样点，消除 30s 稀疏抖动
  const BUCKET_MS = 10 * 60 * 1000  // 10 分钟一桶
  const buckets = new Map()
  for (const s of data.bandwidth) {
    const t = new Date(s.ts).getTime()
    const bucketKey = Math.floor(t / BUCKET_MS) * BUCKET_MS
    if (!buckets.has(bucketKey)) {
      buckets.set(bucketKey, { ts: bucketKey, bytes_in: 0, bytes_out: 0, count: 0 })
    }
    const b = buckets.get(bucketKey)
    b.bytes_in += s.bytes_in
    b.bytes_out += s.bytes_out
    b.count += 1
  }
  const bucketArr = [...buckets.values()].sort((a, b) => a.ts - b.ts)
  const fullTs = bucketArr.map((b) => {
    const d = new Date(b.ts)
    return d.toISOString().slice(0, 19).replace('T', ' ')
  })
  const inB = bucketArr.map((b) => [b.ts, Number((b.bytes_in / 1024).toFixed(1))])
  const outB = bucketArr.map((b) => [b.ts, Number((b.bytes_out / 1024).toFixed(1))])

  if (!bandInst) bandInst = echarts.init(bandChart.value)
  bandInst.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: (params) => {
        const ts = fullTs[params[0].dataIndex]
        const lines = [`<b>${ts}</b>`]
        params.forEach((s) => {
          lines.push(`${s.marker} ${s.seriesName}: <b>${s.value[1]}</b> KB`)
        })
        return lines.join('<br/>')
      },
    },
    legend: { data: ['入站 KB', '出站 KB'], textStyle: { color: '#6c6a64' } },
    grid: { left: 56, right: 56, top: 36, bottom: 32 },
    xAxis: {
      type: 'time',
      minInterval: 3600 * 1000,   // 标签最小间隔 1 小时
      axisLine: { lineStyle: { color: '#e6dfd8' } },
      axisTick: { alignWithLabel: true },
      axisLabel: {
        color: '#8e8b82',
        formatter: (val) => {
          const d = new Date(val)
          return String(d.getHours()).padStart(2, '0') + ':00'
        },
      },
      splitLine: { show: true, lineStyle: { color: '#f2ede7' } },
    },
    yAxis: [
      {
        name: '入站 KB',
        type: 'value',
        splitLine: { lineStyle: { color: '#ebe6df' } },
        axisLabel: { color: '#8e8b82' },
        nameTextStyle: { color: '#8e8b82', fontSize: 11, padding: [0, 0, 4, 0] },
      },
      {
        name: '出站 KB',
        type: 'value',
        splitLine: { show: false },
        axisLabel: { color: '#8e8b82' },
        nameTextStyle: { color: '#8e8b82', fontSize: 11, padding: [0, 0, 4, 0] },
      },
    ],
    series: [
      {
        name: '入站 KB', type: 'line', data: inB, yAxisIndex: 0,
        smooth: 0.3, symbol: 'none',
        lineStyle: { color: '#5b8ff9', width: 2.5 },
        itemStyle: { color: '#5b8ff9' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(91, 143, 249, 0.25)' },
            { offset: 1, color: 'rgba(91, 143, 249, 0)' },
          ]),
        },
      },
      {
        name: '出站 KB', type: 'line', data: outB, yAxisIndex: 1,
        smooth: 0.3, symbol: 'none',
        lineStyle: { color: '#5db8a6', width: 2.5 },
        itemStyle: { color: '#5db8a6' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(93, 184, 166, 0.25)' },
            { offset: 1, color: 'rgba(93, 184, 166, 0)' },
          ]),
        },
      },
    ],
  })
  if (!storeInst) storeInst = echarts.init(storeChart.value)
  storeInst.setOption({
    tooltip: { trigger: 'axis' },
    grid: { left: 40, right: 16, top: 20, bottom: 28 },
    xAxis: { type: 'category', data: data.storage_by_dept.map((d) => d.dept), axisLine: { lineStyle: { color: '#e6dfd8' } }, axisLabel: { color: '#8e8b82' } },
    yAxis: { type: 'value', splitLine: { lineStyle: { color: '#ebe6df' } }, axisLabel: { color: '#8e8b82' } },
    series: [{ type: 'bar', barWidth: 18, data: data.storage_by_dept.map((d) => (d.bytes / 1024).toFixed(1)),
               itemStyle: { color: '#cc785c', borderRadius: [4, 4, 0, 0] } }],
  })
}

onMounted(() => {
  load()
  pollTimer.value = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
  if (bandInst) bandInst.dispose()
  if (storeInst) storeInst.dispose()
})
</script>

<style scoped>
.stat-card { flex: 1; min-width: 200px; text-align: center; }
.num {
  font-family: var(--ds-font-display);
  font-size: 32px;
  font-weight: 400;
  line-height: 1.2;
  color: var(--ds-ink);
}
.label { color: var(--ds-muted-soft); font-size: 13px; margin-top: 6px; }
.chart-row { display: flex; gap: 16px; margin-top: 16px; flex-wrap: wrap; }
.chart-col { flex: 1 1 300px; min-width: 300px; }
.chart-col-main { flex: 1.6 1 420px; }
.chart-sheet { padding: 16px 20px; }
.chart-title {
  font-size: 15px;
  font-weight: 500;
  color: var(--ds-ink);
  margin-bottom: 8px;
}
.chart-box { height: 300px; }
</style>
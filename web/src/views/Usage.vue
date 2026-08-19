<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="8" v-for="card in cards" :key="card.label">
        <el-card class="stat-card">
          <div class="num">{{ card.value }}</div>
          <div class="label">{{ card.label }}</div>
        </el-card>
      </el-col>
    </el-row>
    <el-row :gutter="16" style="margin-top: 16px">
      <el-col :span="14">
        <el-card header="带宽曲线（进程级采集，约 30s 粒度）">
          <div ref="bandChart" style="height: 300px" />
        </el-card>
      </el-col>
      <el-col :span="10">
        <el-card header="存储用量（按部门）">
          <div ref="storeChart" style="height: 300px" />
        </el-card>
      </el-col>
    </el-row>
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
  const times = data.bandwidth.map((s) => s.ts.slice(11, 19))
  const inB = data.bandwidth.map((s) => (s.bytes_in / 1024).toFixed(1))
  const outB = data.bandwidth.map((s) => (s.bytes_out / 1024).toFixed(1))
  if (!bandInst) bandInst = echarts.init(bandChart.value)
  bandInst.setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['入站 KB', '出站 KB'] },
    xAxis: { type: 'category', data: times },
    yAxis: { type: 'value' },
    series: [
      { name: '入站 KB', type: 'line', data: inB, smooth: true },
      { name: '出站 KB', type: 'line', data: outB, smooth: true },
    ],
  })
  if (!storeInst) storeInst = echarts.init(storeChart.value)
  storeInst.setOption({
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: data.storage_by_dept.map((d) => d.dept) },
    yAxis: { type: 'value' },
    series: [{ type: 'bar', data: data.storage_by_dept.map((d) => (d.bytes / 1024).toFixed(1)),
               itemStyle: { color: '#409eff' } }],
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
.stat-card { text-align: center; }
.num { font-size: 26px; font-weight: 700; color: #409eff; }
.label { color: #909399; font-size: 13px; margin-top: 6px; }
</style>

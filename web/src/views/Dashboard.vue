<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="6" v-for="card in cards" :key="card.label">
        <el-card class="stat-card">
          <div class="num">{{ card.value }}</div>
          <div class="label">{{ card.label }}</div>
        </el-card>
      </el-col>
    </el-row>
    <el-row :gutter="16" style="margin-top: 16px">
      <el-col :span="14">
        <el-card header="最近动态">
          <el-timeline v-if="actions.length">
            <el-timeline-item v-for="a in actions" :key="a.id" :timestamp="a.created_at">
              {{ actionText(a) }}
            </el-timeline-item>
          </el-timeline>
          <el-empty v-else description="暂无操作记录" :image-size="80" />
        </el-card>
      </el-col>
      <el-col :span="10">
        <el-card header="快速入口">
          <el-space direction="vertical" style="width: 100%">
            <el-button type="primary" style="width: 100%" @click="$router.push('/docs')">上传文档</el-button>
            <el-button style="width: 100%" @click="$router.push('/users')">管理用户</el-button>
            <el-button style="width: 100%" @click="$router.push('/settings')">查看密钥与设置</el-button>
          </el-space>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import api from '../api'

const cards = ref([
  { label: '文档总数', value: 0 },
  { label: '部门空间数', value: 0 },
  { label: '使用用户数', value: 0 },
  { label: '存储用量', value: '0 B' },
])
const actions = ref([])
const pollTimer = ref(null)

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}

function actionText(a) {
  const map = { read: '读取文档', search: '搜索', describe: '视觉理解', upload: '上传文档',
                delete: '删除文档', key_generate: '生成密钥', key_revoke: '吊销密钥' }
  return `${map[a.action] || a.action} ${a.detail || ''}`
}

async function load() {
  const { data } = await api.get('/dashboard')
  cards.value = [
    { label: '文档总数', value: data.documents },
    { label: '部门空间数', value: data.departments },
    { label: '使用用户数', value: data.users },
    { label: '存储用量', value: fmtBytes(data.storage_bytes) },
  ]
  const { data: audit } = await api.get('/audit?limit=8')
  actions.value = audit
}

onMounted(() => {
  load()
  pollTimer.value = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
})
</script>

<style scoped>
.stat-card { text-align: center; }
.num { font-size: 28px; font-weight: 700; color: #409eff; }
.label { color: #909399; font-size: 13px; margin-top: 6px; }
</style>

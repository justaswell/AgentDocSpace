<template>
  <div>
    <el-alert type="warning" :closable="false" style="margin-bottom: 14px"
              title="⚠ 厂商视角：您正以厂商身份查看，所有操作会作用于客户实例" />
    <el-card>
      <div class="toolbar">
        <span class="title">客户实例</span>
        <span class="spacer" />
      </div>
      <el-table :data="instances" stripe empty-text="暂无客户实例">
        <el-table-column prop="name" label="客户" min-width="160" />
        <el-table-column prop="documents" label="文档数" width="100" />
        <el-table-column label="存储" width="120">
          <template #default="{ row }">{{ fmtBytes(row.storage_bytes) }}</template>
        </el-table-column>
        <el-table-column prop="last_activity" label="最近活动" min-width="180" />
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button link type="primary" @click="enter(row)">进入管理</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import api from '../api'

const router = useRouter()
const instances = ref([])
const pollTimer = ref(null)

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}

async function load() {
  const { data } = await api.get('/vendor/instances')
  instances.value = data
}

async function enter(row) {
  const { data } = await api.get('/vendor/enter', { params: { tenant_id: row.id } })
  localStorage.setItem('docspace_token', data.token)
  localStorage.setItem('docspace_user', JSON.stringify({
    username: `厂商@${row.name}`, role: 'vendor_admin', tenant_id: data.tenant_id,
  }))
  router.push('/dashboard')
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
.toolbar { display: flex; align-items: center; margin-bottom: 14px; }
.title { font-weight: 600; }
.spacer { flex: 1; }
</style>

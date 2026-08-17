<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="action" placeholder="操作类型" clearable style="width: 150px" @change="load">
          <el-option v-for="a in actions" :key="a" :label="a" :value="a" />
        </el-select>
        <el-button @click="load">查询</el-button>
      </div>
      <el-table :data="rows" stripe empty-text="暂无审计记录">
        <el-table-column prop="created_at" label="时间" width="180" />
        <el-table-column prop="user_id" label="用户" width="80" />
        <el-table-column prop="action" label="操作" width="110" />
        <el-table-column prop="object_type" label="类型" width="90" />
        <el-table-column prop="detail" label="对象" min-width="220" show-overflow-tooltip />
        <el-table-column label="结果" width="90">
          <template #default="{ row }">
            <el-tag :type="row.result === 'ok' ? 'success' : 'danger'" size="small">{{ row.result }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import api from '../api'

const action = ref('')
const actions = ['read', 'search', 'describe', 'find_qa', 'record_qa', 'upload', 'download', 'delete', 'key_generate', 'key_revoke']
const rows = ref([])

async function load() {
  const params = action.value ? { action: action.value } : {}
  const { data } = await api.get('/audit', { params })
  rows.value = data
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 12px; margin-bottom: 14px; }
</style>

<template>
  <div class="ds-page">
    <h1 class="ds-page-title">操作审计</h1>
    <p class="ds-page-sub">MCP 工具调用与关键操作的留痕记录</p>

    <div class="ds-sheet">
      <div class="ds-toolbar">
        <el-select v-model="action" placeholder="操作类型" clearable style="width: 150px" @change="onActionChange">
          <el-option v-for="a in actions" :key="a" :label="a" :value="a" />
        </el-select>
        <el-button @click="load">查询</el-button>
        <span class="ds-spacer" />
      </div>
      <el-table :data="rows" stripe empty-text="暂无审计记录">
        <el-table-column prop="created_at" label="时间" width="180" />
        <el-table-column prop="username" label="用户" width="100" />
        <el-table-column prop="action" label="操作" width="110" />
        <el-table-column prop="object_type" label="类型" width="90" />
        <el-table-column prop="detail" label="对象" min-width="220" show-overflow-tooltip />
        <el-table-column label="结果" width="90">
          <template #default="{ row }">
            <el-tag :type="row.result === 'ok' ? 'success' : 'danger'" size="small">{{ row.result }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination style="margin-top: 12px; justify-content: flex-end"
                     layout="total, sizes, prev, pager, next" :total="total"
                     v-model:current-page="currentPage" v-model:page-size="pageSize"
                     :page-sizes="[10, 15, 20]" background
                     @size-change="load" @current-change="load" />
    </div>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import api from '../api'

const action = ref('')
const actions = ['read', 'search', 'describe', 'find_qa', 'record_qa', 'upload', 'download', 'delete', 'key_generate', 'key_revoke', 'write_doc', 'user_delete']
const rows = ref([])
const currentPage = ref(1)
const pageSize = ref(15)
const total = ref(0)
const pollTimer = ref(null)

async function load() {
  const params = { page: currentPage.value, page_size: pageSize.value }
  if (action.value) params.action = action.value
  const { data } = await api.get('/audit', { params })
  rows.value = data.items || []
  total.value = data.total ?? rows.value.length
}

function onActionChange() {
  currentPage.value = 1
  load()
}

onMounted(() => {
  load()
  pollTimer.value = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
})
</script>
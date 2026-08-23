<template>
  <div class="ds-page">
    <h1 class="ds-page-title">部门管理</h1>
    <p class="ds-page-sub">部门空间与共享区管理</p>

    <div class="ds-sheet">
      <div class="ds-toolbar">
        <el-button type="primary" @click="deptDialog = true">新建部门</el-button>
        <span class="ds-spacer" />
      </div>
      <el-table :data="rows" stripe empty-text="暂无部门空间">
        <el-table-column prop="name" label="部门" min-width="160" />
        <el-table-column label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="row.is_shared ? 'success' : 'info'" size="small">
              {{ row.is_shared ? '共享区' : '部门空间' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="doc_count" label="文档数" width="100" />
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-popconfirm :title="row.doc_count ? '部门下还有文档，无法删除' : '确认删除该部门？'"
                           @confirm="removeDept(row)">
              <template #reference><el-button link type="danger" size="small">删除</el-button></template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination style="margin-top: 12px; justify-content: flex-end"
                     layout="total, sizes, prev, pager, next" :total="total"
                     v-model:current-page="currentPage" v-model:page-size="pageSize"
                     :page-sizes="[10, 15, 20]" background
                     @size-change="load" @current-change="load" />
    </div>

    <!-- 新建部门弹窗 -->
    <el-dialog v-model="deptDialog" title="新建部门" width="420px">
      <el-form label-width="90px">
        <el-form-item label="部门名"><el-input v-model="deptForm.name" /></el-form-item>
        <el-form-item label="共享区">
          <el-switch v-model="deptForm.is_shared" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="deptDialog = false">取消</el-button>
        <el-button type="primary" @click="createDept">提交</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const rows = ref([])
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(15)
const deptDialog = ref(false)
const deptForm = ref({ name: '', is_shared: false })
const pollTimer = ref(null)

// 服务端分页（M10）：与 Audit.vue 同款模式，page-sizes 10/15/20 默认 15
async function load() {
  const params = { page: currentPage.value, page_size: pageSize.value }
  const { data } = await api.get('/departments', { params })
  rows.value = data.items || []
  total.value = data.total ?? rows.value.length
}

async function createDept() {
  await api.post('/departments', deptForm.value)
  deptDialog.value = false
  deptForm.value = { name: '', is_shared: false }
  ElMessage.success('部门已创建')
  load()
}

async function removeDept(row) {
  await api.delete(`/departments/${row.id}`)
  ElMessage.success('已删除')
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
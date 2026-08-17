<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="spacer" />
        <el-upload :show-file-list="false" :http-request="doUpload" :disabled="!dept">
          <el-button type="primary">上传文档</el-button>
        </el-upload>
      </div>
      <el-table :data="visibleDocs" stripe empty-text="还没有文档，点击右上角「上传文档」开始">
        <el-table-column prop="path" label="名称" min-width="220" />
        <el-table-column prop="format" label="格式" width="80" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'ready' ? 'success' : 'info'">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="大小" width="100">
          <template #default="{ row }">{{ fmtBytes(row.size_bytes) }}</template>
        </el-table-column>
        <el-table-column prop="updated_at" label="更新时间" width="170" />
        <el-table-column label="可导出" width="90">
          <template #default="{ row }">
            <el-switch :model-value="row.is_exportable" @change="(v) => toggleExport(row, v)"
                       inline-prompt active-text="开" inactive-text="关" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button link type="primary" @click="download(row)">下载</el-button>
            <el-popconfirm title="删除后 agent 将无法读取该文档，且不可恢复" @confirm="remove(row)">
              <template #reference><el-button link type="danger">删除</el-button></template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const depts = ref([])
const dept = ref('')
const docs = ref([])

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}
function statusText(s) { return { ready: '就绪', pending: '处理中', failed: '失败' }[s] || s }

async function load() {
  const [{ data: docsData }, { data: deptRows }] = await Promise.all([
    api.get('/docs'),
    api.get('/departments'),
  ])
  docs.value = docsData
  depts.value = deptRows
}

const visibleDocs = computed(() =>
  dept.value ? docs.value.filter((d) => d.dept === dept.value) : docs.value,
)

async function doUpload({ file }) {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('dept', dept.value)
  fd.append('path', file.name)
  await api.post('/upload', fd)
  ElMessage.success('上传成功')
  load()
}

async function toggleExport(row, val) {
  await api.patch(`/docs/${row.id}`, { is_exportable: val })
  row.is_exportable = val
  ElMessage.success(val ? '已开启可导出（agent 可将原始内容用于生成文档）' : '已关闭可导出')
}

async function remove(row) {
  await api.delete(`/docs/${row.id}`)
  ElMessage.success('已删除')
  load()
}

async function download(row) {
  const res = await api.get(`/docs/${row.id}/download`, { responseType: 'blob' })
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = row.original_name || row.path.split('/').pop()
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success('已开始下载')
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 12px; margin-bottom: 14px; }
.spacer { flex: 1; }
</style>

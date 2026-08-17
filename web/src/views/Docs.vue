<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="spacer" />
        <input ref="dirInput" type="file" webkitdirectory multiple hidden @change="onDirSelected" />
        <el-button :disabled="!dept" @click="dirInput.click()">选择文件夹</el-button>
        <el-button type="primary" :disabled="!dept || !pendingFiles.length || uploading"
                   :loading="uploading" @click="uploadBatch">
          上传 {{ pendingFiles.length }} 个文件
        </el-button>
      </div>
      <div v-if="skipped.length" style="color: #e6a23c; font-size: 13px; margin-bottom: 10px">
        已跳过 {{ skipped.length }} 个不支持的文件：{{ skipped.slice(0, 5).join('、') }}{{ skipped.length > 5 ? ' 等' : '' }}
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
      <el-card v-if="pendingFiles.length || results.length" style="margin-top: 16px">
        <template #header>
          本次上传
          <el-progress v-if="uploading" :percentage="progress" style="margin-top: 6px" />
        </template>
        <el-table :data="results.length ? results : pendingFiles" size="small" max-height="320">
          <el-table-column prop="path" label="文件" min-width="260" />
          <el-table-column label="大小" width="100">
            <template #default="{ row }">{{ fmtBytes(row.size ?? row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="180">
            <template #default="{ row }">
              <el-tag v-if="!results.length" type="info">待上传</el-tag>
              <el-tag v-else :type="row.status === 'ready' ? 'success' : (row.error ? 'danger' : 'info')">
                {{ row.status === 'ready' ? '就绪' : (row.error || statusText(row.status)) }}
              </el-tag>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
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

const dirInput = ref(null)
const pendingFiles = ref([])  // {raw, path, size}
const skipped = ref([])
const results = ref([])
const uploading = ref(false)
const progress = ref(0)
// 与后端 TEXT_FORMATS + pipeline._HANDLERS 一致；图片（PaddleOCR 未装）不属"能解析"
const SUPPORTED = new Set(['txt', 'md', 'pdf', 'docx', 'pptx', 'xlsx', 'doc', 'ppt', 'xls'])

function onDirSelected(e) {
  const files = Array.from(e.target.files || [])
  const pending = []
  const skip = []
  for (const f of files) {
    const ext = (f.name.split('.').pop() || '').toLowerCase()
    if (SUPPORTED.has(ext)) {
      pending.push({ raw: f, path: f.webkitRelativePath || f.name, size: f.size })
    } else {
      skip.push(f.webkitRelativePath || f.name)
    }
  }
  pendingFiles.value = pending
  skipped.value = skip
  results.value = []
  e.target.value = ''  // 允许再次选择同一文件夹
}

async function uploadBatch() {
  const fd = new FormData()
  fd.append('dept', dept.value)
  for (const p of pendingFiles.value) fd.append('file', p.raw, p.path)
  uploading.value = true
  progress.value = 0
  try {
    const { data } = await api.post('/upload', fd, {
      onUploadProgress: (e) => {
        progress.value = e.total ? Math.round((e.loaded * 100) / e.total) : 0
      },
    })
    results.value = data
    ElMessage.success(`已提交 ${data.length} 个文件`)
    load()
  } finally {
    uploading.value = false
  }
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

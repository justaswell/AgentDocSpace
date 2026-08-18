<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="spacer" />
        <el-input v-model="keyword" placeholder="搜索文件名" clearable style="width: 200px"
                  @keyup.enter="search" @clear="search" />
        <el-button @click="search">搜索</el-button>
        <el-button type="primary" plain @click="openWiki">WIKI</el-button>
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
      <el-tree :data="treeData" node-key="key" default-expand-all
               :expand-on-click-node="false" empty-text="还没有文档，点击右上角「选择文件夹」上传">
        <template #default="{ data }">
          <div v-if="data.doc" class="doc-node">
            <span class="doc-name">{{ data.doc.path }}</span>
            <el-tag size="small" :type="data.doc.status === 'ready' ? 'success' : 'info'">
              {{ statusText(data.doc.status) }}
            </el-tag>
            <span class="doc-meta">{{ data.doc.format }} · {{ fmtBytes(data.doc.size_bytes) }} · {{ data.doc.updated_at }}</span>
            <span class="doc-actions">
              <el-switch :model-value="data.doc.is_exportable" size="small"
                         @change="(v) => toggleExport(data.doc, v)" />
              <el-button link type="primary" size="small" @click.stop="download(data.doc)">下载</el-button>
              <el-popconfirm title="删除后 agent 将无法读取该文档，且不可恢复" @confirm="remove(data.doc)">
                <template #reference><el-button link type="danger" size="small" @click.stop>删除</el-button></template>
              </el-popconfirm>
            </span>
          </div>
          <span v-else class="dir-node">📁 {{ data.label }}</span>
        </template>
      </el-tree>
      <el-pagination v-if="total > pageSize" style="margin-top: 12px" layout="prev, pager, next, total"
                     :total="total" :page-size="pageSize" v-model:current-page="currentPage"
                     @current-change="load" />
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

    <!-- llmwiki 知识库构建弹窗 -->
    <el-dialog v-model="wikiVisible" title="构建知识库（llmwiki）" width="720px">
      <el-form label-width="130px" label-position="left">
        <el-form-item label="部门" required>
          <el-select v-model="wiki.dept" placeholder="选择部门" style="width: 100%">
            <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="知识库主题">
          <el-input v-model="wiki.topic" placeholder="如：合同知识库" />
        </el-form-item>
        <el-form-item label="分类框架">
          <el-input v-model="wiki.categories" type="textarea" :rows="2"
                    placeholder="每类一个，用 / 或换行分隔" />
        </el-form-item>
        <el-form-item label="提炼内容要求">
          <el-input v-model="wiki.extraction" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item>
          <el-button @click="restoreWikiDefaults">恢复默认</el-button>
          <el-button type="primary" :disabled="!wiki.dept" @click="genWikiPrompt">生成提示词</el-button>
        </el-form-item>
        <el-form-item v-if="wikiPrompt" label="提示词">
          <el-input v-model="wikiPrompt" type="textarea" :rows="12" readonly class="wiki-prompt-input" />
        </el-form-item>
        <el-form-item v-if="wikiPrompt">
          <el-button type="primary" @click="copyWikiPrompt">复制提示词</el-button>
          <el-button @click="downloadSkill">下载适配版 llmwiki skill ⬇</el-button>
        </el-form-item>
      </el-form>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'
import { DEFAULT_CATEGORIES, DEFAULT_EXTRACTION, PROMPT_TEMPLATE } from './wikiPrompt'

const depts = ref([])
const dept = ref('')
const docs = ref([])
const keyword = ref('')
const currentPage = ref(1)
const pageSize = 10
const total = ref(0)

// ---- llmwiki《WIKI》弹窗 ----
const wikiVisible = ref(false)
const wikiPrompt = ref('')
const wiki = ref({ dept: '', topic: '', categories: DEFAULT_CATEGORIES, extraction: DEFAULT_EXTRACTION })

function openWiki() {
  wikiPrompt.value = ''
  wiki.value = { dept: dept.value || (depts.value[0]?.name ?? ''), topic: '',
                 categories: DEFAULT_CATEGORIES, extraction: DEFAULT_EXTRACTION }
  wikiVisible.value = true
}

function restoreWikiDefaults() {
  wiki.value.categories = DEFAULT_CATEGORIES
  wiki.value.extraction = DEFAULT_EXTRACTION
  ElMessage.success('已恢复默认值')
}

function genWikiPrompt() {
  const w = wiki.value
  const deptName = depts.value.find((d) => d.name === w.dept)?.name ?? w.dept
  wikiPrompt.value = PROMPT_TEMPLATE
    .replaceAll('${department}', deptName)
    .replaceAll('${topic}', (w.topic || '').trim() || '未命名知识库')
    .replaceAll('${categories}', (w.categories || '').trim() || DEFAULT_CATEGORIES)
    .replaceAll('${extraction}', (w.extraction || '').trim() || DEFAULT_EXTRACTION)
}

function copyWikiPrompt() {
  // 三层降级：① Clipboard API（安全上下文：HTTPS/localhost）→ ② execCommand（http://IP 部署环境）→ ③ 自动全选 + 提示 Ctrl+C
  const text = wikiPrompt.value
  const ok = () => ElMessage.success('已复制提示词，粘贴给本地 agent 执行')
  const fallback = () => {
    try {
      const tmp = document.createElement('textarea')
      tmp.value = text
      tmp.style.cssText = 'position:fixed;opacity:0'
      document.body.appendChild(tmp)
      tmp.select()
      const done = document.execCommand('copy')
      document.body.removeChild(tmp)
      if (done) return ok()
    } catch { /* 继续兜底 */ }
    const input = document.querySelector('.wiki-prompt-input textarea')
    if (input) input.select()
    ElMessage.warning('复制失败，已帮你全选提示词，请按 Ctrl+C 复制')
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(ok).catch(fallback)
  } else {
    fallback()
  }
}

function downloadSkill() {
  const a = document.createElement('a')
  a.href = '/docspace-llmwiki-skill.zip'
  a.download = 'docspace-llmwiki-skill.zip'
  a.click()
  ElMessage.success('已开始下载适配版 skill 包')
}

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}
function statusText(s) { return { ready: '就绪', pending: '处理中', failed: '失败' }[s] || s }

async function load() {
  const params = { page: currentPage.value, page_size: pageSize, keyword: keyword.value || undefined }
  const [{ data: docsData }, { data: deptRows }] = await Promise.all([
    api.get('/docs', { params }),
    api.get('/departments'),
  ])
  docs.value = docsData.items || []
  total.value = docsData.total ?? docs.value.length
  depts.value = deptRows
}

function search() {
  currentPage.value = 1
  load()
}

// 树形数据：部门为一级节点，path 按 / 分段展开子目录，叶子 = 文档
const treeData = computed(() => {
  const map = new Map()
  const roots = []
  for (const item of docs.value) {
    const segs = [item.dept, ...item.path.split('/')]
    let parent = roots
    let key = ''
    for (let i = 0; i < segs.length; i++) {
      key = key ? `${key}/${segs[i]}` : segs[i]
      let node = map.get(key)
      if (!node) {
        node = { key, label: segs[i], children: [], doc: null }
        map.set(key, node)
        parent.push(node)
      }
      if (i === segs.length - 1) node.doc = item
      parent = node.children
    }
  }
  return roots
})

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
    currentPage.value = 1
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
.doc-node { display: flex; align-items: center; gap: 8px; width: 100%; padding-right: 8px; }
.doc-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.doc-meta { color: #909399; font-size: 12px; white-space: nowrap; }
.doc-actions { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
.dir-node { color: #606266; font-size: 13px; }
:deep(.el-tree-node__content) { height: 34px; }
</style>

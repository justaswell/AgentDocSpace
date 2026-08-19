<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px" @change="load">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="spacer" />
        <el-input v-model="keyword" placeholder="搜索文件名" clearable style="width: 200px"
                  @keyup.enter="search" @clear="search" />
        <el-button @click="search">搜索</el-button>
        <el-button type="primary" plain @click="openWiki">WIKI</el-button>
        <input ref="dirInput" type="file" webkitdirectory multiple hidden @change="onDirSelected" />
        <input ref="fileInput" type="file" multiple hidden @change="onFileSelected" />
        <el-button :disabled="!dept" @click="dirInput.click()">选择文件夹</el-button>
        <el-button :disabled="!dept" @click="fileInput.click()">选择文件</el-button>
        <el-button type="primary" :disabled="!dept || !pendingFiles.length || uploading"
                   :loading="uploading" @click="uploadBatch">
          上传 {{ pendingFiles.length }} 个文件
        </el-button>
        <!-- R2 改动 11：全选/取消全选（勾选全部叶子文档） -->
        <el-button :disabled="!docs.length" @click="toggleSelectAll">
          {{ allSelected ? '取消全选' : '全选' }}
        </el-button>
        <!-- R2 改动 11：多选批量操作（仅叶子文档可勾选） -->
        <el-popconfirm v-if="checkedDocs.length"
                       :title="`确认删除选中的 ${checkedDocs.length} 篇文档？删除后 agent 无法读取且不可恢复`"
                       @confirm="batchDelete">
          <template #reference><el-button type="danger" plain :disabled="uploading">批量删除（{{ checkedDocs.length }}）</el-button></template>
        </el-popconfirm>
        <el-button v-if="checkedDocs.length" type="warning" plain
                   :disabled="uploading || anyProcessing || !visionConfigured"
                   :title="!visionConfigured ? '请先在系统设置中配置视觉 API' : ''"
                   @click="batchTranscribe">
          深度解析（{{ checkedDocs.length }}）
        </el-button>
        <!-- R2 改动 11：一键清空当前筛选部门（强确认防误删） -->
        <el-button type="danger" :disabled="!dept || uploading" @click="clearDept">清空部门</el-button>
      </div>
      <div v-if="skipped.length" style="color: #e6a23c; font-size: 13px; margin-bottom: 10px">
        已跳过 {{ skipped.length }} 个不支持的文件：{{ skipped.slice(0, 5).join('、') }}{{ skipped.length > 5 ? ' 等' : '' }}
      </div>
      <el-tree ref="treeRef" :data="treeData" node-key="key" default-expand-all
               show-checkbox check-strictly :props="{ disabled: 'disabled' }"
               :expand-on-click-node="false" empty-text="还没有文档，点击右上角「选择文件夹」或「选择文件」上传"
               @check="onCheck">
        <template #default="{ data }">
          <div v-if="data.doc" class="doc-node">
            <!-- M10：图片格式文档行内缩略图（点击打开预览面板） -->
            <el-image v-if="data.doc.thumb_url" :src="assetUrl(data.doc.thumb_url)"
                      fit="cover" class="doc-thumb" @click.stop="preview(data.doc)" />
            <span class="doc-name">{{ data.doc.path }}</span>
            <el-tag size="small" :type="data.doc.status === 'ready' ? 'success' : 'info'">
              {{ statusText(data.doc.status) }}
            </el-tag>
            <span class="doc-meta">{{ data.doc.format }} · {{ fmtBytes(data.doc.size_bytes) }} · {{ data.doc.updated_at }}</span>
            <span class="doc-actions">
              <el-switch :model-value="data.doc.is_exportable" size="small"
                         @change="(v) => toggleExport(data.doc, v)" />
              <!-- R3：行内深度解析（VLM 语义层；OCR 文字层已随上传全自动） -->
              <el-button v-if="canTranscribe(data.doc)" link type="warning" size="small"
                         :disabled="anyProcessing" @click.stop="transcribeOne(data.doc)">深度解析</el-button>
              <el-button link type="primary" size="small" @click.stop="preview(data.doc)">预览</el-button>
              <el-button link type="primary" size="small" @click.stop="download(data.doc)">下载</el-button>
              <el-popconfirm title="删除后 agent 将无法读取该文档，且不可恢复" @confirm="remove(data.doc)">
                <template #reference><el-button link type="danger" size="small" @click.stop>删除</el-button></template>
              </el-popconfirm>
            </span>
          </div>
          <span v-else class="dir-node">📁 {{ data.label }}</span>
        </template>
      </el-tree>
      <el-card v-if="pendingFiles.length || results.length" style="margin-top: 16px">>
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

    <!-- M10 文档图片预览面板：图片文档 = 原图 + VLM 转述文本；普通文档 = 内嵌图缩略图网格 -->
    <el-dialog v-model="previewVisible" :title="previewTitle" width="860px" top="6vh">
      <div v-if="previewLoading" class="preview-loading">加载中…</div>
      <template v-else>
        <!-- 图片格式文档：原图 + 转述文本视图 -->
        <template v-if="previewIsImageDoc">
          <div class="preview-grid">
            <img v-if="previewAssets.length" :src="assetUrl(previewAssets[0].url)" class="preview-img" alt="原图" />
            <el-empty v-else description="无图片资源" :image-size="60" />
          </div>
          <div class="preview-text">
            <div class="preview-text-head">VLM 转述文本（视觉模型解读，非原文；关键信息请核对原图）</div>
            <pre class="preview-pre">{{ previewText || '（文档无转述文本）' }}</pre>
          </div>
        </template>
        <!-- 普通文档：内嵌图缩略图网格，点击放大 -->
        <template v-else>
          <div v-if="previewAssets.length" class="preview-grid">
            <div v-for="a in previewAssets" :key="a.index" class="thumb-cell">
              <el-image :src="assetUrl(a.url)" :preview-src-list="previewSrcList" :initial-index="a.index - 1"
                        preview-teleported fit="contain" class="thumb-img" />
              <div class="thumb-meta">#{{ a.index }} · {{ a.format }} · {{ fmtBytes(a.size_bytes) }}</div>
            </div>
          </div>
          <el-empty v-else description="该文档未提取到内嵌图片（扫描件 PDF 页图请用 describe）" :image-size="80" />
        </template>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api, { assetUrl } from '../api'
import { DEFAULT_CATEGORIES, DEFAULT_EXTRACTION, PROMPT_TEMPLATE } from './wikiPrompt'

const depts = ref([])
const dept = ref('')
const docs = ref([])
const keyword = ref('')
const visionConfigured = ref(null)  // null=未加载；true/false=已加载

// ---- R2 改动 11：多选批量操作 + processing 轮询 ----
const treeRef = ref(null)
const checkedDocIds = ref([])
const checkedDocs = computed(() => docs.value.filter((d) => checkedDocIds.value.includes(d.id)))
const anyProcessing = computed(() => docs.value.some((d) => d.status === 'processing'))
let fastPollTimer = null   // 3s fast polling (processing docs)
let slowPollTimer = null   // 10s slow polling (idle auto-refresh)

function onCheck() {
  checkedDocIds.value = (treeRef.value?.getCheckedNodes() || [])
    .filter((n) => n.doc).map((n) => n.doc.id)
}

// R2：全选/取消全选——勾选全部叶子文档节点（目录节点 disabled 不可勾选）
const allDocKeys = computed(() => {
  const keys = []
  const walk = (nodes) => {
    for (const n of nodes) {
      if (n.doc) keys.push(n.key)
      if (n.children?.length) walk(n.children)
    }
  }
  walk(treeData.value)
  return keys
})
const allSelected = computed(() => allDocKeys.value.length > 0
  && checkedDocIds.value.length === allDocKeys.value.length)

function toggleSelectAll() {
  if (!treeRef.value) return
  treeRef.value.setCheckedKeys(allSelected.value ? [] : allDocKeys.value)
  onCheck()  // setCheckedKeys 后同步勾选状态（幂等）
}

function canTranscribe(doc) {
  return visionConfigured.value === true && doc.status === 'pending'
    && (IMAGE_DOC_FORMATS.has(doc.format) || doc.has_assets)
}

async function transcribeOne(doc) {
  await api.post('/docs/transcribe', { doc_ids: [doc.id] })
  ElMessage.success('已提交深度解析，完成后自动就绪')
  load()
}

async function batchTranscribe() {
  const { data } = await api.post('/docs/transcribe', { doc_ids: checkedDocIds.value })
  if (data.note) {
    ElMessage.warning(data.note)
  } else if (data.skipped && data.skipped.length) {
    ElMessage.warning(`已跳过 ${data.skipped.length} 个无图片内容的文档`)
  } else {
    ElMessage.success(`已提交 ${data.processing?.length || 0} 个文档深度解析，完成后自动就绪`)
  }
  load()
}

async function batchDelete() {
  const { data } = await api.post('/docs/batch-delete', { doc_ids: checkedDocIds.value })
  ElMessage.success(`已删除 ${data.deleted} 个${data.failed ? `，${data.failed} 个失败` : ''}`)
  load()
}

async function clearDept() {
  const dep = depts.value.find((d) => d.name === dept.value)
  const count = docs.value.filter((d) => d.dept === dept.value).length
  try {
    await ElMessageBox.confirm(
      `将删除部门「${dept.value}」下的全部 ${count} 篇文档（含图片资产），且不可恢复。确定清空？`,
      '清空部门', { type: 'warning', confirmButtonText: '确定清空', cancelButtonText: '取消' })
  } catch { return }
  const { data } = await api.post(`/departments/${dep.id}/docs/clear`)
  ElMessage.success(`已清空 ${data.deleted} 篇文档`)
  load()
}

function scheduleFastPoll() {
  if (fastPollTimer) return
  stopSlowPoll()
  fastPollTimer = setInterval(() => { load() }, 3000)
}

function stopFastPoll() {
  if (fastPollTimer) { clearInterval(fastPollTimer); fastPollTimer = null }
}

function scheduleSlowPoll() {
  if (slowPollTimer) return
  stopFastPoll()
  slowPollTimer = setInterval(() => { load() }, 10000)
}

function stopSlowPoll() {
  if (slowPollTimer) { clearInterval(slowPollTimer); slowPollTimer = null }
}

function stopAllPoll() {
  stopFastPoll()
  stopSlowPoll()
}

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
  // dept：部门过滤（不传 = 全部可见部门）；keyword：文件名模糊搜索
  const params = { keyword: keyword.value || undefined, dept: dept.value || undefined }
  const [{ data: docsData }, { data: deptRows }] = await Promise.all([
    api.get('/docs', { params }),
    api.get('/departments'),
  ])
  // 不分页：/api/admin/docs 不传 page 时返回全量平铺数组（树形一次渲染完整目录）
  docs.value = Array.isArray(docsData) ? docsData : (docsData.items || [])
  depts.value = deptRows
  onCheck()  // 数据刷新后同步勾选状态（load 可能删除了文档）
  // R2 改动 11：有 processing 行时 3s 轮询，全部非 processing 停止
  if (anyProcessing.value) scheduleFastPoll()
  else scheduleSlowPoll()
}

function search() {
  load()
}

// 树形数据：部门为一级节点，path 按 / 分段展开子目录，叶子 = 文档
// R2：目录节点 disabled（勾选仅叶子生效，配合 show-checkbox + check-strictly）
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
      if (i === segs.length - 1) {
        node.doc = item
      } else if (!node.disabled) {
        node.disabled = true  // 目录节点禁勾选（仅叶子文档可选）
      }
      parent = node.children
    }
  }
  return roots
})

const dirInput = ref(null)
const fileInput = ref(null)
const pendingFiles = ref([])  // {raw, path, size}
const skipped = ref([])
const results = ref([])
const uploading = ref(false)
const progress = ref(0)
// 与后端 TEXT_FORMATS + pipeline._HANDLERS 一致；M10 起图片格式（png/jpg 等）
// 上传即 VLM 转述，属"能解析"——支持上传
const SUPPORTED = new Set(['txt', 'md', 'pdf', 'docx', 'pptx', 'xlsx', 'doc', 'ppt', 'xls',
                           'png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'tiff'])

// ---- M10 文档图片预览 ----
const IMAGE_DOC_FORMATS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'tiff'])
const previewVisible = ref(false)
const previewTitle = ref('')
const previewLoading = ref(false)
const previewIsImageDoc = ref(false)
const previewAssets = ref([])
const previewText = ref('')
const previewSrcList = computed(() => previewAssets.value.map((a) => assetUrl(a.url)))

async function preview(doc) {
  previewVisible.value = true
  previewTitle.value = `${doc.dept}/${doc.path}`
  previewLoading.value = true
  previewIsImageDoc.value = IMAGE_DOC_FORMATS.has(doc.format)
  previewAssets.value = []
  previewText.value = ''
  try {
    // 签名 URL 10 分钟时效：每次打开预览重新拉取（不做前端续签）
    const [{ data: assets }, { data: view }] = await Promise.all([
      api.get(`/docs/${doc.id}/assets`),
      api.get(`/docs/${doc.id}/view`),
    ])
    previewAssets.value = Array.isArray(assets) ? assets : []
    previewText.value = (view && view.content) || ''
  } finally {
    previewLoading.value = false
  }
}

function onDirSelected(e) {
  const files = Array.from(e.target.files || [])
  collectFiles(files, (f) => f.webkitRelativePath || f.name)
  e.target.value = ''  // 允许再次选择同一文件夹
}

// R2 改动 11：单文件多选上传——path = 文件名（与文件夹上传共用 pendingFiles/uploadBatch 流程）
function onFileSelected(e) {
  collectFiles(Array.from(e.target.files || []), (f) => f.name)
  e.target.value = ''
}

function collectFiles(files, pathOf) {
  const pending = []
  const skip = []
  for (const f of files) {
    const ext = (f.name.split('.').pop() || '').toLowerCase()
    if (SUPPORTED.has(ext)) {
      pending.push({ raw: f, path: pathOf(f), size: f.size })
    } else {
      skip.push(pathOf(f))
    }
  }
  pendingFiles.value = pending
  skipped.value = skip
  results.value = []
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

onMounted(async () => {
  try {
    const { data } = await api.get('/settings')
    visionConfigured.value = data.vision_api_key_set
  } catch { /* ignore */ }
  load()
})
onBeforeUnmount(stopAllPoll)
</script>

<style scoped>
.toolbar { display: flex; gap: 12px; margin-bottom: 14px; }
.spacer { flex: 1; }
.doc-node { display: flex; align-items: center; gap: 8px; width: 100%; padding-right: 8px; }
.doc-thumb { width: 36px; height: 36px; border: 1px solid #e4e7ed; border-radius: 4px; cursor: pointer; flex-shrink: 0; }
.doc-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.doc-meta { color: #909399; font-size: 12px; white-space: nowrap; }
.doc-actions { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
.dir-node { color: #606266; font-size: 13px; }
:deep(.el-tree-node__content) { height: 34px; }
.preview-loading { padding: 40px; text-align: center; color: #909399; }
.preview-grid { display: flex; flex-wrap: wrap; gap: 12px; justify-content: center; }
.preview-img { max-width: 100%; max-height: 420px; border: 1px solid #e4e7ed; border-radius: 4px; }
.thumb-cell { width: 180px; text-align: center; }
.thumb-img { width: 180px; height: 140px; border: 1px solid #e4e7ed; border-radius: 4px; }
.thumb-meta { font-size: 12px; color: #909399; margin-top: 4px; }
.preview-text { margin-top: 16px; }
.preview-text-head { font-size: 13px; color: #e6a23c; margin-bottom: 8px; }
.preview-pre { white-space: pre-wrap; background: #f5f7fa; padding: 12px; border-radius: 4px; max-height: 300px; overflow: auto; font-size: 13px; }
</style>

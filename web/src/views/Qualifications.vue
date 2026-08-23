<template>
  <div class="ds-page qualifications-page">
    <h1 class="ds-page-title">资质库</h1>
    <p class="ds-page-sub">由文档图片归集生成的资质清单，支持人工编辑与重新归集</p>

    <div class="ds-sheet">
      <!-- 工具栏：筛选（左）+ 操作（右）单行布局 -->
      <div class="ds-toolbar">
        <div class="ds-btn-group">
          <el-select v-model="filters.category" clearable placeholder="类别" style="width: 120px"
                     @change="load()">
            <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
          </el-select>
          <el-input v-model="filters.keyword" placeholder="名称关键词" clearable style="width: 180px"
                     @keyup.enter="load()">
            <template #append>
              <el-button @click="load()">搜索</el-button>
            </template>
          </el-input>
          <el-select v-model="recollectDept" clearable placeholder="归集部门（默认全部）"
                     style="width: 200px">
            <el-option v-for="d in depts" :key="d.id" :label="d.name + ' (' + (d.doc_count ?? 0) + ')'" :value="d.name" />
          </el-select>
        </div>
        <span class="ds-spacer" />
        <div class="ds-btn-group">
          <el-button type="primary" @click="showUpload = true">手动上传资质</el-button>
          <el-button @click="openMembers()">成员管理</el-button>
          <el-button @click="openDocsTree()">多选归集</el-button>
          <el-button type="primary" :loading="recollecting" @click="recollect()">重新归集</el-button>
        </div>
      </div>

      <!-- 归集进度条 -->
      <div v-if="recollectStatus.running" class="recollect-bar">
        <div class="recollect-bar-text">
          <span class="recollect-title">正在归集</span>
          <span class="ds-pill">文档 {{ recollectStatus.done }} / {{ recollectStatus.total }}</span>
          <span v-if="recollectStatus.total_images > 0" class="ds-pill">
            页 {{ recollectStatus.done_images }} / {{ recollectStatus.total_images }}
          </span>
          <span v-if="recollectStatus.current" class="recollect-current">{{ recollectStatus.current }}</span>
        </div>
        <el-progress :percentage="recollectPercent" :stroke-width="6" class="recollect-progress" />
        <div class="recollect-stop">
          <el-button type="danger" size="small" :loading="stopping" @click="stopRecollect">停止归集</el-button>
        </div>
      </div>
      <div v-if="recollectDone" class="recollect-done">
        归集已完成
      </div>

      <!-- 表格批量操作栏 -->
      <div v-if="items.length || selectedIds.length" class="qual-table-actions">
        <span class="qual-count" v-if="selectedIds.length">已选 {{ selectedIds.length }} 项</span>
        <el-button v-if="items.length" size="small" @click="toggleSelectAll">
          {{ allSelected ? '取消全选' : '全选' }}
        </el-button>
        <el-button v-if="selectedIds.length" size="small" type="danger" plain @click="batchDelete">
          批量删除（{{ selectedIds.length }}）
        </el-button>
      </div>

      <el-table :data="items" v-loading="loading" @selection-change="onSelectionChange" ref="qualTable">
        <el-table-column type="selection" width="40" />
        <el-table-column label="图片" width="70">
          <template #default="{ row }">
            <el-button v-if="row.thumb_url" link type="primary" size="small" @click="viewImage(row)">预览</el-button>
            <el-button v-else link type="info" size="small" @click="noImage(row)">预览</el-button>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="160" />
        <el-table-column prop="category" label="类别" width="100">
          <template #default="{ row }"><el-tag>{{ row.category }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="domain" label="领域" width="120" />
        <el-table-column prop="source" label="来源" min-width="180" />
        <el-table-column label="有效期" width="130">
          <template #default="{ row }">
            <el-tag v-if="row.expired" type="danger">已过期</el-tag>
            <span v-if="row.valid_until" :class="{ 'expired-text': row.expired }">{{ row.valid_until }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="160">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="view(row)">详情</el-button>
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" size="small" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > pageSize" layout="total, prev, pager, next, sizes"
                     :total="total" :page-size="pageSize" :current-page="page"
                     @current-change="p => { page = p; load() }"
                     @size-change="s => { pageSize = s; load() }" />
    </div>

    <!-- 详情 -->
    <el-dialog v-model="showDetail" title="资质详情" width="640px">
      <el-image v-if="detail.thumb_url" :src="assetUrl(detail.thumb_url)" :preview-src-list="[assetUrl(detail.thumb_url)]" preview-teleported fit="contain" style="max-height:300px; cursor: pointer" />
      <el-descriptions :column="1" border style="margin-top:12px">
        <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
        <el-descriptions-item label="类别">{{ detail.category }}</el-descriptions-item>
        <el-descriptions-item label="领域">{{ detail.domain || '—' }}</el-descriptions-item>
        <el-descriptions-item label="机构">{{ detail.org || '—' }}</el-descriptions-item>
        <el-descriptions-item label="有效期">{{ detail.valid_until || '—' }}</el-descriptions-item>
        <el-descriptions-item label="描述">{{ detail.description || '—' }}</el-descriptions-item>
        <el-descriptions-item label="来源">{{ detail.source }}</el-descriptions-item>
        <el-descriptions-item v-if="detail.edited_fields" label="人工编辑">{{ detail.edited_fields }}</el-descriptions-item>
      </el-descriptions>
      <div v-if="detail.details" class="detail-md">
        <div class="detail-md-title">关键信息</div>
        <div v-html="renderMarkdown(detail.details)" />
      </div>
    </el-dialog>

    <!-- 编辑 -->
    <el-dialog v-model="showEdit" title="编辑资质" width="560px" @closed="resetEdit()">
      <el-form label-width="80px">
        <el-form-item label="名称"><el-input v-model="editForm.name" /></el-form-item>
        <el-form-item label="类别">
          <el-select v-model="editForm.category" style="width:100%">
            <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="领域"><el-input v-model="editForm.domain" /></el-form-item>
        <el-form-item label="机构"><el-input v-model="editForm.org" /></el-form-item>
        <el-form-item label="有效期">
          <el-date-picker v-model="editForm.valid_until" type="date" value-format="YYYY-MM-DD" style="width:100%" />
        </el-form-item>
        <el-form-item label="描述"><el-input v-model="editForm.description" type="textarea" :rows="2" /></el-form-item>
        <el-form-item label="关键信息">
          <el-input v-model="editForm.details" type="textarea" :rows="6"
                    placeholder="markdown 格式，如：&#10;- 统一社会信用代码: xxx&#10;- 登记号: xxx" />
        </el-form-item>
      </el-form>
      <el-alert title="编辑过的字段在重新归集时不会被机器结果覆盖（人工编辑优先）" type="info" :closable="false" style="margin-bottom:4px" />
      <template #footer>
        <el-button @click="showEdit = false">取消</el-button>
        <el-button type="primary" :loading="editing" @click="submitEdit()">保存</el-button>
      </template>
    </el-dialog>

    <!-- 手动上传（传图 → 解析预填 → 编辑 → 提交） -->
    <el-dialog v-model="showUpload" title="手动上传资质" width="520px" @closed="resetUpload()">
      <el-upload drag :auto-upload="false" :limit="1" accept="image/*"
                 :on-change="onUploadFile">
        <el-icon><UploadFilled /></el-icon>
        <div>拖拽或点击选择资质图片</div>
      </el-upload>
      <el-form label-width="70px" style="margin-top:16px">
        <el-form-item label="名称"><el-input v-model="uploadForm.name" /></el-form-item>
        <el-form-item label="类别">
          <el-select v-model="uploadForm.category">
            <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="领域"><el-input v-model="uploadForm.domain" /></el-form-item>
        <el-form-item label="机构"><el-input v-model="uploadForm.org" /></el-form-item>
        <el-form-item label="有效期"><el-date-picker v-model="uploadForm.valid_until" type="date"
                                                      value-format="YYYY-MM-DD" /></el-form-item>
        <el-form-item label="描述"><el-input v-model="uploadForm.description" /></el-form-item>
        <el-form-item label="关键信息"><el-input v-model="uploadForm.details" type="textarea" :rows="4" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showUpload = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload()">提交</el-button>
      </template>
    </el-dialog>

    <!-- 成员管理 -->
    <el-dialog v-model="showMembers" title="资质库成员管理" width="520px">
      <el-alert title="admin / vendor / dept_admin 角色默认拥有权限；此处按人额外授权" type="info" :closable="false" style="margin-bottom:12px" />
      <el-table :data="members" max-height="360">
        <el-table-column prop="username" label="用户" />
        <el-table-column prop="role" label="角色" width="110" />
        <el-table-column label="授权" width="120">
          <template #default="{ row }">
            <el-switch :model-value="row.is_member" @change="v => toggleMember(row, v)" />
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 多选归集 -->
    <el-dialog v-model="showDocsTree" title="多选文档归集" width="560px">
      <el-alert title="勾选需要归集的文档（可跨部门多选），点击开始归集" type="info" :closable="false" style="margin-bottom:12px" />
      <el-tree ref="docsTreeRef" :data="docsTreeData" show-checkbox node-key="id" :props="{ label: 'name', children: 'children' }"
               :default-expand-all="false" style="max-height: 360px; overflow-y: auto" />
      <template #footer>
        <el-button @click="showDocsTree = false">取消</el-button>
        <el-button type="primary" :loading="recollecting" @click="recollectDocs()">开始归集</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, reactive, ref, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import api, { assetUrl } from '../api'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const loading = ref(false)
const filters = reactive({ category: '', keyword: '' })
const showDetail = ref(false)
const detail = ref({})
const showEdit = ref(false)
const editing = ref(false)
const editId = ref(null)
const editForm = reactive({ name: '', category: '营业执照', domain: '', org: '', valid_until: null, description: '', details: '' })
const showUpload = ref(false)
const uploading = ref(false)
const uploadFile = ref(null)
const uploadForm = reactive({ name: '', category: '营业执照', domain: '', org: '', valid_until: null, description: '', details: '' })
const showMembers = ref(false)
const members = ref([])
const depts = ref([])
const recollectDept = ref('')
const qualTable = ref(null)
const selectedIds = ref([])
const showDocsTree = ref(false)
const docsTreeData = ref([])
const docsTreeRef = ref(null)
const allSelected = computed(() => items.value.length > 0 && selectedIds.value.length === items.value.length)

function onSelectionChange(rows) {
  selectedIds.value = rows.map(r => r.id)
}

function toggleSelectAll() {
  qualTable.value?.toggleAllSelection()
}

async function batchDelete() {
  try {
    await ElMessageBox.confirm(`确认删除选中的 ${selectedIds.value.length} 条资质？`, '批量删除', { type: 'warning' })
  } catch { return }
  const { data } = await api.post('/qualifications/batch-delete', { ids: selectedIds.value })
  ElMessage.success(`已删除 ${data.deleted} 条${data.failed ? `，${data.failed} 条失败` : ''}`)
  selectedIds.value = []
  load()
}

// 归集进度
const recollecting = ref(false)
const recollectStatus = reactive({ running: false, total: 0, done: 0, current: '', total_images: 0, done_images: 0 })
const recollectDone = ref(false)
const recollectPercent = computed(() => {
  if (recollectStatus.total_images > 0) {
    return Math.round((recollectStatus.done_images / recollectStatus.total_images) * 100)
  }
  if (recollectStatus.total <= 0) return 0
  return Math.round((recollectStatus.done / recollectStatus.total) * 100)
})
const pollTimer = ref(null)
const stopping = ref(false)

async function stopRecollect() {
  try {
    await ElMessageBox.confirm('确定停止当前归集任务？已完成的资质不会丢失。', '停止归集', { type: 'warning' })
  } catch { return }
  stopping.value = true
  try {
    await api.post('/qualifications/recollect/stop')
    ElMessage.success('已发送停止信号，归集将在当前页处理完成后停止')
  } catch {
    ElMessage.error('停止失败，请稍后重试')
  } finally { stopping.value = false }
}

async function pollRecollectStatus() {
  try {
    const { data } = await api.get('/qualifications/recollect/status')
    Object.assign(recollectStatus, data)
    if (data.running) {
      recollecting.value = true
    } else if (recollecting.value) {
      // 刚刚完成
      recollecting.value = false
      recollectDone.value = true
      load()  // 刷新列表
    }
  } catch { /* ignore */ }
}

function startPoll() {
  stopPoll()
  pollTimer.value = setInterval(() => {
    pollRecollectStatus()
    load()
  }, 3000)
}

function stopPoll() {
  if (pollTimer.value) {
    clearInterval(pollTimer.value)
    pollTimer.value = null
  }
}

async function load() {
  loading.value = true
  try {
    const { data } = await api.get('/qualifications', {
      params: { page: page.value, page_size: pageSize.value, ...filters },
    })
    items.value = data.items || data
    total.value = data.total || 0
  } finally { loading.value = false }
}
function view(row) { detail.value = row; showDetail.value = true }

// 图片列：有图 → 打开详情弹窗预览原图；无图 → 提示重新解析
function viewImage(row) {
  detail.value = row
  showDetail.value = true
}
async function noImage(row) {
  await ElMessageBox.alert(
    `此文档没有被解析出图片，请尝试重新解析（资质「${row.name}」）。`,
    '提示', { confirmButtonText: '知道了' })
}

// —— 编辑 ——
function openEdit(row) {
  editId.value = row.id
  Object.assign(editForm, {
    name: row.name || '', category: row.category || '营业执照',
    domain: row.domain || '', org: row.org || '', valid_until: row.valid_until || null,
    description: row.description || '', details: row.details || '',
  })
  showEdit.value = true
}
function resetEdit() {
  editId.value = null
  Object.assign(editForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null, description: '', details: '' })
}
async function submitEdit() {
  if (!editForm.name.trim()) return ElMessage.warning('名称必填')
  editing.value = true
  try {
    await api.put(`/qualifications/${editId.value}`, { ...editForm })
    ElMessage.success('已保存，重新归集不会覆盖人工编辑的字段')
    showEdit.value = false
    load()
  } finally { editing.value = false }
}

// —— 极简 markdown 渲染（details 展示用，无外部依赖） ——
function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function inlineMd(s) {
  return escapeHtml(s)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
}
function renderMarkdown(md) {
  if (!md) return ''
  const lines = String(md).split(/\r?\n/)
  const html = []
  let inList = false
  const closeList = () => { if (inList) { html.push('</ul>'); inList = false } }
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '')
    if (!line.trim()) { closeList(); continue }
    const h = line.match(/^(#{1,4})\s+(.*)$/)
    if (h) { closeList(); html.push(`<div class="md-h">${inlineMd(h[2])}</div>`); continue }
    const li = line.match(/^[-*]\s+(.*)$/)
    if (li) {
      if (!inList) { html.push('<ul>'); inList = true }
      html.push(`<li>${inlineMd(li[1])}</li>`)
      continue
    }
    closeList()
    html.push(`<div class="md-line">${inlineMd(line)}</div>`)
  }
  closeList()
  return html.join('')
}
async function remove(row) {
  await ElMessageBox.confirm(`确定删除资质「${row.name}」？删除后重新归集不会恢复该条。`, '提示', { type: 'warning' })
  await api.delete(`/qualifications/${row.id}`)
  ElMessage.success('已删除')
  load()
}
async function recollect() {
  const scope = recollectDept.value ? `部门「${recollectDept.value}」` : '全部可见部门'
  await ElMessageBox.confirm(`重新归集会对${scope}的 ready 文档重新跑资质判断（逐页 LLM，耗时视文档量而定）。继续？`, '提示')
  const body = recollectDept.value ? { department: recollectDept.value } : {}
  recollecting.value = true
  recollectDone.value = false
  try {
    const { data } = await api.post('/qualifications/recollect', body)
    ElMessage.success(data.message || '归集已开始')
    startPoll()
  } catch (e) {
    recollecting.value = false
  }
}
async function onUploadFile(file) {
  uploadFile.value = file.raw
  const fd = new FormData()
  fd.append('file', file.raw)
  const { data } = await api.post('/qualifications/parse', fd)
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null, description: '', details: '' },
                data.prefilled || {})
}
function resetUpload() {
  uploadFile.value = null
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null, description: '', details: '' })
}
async function submitUpload() {
  if (!uploadFile.value) return ElMessage.warning('请先选择图片')
  if (!uploadForm.name) return ElMessage.warning('名称必填')
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', uploadFile.value)
    fd.append('name', uploadForm.name)
    fd.append('category', uploadForm.category)
    fd.append('domain', uploadForm.domain)
    fd.append('org', uploadForm.org)
    fd.append('valid_until', uploadForm.valid_until || '')
    fd.append('description', uploadForm.description || '')
    fd.append('details', uploadForm.details || '')
    await api.post('/qualifications', fd)
    ElMessage.success('已上传')
    showUpload.value = false
    load()
  } finally { uploading.value = false }
}
async function loadMembers() {
  const { data } = await api.get('/qualifications/members')
  members.value = data.members || []
}
function openMembers() {
  loadMembers()  // 打开弹窗即拉取成员列表（此前首次打开为空表）
  showMembers.value = true
}
async function loadDepts() {
  const { data } = await api.get('/departments')
  depts.value = Array.isArray(data) ? data : (data.items || [])
}
async function toggleMember(row, val) {
  if (val) await api.post('/qualifications/members', { user_id: row.id })
  else await api.delete(`/qualifications/members/${row.id}`)
  ElMessage.success(val ? '已授权' : '已移除授权')
  loadMembers()
}
onMounted(() => {
  load()
  loadDepts()
  // 检查是否有正在进行的归集任务
  pollRecollectStatus().then(() => {
    if (recollectStatus.running) startPoll()
  })
})
onBeforeUnmount(stopPoll)

// —— 多选归集 ——
async function openDocsTree() {
  showDocsTree.value = true
  const { data } = await api.get('/qualifications/docs-tree')
  docsTreeData.value = data
}
async function recollectDocs() {
  const checkedNodes = docsTreeRef.value?.getCheckedNodes() || []
  const leafDocIds = checkedNodes.filter(n => !n.children).map(n => n.id)
  if (!leafDocIds.length) return ElMessage.warning('请至少选择一个文档')
  try {
    await ElMessageBox.confirm(`将对选中的 ${leafDocIds.length} 个文档执行资质归集，继续？`, '提示')
  } catch { return }
  recollecting.value = true
  recollectDone.value = false
  showDocsTree.value = false
  try {
    const { data } = await api.post('/qualifications/recollect-docs', { doc_ids: leafDocIds })
    ElMessage.success(data.message || '归集已开始')
    startPoll()
  } catch (e) {
    recollecting.value = false
  }
}
</script>

<style scoped>
.expired-text { color: var(--ds-error); }
.qual-table-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0 10px;
  border-bottom: 1px solid var(--ds-hairline-soft);
  margin-bottom: 4px;
}
.qual-count {
  font-size: 13px;
  color: var(--ds-primary-active);
  font-weight: 500;
}
.detail-md { margin-top: 14px; border-top: 1px dashed var(--ds-hairline); padding-top: 10px; }
.detail-md-title { font-weight: 600; margin-bottom: 6px; color: var(--ds-ink); }
.md-h { font-weight: 600; margin: 6px 0 2px; }
.md-line { margin: 2px 0; white-space: pre-wrap; word-break: break-all; }
.detail-md ul { margin: 4px 0; padding-left: 18px; }
.detail-md li { margin: 2px 0; }
.detail-md code { background: var(--ds-surface-soft); padding: 0 4px; border-radius: 3px; font-size: 12px; }

.recollect-progress { margin: 10px 0 6px; }
.recollect-bar-text { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.recollect-title { font-weight: 600; color: var(--ds-ink); font-size: 14px; }
.recollect-current { color: var(--ds-muted); font-size: 13px; }
.recollect-stop { text-align: right; margin-top: 6px; }
.recollect-done {
  background: var(--ds-primary-soft);
  border-radius: var(--ds-radius-md);
  padding: 10px 14px;
  font-size: 13px;
  color: var(--ds-primary-active);
  margin-bottom: 12px;
}
</style>
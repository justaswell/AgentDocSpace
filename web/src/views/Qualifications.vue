<template>
  <div class="qualifications-page">
    <el-card>
      <div class="toolbar">
        <el-select v-model="filters.category" clearable placeholder="类别" style="width: 120px"
                   @change="load()">
          <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
        </el-select>
        <el-input v-model="filters.keyword" placeholder="名称关键词" clearable style="width: 180px"
                  @keyup.enter="load()" />
        <el-checkbox v-model="filters.expiredOnly" @change="load()">仅看已过期</el-checkbox>
        <el-select v-model="recollectDept" clearable placeholder="归集部门（默认全部）"
                   style="width: 160px">
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <el-button type="primary" @click="showUpload = true">手动上传资质</el-button>
        <el-button @click="openMembers()">成员管理</el-button>
        <el-button type="primary" :loading="recollecting" @click="recollect()">重新归集</el-button>
        <el-button v-if="selectedIds.length" type="danger" plain @click="batchDelete">
          批量删除（{{ selectedIds.length }}）
        </el-button>
        <el-button v-if="items.length" @click="toggleSelectAll">
          {{ allSelected ? '取消全选' : '全选' }}
        </el-button>
      </div>
      <!-- 归集进度条 -->
      <el-alert v-if="recollectStatus.running"
                :title="`正在归集 ${recollectStatus.done} / ${recollectStatus.total}` + (recollectStatus.current ? ` · ${recollectStatus.current}` : '')"
                type="info" :closable="false" style="margin-bottom: 12px">
        <el-progress :percentage="recollectPercent" :stroke-width="6" style="margin-top: 6px" />
      </el-alert>
      <el-alert v-if="recollectDone"
                title="归集已完成"
                type="success" :closable="true" style="margin-bottom: 12px"
                @close="recollectDone = false" />
      <el-table :data="items" v-loading="loading" @selection-change="onSelectionChange" ref="qualTable">
        <el-table-column type="selection" width="40" />
        <el-table-column label="图片" width="70">
          <template #default="{ row }">
            <el-image v-if="row.thumb_url" :src="assetUrl(row.thumb_url)" fit="cover"
                       :preview-src-list="[assetUrl(row.thumb_url)]"
                       preview-teleported
                       style="width:48px;height:48px;cursor:pointer" />
            <span v-else>—</span>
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
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button link type="primary" @click="view(row)">详情</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > pageSize" layout="total, prev, pager, next, sizes"
                     :total="total" :page-size="pageSize" :current-page="page"
                     @current-change="p => { page = p; load() }"
                     @size-change="s => { pageSize = s; load() }" />
    </el-card>

    <!-- 详情 -->
    <el-dialog v-model="showDetail" title="资质详情" width="560px">
      <el-image v-if="detail.thumb_url" :src="assetUrl(detail.thumb_url)" :preview-src-list="[assetUrl(detail.thumb_url)]" preview-teleported fit="contain" style="max-height:300px; cursor: pointer" />
      <el-descriptions :column="1" border style="margin-top:12px">
        <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
        <el-descriptions-item label="类别">{{ detail.category }}</el-descriptions-item>
        <el-descriptions-item label="领域">{{ detail.domain || '—' }}</el-descriptions-item>
        <el-descriptions-item label="机构">{{ detail.org || '—' }}</el-descriptions-item>
        <el-descriptions-item label="有效期">{{ detail.valid_until || '—' }}</el-descriptions-item>
        <el-descriptions-item label="来源">{{ detail.source }}</el-descriptions-item>
      </el-descriptions>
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
const filters = reactive({ category: '', keyword: '', expiredOnly: false })
const showDetail = ref(false)
const detail = ref({})
const showUpload = ref(false)
const uploading = ref(false)
const uploadFile = ref(null)
const uploadForm = reactive({ name: '', category: '营业执照', domain: '', org: '', valid_until: null })
const showMembers = ref(false)
const members = ref([])
const depts = ref([])
const recollectDept = ref('')
const qualTable = ref(null)
const selectedIds = ref([])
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
const recollectStatus = reactive({ running: false, total: 0, done: 0, current: '' })
const recollectDone = ref(false)
const recollectPercent = computed(() => {
  if (recollectStatus.total <= 0) return 0
  return Math.round((recollectStatus.done / recollectStatus.total) * 100)
})
const pollTimer = ref(null)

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
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null },
                data.prefilled || {})
}
function resetUpload() {
  uploadFile.value = null
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null })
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
</script>

<style scoped>
.toolbar { display: flex; gap: 8px; margin-bottom: 12px; align-items: center; }
.expired-text { color: var(--el-color-danger); }
</style>

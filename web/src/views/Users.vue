<template>
  <div>
    <el-card style="margin-bottom: 16px">
      <div class="toolbar">
        <el-button type="primary" @click="deptDialog = true">新建部门</el-button>
        <span class="spacer" />
      </div>
      <el-table :data="pagedDepts" stripe empty-text="暂无部门空间">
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
              <template #reference><el-button link type="danger">删除</el-button></template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination style="margin-top: 12px; justify-content: flex-end"
                     layout="total, sizes, prev, pager, next" :total="depts.length"
                     v-model:current-page="deptPage" v-model:page-size="pageSize"
                     :page-sizes="[4, 10, 20]" background @size-change="onSizeChange" />
    </el-card>

    <el-card>
      <div class="toolbar">
        <el-button type="primary" @click="dialogOpen = true">新建用户</el-button>
        <span class="spacer" />
      </div>
      <el-table :data="pagedUsers" stripe empty-text="暂无用户">
        <el-table-column prop="username" label="姓名" min-width="140" />
        <el-table-column label="角色" width="130">
          <template #default="{ row }">
            <el-tag :type="{ admin: 'warning', dept_admin: 'success', user: 'info' }[row.role] || 'info'">
              {{ { admin: '超管', dept_admin: '部门管理员', user: '普通用户' }[row.role] || row.role }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="部门" min-width="180">
          <template #default="{ row }">
            <span v-if="row.role === 'admin'">全部部门</span>
            <span v-else>{{ deptNames(row.department_ids) || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="密钥" width="110">
          <template #default="{ row }">
            <el-tag :type="row.has_key ? 'success' : 'info'" size="small">
              {{ row.has_key ? '已配置' : '未配置' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'active' ? 'success' : 'danger'" size="small">
              {{ row.status === 'active' ? '正常' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" min-width="280">
          <template #default="{ row }">
            <el-button link type="primary" @click="genKey(row)">生成密钥</el-button>
            <el-popconfirm title="吊销后该用户的所有 agent 连接将立即失效" @confirm="revoke(row)">
              <template #reference><el-button link type="danger" :disabled="!row.has_key">吊销</el-button></template>
            </el-popconfirm>
            <el-button link :type="row.status === 'active' ? 'warning' : 'success'"
                       @click="toggleStatus(row)">
              {{ row.status === 'active' ? '停用' : '启用' }}
            </el-button>
            <el-popconfirm title="删除后该账号与 agent 连接立即失效且不可恢复，确认删除？"
                           @confirm="removeUser(row)">
              <template #reference><el-button link type="danger">删除</el-button></template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination style="margin-top: 12px; justify-content: flex-end"
                     layout="total, sizes, prev, pager, next" :total="users.length"
                     v-model:current-page="userPage" v-model:page-size="pageSize"
                     :page-sizes="[4, 10, 20]" background @size-change="onSizeChange" />
    </el-card>

    <!-- 新建用户弹窗（M9：角色三态 + 部门控件三态） -->
    <el-dialog v-model="dialogOpen" title="新建用户" width="480px">
      <el-form label-width="90px">
        <el-form-item label="姓名"><el-input v-model="form.username" /></el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role" style="width: 100%" @change="onRoleChange">
            <el-option label="超管（全部部门）" value="admin" />
            <el-option label="部门管理员（可多选部门）" value="dept_admin" />
            <el-option label="普通用户（唯一部门）" value="user" />
          </el-select>
        </el-form-item>
        <el-form-item label="部门" required>
          <!-- 超管：全部部门只读展示（D8，后端不存 UserDepartment；共享区自动可见） -->
          <el-input v-if="form.role === 'admin'" value="全部部门" disabled style="width: 100%" />
          <el-select v-else-if="form.role === 'dept_admin'" v-model="form.department_ids"
                     multiple placeholder="选择一个或多个部门（必选）" style="width: 100%">
            <el-option v-for="d in selectableDepts" :key="d.id" :label="d.name" :value="d.id" />
          </el-select>
          <!-- 普通用户：单选必选（共享区自动可见，不列入选择） -->
          <el-select v-else v-model="form.department_id"
                     placeholder="选择所属部门（必选）" style="width: 100%">
            <el-option v-for="d in selectableDepts" :key="d.id" :label="d.name" :value="d.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="立即生成密钥">
          <el-switch v-model="form.generate_key" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button type="primary" @click="createUser">提交</el-button>
      </template>
    </el-dialog>

    <!-- 密钥只显示一次 -->
    <el-dialog v-model="keyDialog" title="密钥已生成" width="520px" :close-on-click-modal="false">
      <el-alert type="warning" :closable="false" style="margin-bottom: 12px"
                title="密钥仅显示一次，请立即保存；关闭后无法再次查看" />
      <el-input :model-value="plainKey" readonly class="plain-key-input">
        <template #append>
          <el-button @click="copyKey">复制</el-button>
        </template>
      </el-input>
      <div style="margin-top: 12px; font-size: 13px; color: #909399">
        复制到 .env：<code>DOCSPACE_API_KEY={{ plainKey }}</code>
      </div>
      <template #footer><el-button type="primary" @click="keyDialog = false">我已保存</el-button></template>
    </el-dialog>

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
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const users = ref([])
const depts = ref([])
const deptDialog = ref(false)
const deptForm = reactive({ name: '', is_shared: false })
const dialogOpen = ref(false)
const form = reactive({ username: '', role: 'user', department_ids: [], department_id: null, generate_key: false })
const keyDialog = ref(false)
const plainKey = ref('')

// 分页：部门/用户表各自独立页码，每页 4 条（可切换 4/10/20）
const pageSize = ref(4)
const deptPage = ref(1)
const userPage = ref(1)
const pagedDepts = computed(() =>
  depts.value.slice((deptPage.value - 1) * pageSize.value, deptPage.value * pageSize.value))
const pagedUsers = computed(() =>
  users.value.slice((userPage.value - 1) * pageSize.value, userPage.value * pageSize.value))

function onSizeChange() {
  deptPage.value = 1
  userPage.value = 1
}

function clampPages() {
  const maxDept = Math.max(1, Math.ceil(depts.value.length / pageSize.value))
  const maxUser = Math.max(1, Math.ceil(users.value.length / pageSize.value))
  deptPage.value = Math.min(deptPage.value, maxDept)
  userPage.value = Math.min(userPage.value, maxUser)
}

const deptNameMap = ref({})
// 共享区自动对所有用户可见（D4/D6），不作为「所属部门」供选择
const selectableDepts = computed(() => depts.value.filter((d) => !d.is_shared))

function deptNames(ids) {
  return (ids || []).map((id) => deptNameMap.value[id] || `#${id}`).join('、')
}

async function load() {
  const { data } = await api.get('/users')
  users.value = data
  clampPages()
}

function onRoleChange() {
  form.department_ids = []
  form.department_id = null
}

function validateDepartments() {
  if (form.role === 'admin') return true
  if (!selectableDepts.value.length) {
    ElMessage.warning('暂无可选部门，请先创建部门空间')
    return false
  }
  if (form.role === 'dept_admin' && !form.department_ids.length) {
    ElMessage.warning('部门管理员须至少选择一个部门')
    return false
  }
  if (form.role === 'user' && !form.department_id) {
    ElMessage.warning('请选择所属部门（共享区自动可见，无需选择）')
    return false
  }
  return true
}

async function createUser() {
  if (!form.username.trim()) {
    ElMessage.warning('请输入姓名')
    return
  }
  if (!validateDepartments()) return
  // 普通用户单选 → 后端期望 department_ids 数组（恰 1 个）
  const department_ids = form.role === 'user'
    ? (form.department_id ? [form.department_id] : [])
    : form.department_ids
  const { data } = await api.post('/users', { ...form, username: form.username.trim(), department_ids })
  dialogOpen.value = false
  if (data.key) showKey(data.key)
  ElMessage.success('用户已创建')
  load()
}

function showKey(key) {
  plainKey.value = key
  keyDialog.value = true
}

async function genKey(row) {
  const { data } = await api.post(`/users/${row.id}/key`)
  showKey(data.key)
  load()
}

async function revoke(row) {
  await api.delete(`/users/${row.id}/key`)
  ElMessage.success('密钥已吊销')
  load()
}

async function toggleStatus(row) {
  await api.patch(`/users/${row.id}`, { status: row.status === 'active' ? 'disabled' : 'active' })
  load()
}

async function removeUser(row) {
  await api.delete(`/users/${row.id}`)
  ElMessage.success('已删除')
  load()
}

function copyKey() {
  // 三层降级（同 Docs.vue）：① Clipboard API（安全上下文）→ ② execCommand（http://IP）→ ③ 自动全选 + 提示 Ctrl+C
  const text = plainKey.value
  const ok = () => ElMessage.success('已复制')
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
    const input = document.querySelector('.plain-key-input input')
    if (input) input.select()
    ElMessage.warning('复制失败，已帮你全选密钥，请按 Ctrl+C 复制')
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(ok).catch(fallback)
  } else {
    fallback()
  }
}

async function loadDepts() {
  const { data } = await api.get('/departments')
  depts.value = data
  deptNameMap.value = Object.fromEntries(data.map((d) => [d.id, d.name]))
  clampPages()
}

async function createDept() {
  await api.post('/departments', deptForm)
  deptDialog.value = false
  deptForm.name = ''
  deptForm.is_shared = false
  ElMessage.success('部门已创建')
  loadDepts()
}

async function removeDept(row) {
  await api.delete(`/departments/${row.id}`)
  ElMessage.success('已删除')
  loadDepts()
}

onMounted(() => { load(); loadDepts() })
</script>

<style scoped>
.toolbar { margin-bottom: 14px; }
.spacer { flex: 1; }
</style>

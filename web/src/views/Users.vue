<template>
  <div>
    <el-card style="margin-bottom: 16px">
      <div class="toolbar">
        <el-button type="primary" @click="deptDialog = true">新建部门</el-button>
        <span class="spacer" />
      </div>
      <el-table :data="depts" stripe empty-text="暂无部门空间">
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
    </el-card>

    <el-card>
      <div class="toolbar">
        <el-button type="primary" @click="dialogOpen = true">新建用户</el-button>
        <span class="spacer" />
      </div>
      <el-table :data="users" stripe empty-text="暂无用户">
        <el-table-column prop="username" label="姓名" min-width="140" />
        <el-table-column label="角色" width="100">
          <template #default="{ row }">
            <el-tag :type="row.role === 'admin' ? 'warning' : 'info'">
              {{ { admin: '管理员', user: '普通用户' }[row.role] || row.role }}
            </el-tag>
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
        <el-table-column label="操作" min-width="220">
          <template #default="{ row }">
            <el-button link type="primary" @click="genKey(row)">生成密钥</el-button>
            <el-popconfirm title="吊销后该用户的所有 agent 连接将立即失效" @confirm="revoke(row)">
              <template #reference><el-button link type="danger" :disabled="!row.has_key">吊销</el-button></template>
            </el-popconfirm>
            <el-button link :type="row.status === 'active' ? 'warning' : 'success'"
                       @click="toggleStatus(row)">
              {{ row.status === 'active' ? '停用' : '启用' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 新建用户弹窗 -->
    <el-dialog v-model="dialogOpen" title="新建用户" width="420px">
      <el-form label-width="90px">
        <el-form-item label="姓名"><el-input v-model="form.username" /></el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role">
            <el-option label="普通用户" value="user" />
            <el-option label="管理员" value="admin" />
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
      <el-input :model-value="plainKey" readonly>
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
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const users = ref([])
const depts = ref([])
const deptDialog = ref(false)
const deptForm = reactive({ name: '', is_shared: false })
const dialogOpen = ref(false)
const form = reactive({ username: '', role: 'user', generate_key: false })
const keyDialog = ref(false)
const plainKey = ref('')

async function load() {
  const { data } = await api.get('/users')
  users.value = data
}

async function createUser() {
  const { data } = await api.post('/users', form)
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

async function copyKey() {
  await navigator.clipboard.writeText(plainKey.value)
  ElMessage.success('已复制')
}

async function loadDepts() {
  const { data } = await api.get('/departments')
  depts.value = data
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

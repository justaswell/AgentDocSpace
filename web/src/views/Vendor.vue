<template>
  <div class="ds-page">
    <div class="ds-page-head">
      <div>
        <h1 class="ds-page-title">客户实例</h1>
        <p class="ds-page-sub">厂商视角：跨租户管理客户企业</p>
        <p v-if="!fullAccess" class="ds-mode-note">
          受限代管模式（DOCSPACE_VENDOR_FULL_ACCESS=false）：仅可开通企业（新建租户 + 初始超管）
          与查看企业文档目录（只读元数据，不能下载/上传/查看内容）
        </p>
      </div>
      <el-button v-if="!fullAccess" type="primary" @click="openCreate">＋ 开通企业</el-button>
    </div>

    <div class="ds-sheet">
      <el-table :data="instances" stripe empty-text="暂无客户实例">
        <el-table-column prop="name" label="客户" min-width="160" />
        <el-table-column prop="documents" label="文档数" width="100" />
        <el-table-column label="存储" width="120">
          <template #default="{ row }">{{ fmtBytes(row.storage_bytes) }}</template>
        </el-table-column>
        <el-table-column prop="last_activity" label="最近活动" min-width="180" />
        <el-table-column label="操作" :width="fullAccess ? 110 : 110">
          <template #default="{ row }">
            <el-button v-if="fullAccess" link type="primary" size="small" @click="enter(row)">
              进入管理
            </el-button>
            <el-button v-else link type="primary" size="small" @click="openDir(row)">
              查看目录
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 开通企业 -->
    <el-dialog v-model="createVisible" title="开通企业" width="460px">
      <el-form label-width="110px">
        <el-form-item label="企业名称" required>
          <el-input v-model="form.name" placeholder="如：某某科技有限公司" maxlength="128" />
        </el-form-item>
        <el-form-item label="初始超管账号" required>
          <el-input v-model="form.admin_username" placeholder="该企业的管理账号，如 boss" maxlength="128" />
        </el-form-item>
        <el-form-item label="初始密码" required>
          <el-input v-model="form.admin_password" type="password" show-password
                    placeholder="≥10 位，含字母与数字，勿用常见弱口令" />
        </el-form-item>
        <el-form-item label="确认密码" required>
          <el-input v-model="form.admin_password2" type="password" show-password
                    placeholder="再次输入初始密码" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitCreate">开通</el-button>
      </template>
    </el-dialog>

    <!-- 查看目录（受限模式只读） -->
    <el-dialog v-model="dirVisible" :title="`文档目录：${dirTenant?.name || ''}`" width="820px">
      <div class="ds-dir-toolbar">
        <el-select v-model="deptFilter" placeholder="全部部门" clearable style="width: 200px"
                   @change="() => {}">
          <el-option v-for="d in deptList" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="ds-dir-hint">只读目录：仅元数据，不可下载 / 查看内容</span>
      </div>
      <el-table :data="filteredDocs" stripe size="small" empty-text="该部门暂无文档">
        <el-table-column prop="dept" label="部门" width="120" />
        <el-table-column prop="path" label="路径" min-width="240" show-overflow-tooltip />
        <el-table-column prop="format" label="格式" width="80" />
        <el-table-column label="大小" width="110">
          <template #default="{ row }">{{ fmtBytes(row.size_bytes) }}</template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="90" />
        <el-table-column prop="updated_at" label="更新时间" min-width="160" />
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '../api'

const router = useRouter()
const instances = ref([])
const fullAccess = ref(true)
const pollTimer = ref(null)

const createVisible = ref(false)
const creating = ref(false)
const form = ref({ name: '', admin_username: '', admin_password: '', admin_password2: '' })

const dirVisible = ref(false)
const dirTenant = ref(null)
const deptList = ref([])
const docList = ref([])
const deptFilter = ref('')

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}

async function load() {
  const { data } = await api.get('/vendor/instances')
  instances.value = data
}

async function loadMode() {
  try {
    const { data } = await api.get('/vendor/mode')
    fullAccess.value = data.vendor_full_access
  } catch {
    fullAccess.value = true // 接口异常时保守按全权渲染，进入失败会由后端 403 兜底
  }
}

async function enter(row) {
  const { data } = await api.get('/vendor/enter', { params: { tenant_id: row.id } })
  localStorage.setItem('docspace_token', data.token)
  localStorage.setItem('docspace_user', JSON.stringify({
    username: `厂商@${row.name}`, role: 'vendor_admin', tenant_id: data.tenant_id,
  }))
  router.push('/dashboard')
}

function openCreate() {
  form.value = { name: '', admin_username: '', admin_password: '', admin_password2: '' }
  createVisible.value = true
}

async function submitCreate() {
  const f = form.value
  if (!f.name.trim() || !f.admin_username.trim() || !f.admin_password) {
    ElMessage.warning('请填写完整（企业名称 / 初始超管账号 / 初始密码）')
    return
  }
  if (f.admin_password !== f.admin_password2) {
    ElMessage.warning('两次输入的密码不一致')
    return
  }
  creating.value = true
  try {
    const { data } = await api.post('/vendor/tenants', {
      name: f.name.trim(),
      admin_username: f.admin_username.trim(),
      admin_password: f.admin_password,
    })
    ElMessage.success(`已开通企业「${data.name}」，初始超管 ${data.admin.username}`
      + '（初始密码请线下转交企业管理员）')
    createVisible.value = false
    load()
  } catch {
    // 具体错误已由 api 拦截器提示
  } finally {
    creating.value = false
  }
}

async function openDir(row) {
  dirTenant.value = row
  deptFilter.value = ''
  dirVisible.value = true
  const [depts, docs] = await Promise.all([
    api.get(`/vendor/tenants/${row.id}/departments`),
    api.get(`/vendor/tenants/${row.id}/docs`),
  ])
  deptList.value = depts.data
  docList.value = docs.data
}

const filteredDocs = computed(() => {
  if (!deptFilter.value) return docList.value
  return docList.value.filter((d) => d.dept === deptFilter.value)
})

onMounted(() => {
  load()
  loadMode()
  pollTimer.value = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
})
</script>

<style scoped>
.ds-page-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px; }
.ds-mode-note { margin: 6px 0 0; font-size: 12px; color: var(--ds-accent-amber, #b7791f); }
.ds-dir-toolbar { display: flex; align-items: center; gap: 12px; margin-bottom: 10px; }
.ds-dir-hint { font-size: 12px; color: #999; }
</style>

<template>
  <div class="layout">
    <!-- 厂商视角横幅 -->
    <div v-if="isVendorView" class="vendor-banner">
      <span class="vendor-banner-icon">⚠</span>
      厂商视角：您正以厂商身份查看，所有操作会作用于客户实例
    </div>

    <div class="shell">
      <!-- 侧边栏（奶油底 260px，hairline 分隔，无阴影） -->
      <aside class="sidebar">
        <div class="logo">
          <span class="logo-mark">◆</span>
          <span class="logo-text">AgentDocSpace</span>
        </div>

        <nav class="nav">
          <template v-if="!isVendor">
            <div class="ds-section-label">业务</div>
            <RouterLink v-for="item in bizItems" :key="item.to" :to="item.to"
                        class="nav-item" :class="{ active: isActive(item.to) }">
              <span class="nav-icon">{{ item.icon }}</span>
              <span>{{ item.label }}</span>
            </RouterLink>

            <div class="ds-section-label nav-gap">管理</div>
            <RouterLink v-for="item in adminItems" :key="item.to" :to="item.to"
                        class="nav-item" :class="{ active: isActive(item.to) }">
              <span class="nav-icon">{{ item.icon }}</span>
              <span>{{ item.label }}</span>
            </RouterLink>

            <div class="ds-section-label nav-gap">系统</div>
            <RouterLink v-for="item in sysItems" :key="item.to" :to="item.to"
                        class="nav-item" :class="{ active: isActive(item.to) }">
              <span class="nav-icon">{{ item.icon }}</span>
              <span>{{ item.label }}</span>
            </RouterLink>
          </template>

          <template v-else>
            <div class="ds-section-label">厂商</div>
            <RouterLink to="/vendor" class="nav-item" :class="{ active: isActive('/vendor') }">
              <span class="nav-icon">🏢</span>
              <span>客户实例</span>
            </RouterLink>
          </template>
        </nav>

        <div class="sidebar-footer">
          <span class="status-dot" />
          <span class="footer-text">服务正常</span>
        </div>
      </aside>

      <!-- 主区 -->
      <div class="main-col">
        <header class="header">
          <div class="header-left">
            <span class="header-title">{{ $route.meta.title || '' }}</span>
          </div>
          <div class="header-right">
            <span class="ds-pill" :class="rolePillClass">{{ roleText }}</span>
            <span class="user-name">{{ user?.username }}</span>
            <el-button v-if="canChangePassword" size="small" @click="openPw">修改密码</el-button>
            <el-button size="small" @click="logout">退出</el-button>
          </div>
        </header>

        <main class="main">
          <router-view />
        </main>
      </div>
    </div>

    <!-- 修改密码（后台登录账号自助改密；普通 user 不可登录后台，无此入口） -->
    <el-dialog v-model="pwVisible" title="修改密码" width="440px">
      <el-form label-width="96px">
        <el-form-item label="当前密码" required>
          <el-input v-model="pw.old" type="password" show-password
                    placeholder="输入当前登录密码" />
        </el-form-item>
        <el-form-item label="新密码" required>
          <el-input v-model="pw.next" type="password" show-password
                    placeholder="≥10 位，含字母与数字，勿用常见弱口令" />
        </el-form-item>
        <el-form-item label="确认新密码" required>
          <el-input v-model="pw.next2" type="password" show-password
                    placeholder="再次输入新密码" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pwVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwSaving" @click="submitPw">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '../api'

const router = useRouter()
const route = useRoute()
const user = JSON.parse(localStorage.getItem('docspace_user') || '{}')
const isVendor = computed(() => user?.role === 'vendor')
const isVendorView = computed(() => isVendor.value)

// 改密入口：后台登录角色（普通 user 不可登录后台，天然用不到）
const canChangePassword = computed(() =>
  ['admin', 'vendor', 'dept_admin', 'vendor_admin'].includes(user?.role))
const pwVisible = ref(false)
const pwSaving = ref(false)
const pw = ref({ old: '', next: '', next2: '' })

function openPw() {
  pw.value = { old: '', next: '', next2: '' }
  pwVisible.value = true
}

async function submitPw() {
  if (!pw.value.old || !pw.value.next) {
    ElMessage.warning('请填写当前密码与新密码')
    return
  }
  if (pw.value.next !== pw.value.next2) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  pwSaving.value = true
  try {
    await api.post('/password', {
      old_password: pw.value.old,
      new_password: pw.value.next,
    })
    pwVisible.value = false
    ElMessage.success('密码已修改，请重新登录')
    logout()
  } catch {
    // 具体错误（当前密码不正确 / 新密码过弱等）已由 api 拦截器提示
  } finally {
    pwSaving.value = false
  }
}

const bizItems = [
  { to: '/dashboard', label: '工作台', icon: '▦' },
  { to: '/docs', label: '文档管理', icon: '▤' },
  { to: '/qualifications', label: '资质库', icon: '◆' },
  { to: '/qa', label: 'Q&A 库', icon: '💬' },
]
const adminItems = [
  { to: '/departments', label: '部门管理', icon: '▣' },
  { to: '/users', label: '用户管理', icon: '👤' },
]
const sysItems = [
  { to: '/audit', label: '审计日志', icon: '◫' },
  { to: '/usage', label: '用量与带宽', icon: '◔' },
  { to: '/settings', label: '系统设置', icon: '⚙' },
]

const roleText = computed(() => {
  if (user?.role === 'vendor') return '厂商'
  if (user?.role === 'admin') return '管理员'
  if (user?.role === 'dept_admin') return '部门管理员'
  return '用户'
})
const rolePillClass = computed(() => {
  if (user?.role === 'vendor') return 'pill-warn'
  if (user?.role === 'admin') return 'pill-coral'
  return 'pill-plain'
})

function isActive(to) {
  return route.path === to || route.path.startsWith(to + '/')
}

function logout() {
  localStorage.removeItem('docspace_token')
  localStorage.removeItem('docspace_user')
  router.push('/login')
}
</script>

<style scoped>
.layout { height: 100vh; display: flex; flex-direction: column; background: var(--ds-canvas); }

.vendor-banner {
  background: var(--ds-surface-dark);
  color: var(--ds-on-dark);
  font-size: 13px;
  padding: 8px 16px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.vendor-banner-icon { color: var(--ds-accent-amber); }

.shell { flex: 1; display: flex; min-height: 0; }

/* ---- 侧边栏 ---- */
.sidebar {
  width: var(--ds-sidebar-width);
  flex-shrink: 0;
  background: var(--ds-canvas);
  border-right: 1px solid var(--ds-hairline);
  display: flex;
  flex-direction: column;
  padding: 16px 8px;
}

.logo {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 12px 18px;
}
.logo-mark {
  width: 30px; height: 30px;
  border-radius: var(--ds-radius-md);
  background: var(--ds-surface-dark);
  color: var(--ds-on-dark);
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 14px;
}
.logo-text {
  font-family: var(--ds-font-display);
  font-size: 18px;
  font-weight: 400;
  color: var(--ds-ink);
}

.nav { flex: 1; overflow-y: auto; }
.nav-gap { margin-top: 16px; }

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 12px;
  margin: 2px 4px;
  border-radius: var(--ds-radius-sm);
  color: var(--ds-body);
  font-size: 14px;
  font-weight: 500;
  line-height: 1.4;
  text-decoration: none;
  transition: background 0.15s;
}
.nav-item:hover { background: var(--ds-surface-soft); }
.nav-item.active {
  background: var(--ds-surface-card);
  color: var(--ds-ink);
}
.nav-icon { width: 18px; text-align: center; font-size: 15px; color: var(--ds-muted); }
.nav-item.active .nav-icon { color: var(--ds-ink); }

.sidebar-footer {
  display: flex; align-items: center; gap: 8px;
  padding: 12px 14px 4px;
  border-top: 1px solid var(--ds-hairline-soft);
  margin-top: 8px;
}
.status-dot {
  width: 8px; height: 8px; border-radius: 50%;
  background: var(--ds-success);
}
.footer-text { font-size: 12px; color: var(--ds-muted-soft); }

/* ---- 主区 ---- */
.main-col { flex: 1; display: flex; flex-direction: column; min-width: 0; }

.header {
  height: 56px;
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 24px;
  background: var(--ds-canvas);
  border-bottom: 1px solid var(--ds-hairline-soft);
}
.header-title {
  font-family: var(--ds-font-display);
  font-size: 20px;
  font-weight: 400;
  color: var(--ds-ink);
}
.header-right { display: flex; align-items: center; gap: 14px; }
.user-name { font-size: 14px; color: var(--ds-body); font-weight: 500; }

.pill-warn { background: var(--ds-accent-amber); color: var(--ds-on-dark); }
.pill-coral { background: var(--ds-primary); color: var(--ds-on-primary); }

.main {
  flex: 1;
  overflow-y: auto;
  background: var(--ds-canvas);
}
</style>
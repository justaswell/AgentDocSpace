<template>
  <el-container class="layout">
    <!-- 厂商视角横幅 -->
    <el-alert v-if="isVendorView" class="vendor-banner" type="warning" :closable="false"
              title="⚠ 厂商视角：您正以厂商身份查看，所有操作会作用于客户实例" />
    <el-container>
      <el-aside width="200px" class="aside">
        <div class="logo">AgentDocSpace</div>
        <el-menu :default-active="$route.path" router>
          <el-menu-item v-if="!isVendor" index="/dashboard">工作台</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/docs">文档管理</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/qualifications">资质库</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/departments">部门管理</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/users">用户管理</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/qa">Q&A 库</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/audit">审计日志</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/usage">用量与带宽</el-menu-item>
          <el-menu-item v-if="!isVendor" index="/settings">系统设置</el-menu-item>
          <el-menu-item v-if="isVendor" index="/vendor">客户实例</el-menu-item>
        </el-menu>
      </el-aside>
      <el-container>
        <el-header class="header">
          <span class="title">{{ $route.meta.title || '' }}</span>
          <span class="spacer" />
          <el-tag size="small" :type="isVendor ? 'warning' : 'primary'">
            {{ user?.role === 'vendor' ? '厂商' : user?.role === 'admin' ? '管理员' : '用户' }}
          </el-tag>
          <span class="user">{{ user?.username }}</span>
          <el-button size="small" @click="logout">退出</el-button>
        </el-header>
        <el-main class="main">
          <router-view />
        </el-main>
      </el-container>
    </el-container>
  </el-container>
</template>

<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'

const router = useRouter()
const user = JSON.parse(localStorage.getItem('docspace_user') || '{}')
const isVendor = computed(() => user?.role === 'vendor')

function logout() {
  localStorage.removeItem('docspace_token')
  localStorage.removeItem('docspace_user')
  router.push('/login')
}
</script>

<style scoped>
.layout { height: 100vh; }
.vendor-banner { border-radius: 0; }
.aside { background: #fff; border-right: 1px solid #ebeef5; }
.logo { padding: 18px 16px; font-weight: 700; font-size: 16px; color: #409eff; }
.header { display: flex; align-items: center; gap: 12px; background: #fff; border-bottom: 1px solid #ebeef5; }
.spacer { flex: 1; }
.main { background: #f5f7fa; }
</style>

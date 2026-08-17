<template>
  <div class="login-page">
    <el-card class="login-card">
      <div class="brand">
        <div class="logo">AgentDocSpace</div>
        <div class="sub">云端文档空间</div>
      </div>
      <el-form @submit.prevent="doLogin">
        <el-form-item>
          <el-input v-model="username" placeholder="用户名" size="large" />
        </el-form-item>
        <el-form-item>
          <el-input v-model="password" type="password" placeholder="密码" size="large"
                    show-password @keyup.enter="doLogin" />
        </el-form-item>
        <el-button type="primary" size="large" style="width: 100%" :loading="loading"
                   @click="doLogin">登 录</el-button>
      </el-form>
      <div class="tip">忘记密码请联系您的服务商</div>
    </el-card>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '../api'

const router = useRouter()
const username = ref('')
const password = ref('')
const loading = ref(false)

async function doLogin() {
  if (!username.value || !password.value) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  loading.value = true
  try {
    const { data } = await api.post('/login', {
      username: username.value,
      password: password.value,
    })
    localStorage.setItem('docspace_token', data.token)
    localStorage.setItem('docspace_user', JSON.stringify(data.user))
    router.push(data.user.role === 'vendor' ? '/vendor' : '/dashboard')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-page {
  height: 100vh; display: flex; align-items: center; justify-content: center;
  background: linear-gradient(160deg, #eef4fb, #d9e8f7);
}
.login-card { width: 380px; padding: 12px 8px; border-radius: 12px; }
.brand { text-align: center; margin-bottom: 24px; }
.logo { font-size: 22px; font-weight: 700; color: #409eff; }
.sub { color: #909399; font-size: 13px; margin-top: 4px; }
.tip { text-align: center; color: #c0c4cc; font-size: 12px; margin-top: 16px; }
</style>

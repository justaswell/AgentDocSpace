<template>
  <div class="login-page">
    <div class="login-wrap">
      <div class="brand">
        <div class="logo-mark">◆</div>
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
        <el-button type="primary" size="large" style="width: 100%; height: 44px"
                   :loading="loading" @click="doLogin">登 录</el-button>
      </el-form>
      <div class="tip">忘记密码请联系您的服务商</div>
    </div>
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
  height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--ds-canvas);
}
.login-wrap {
  width: 400px;
  padding: 48px 40px 32px;
  background: var(--ds-paper);
  border: 1px solid var(--ds-hairline-soft);
  border-radius: var(--ds-radius-xl);
}
.brand { text-align: center; margin-bottom: 32px; }
.logo-mark {
  width: 44px; height: 44px;
  margin: 0 auto 14px;
  border-radius: var(--ds-radius-lg);
  background: var(--ds-surface-dark);
  color: var(--ds-on-dark);
  display: flex; align-items: center; justify-content: center;
  font-size: 20px;
}
.logo {
  font-family: var(--ds-font-display);
  font-size: 26px;
  font-weight: 400;
  letter-spacing: -0.3px;
  color: var(--ds-ink);
}
.sub { color: var(--ds-muted-soft); font-size: 13px; margin-top: 6px; }
.tip { text-align: center; color: var(--ds-muted-soft); font-size: 12px; margin-top: 20px; }
</style>
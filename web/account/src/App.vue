<script setup>
import { computed, onMounted, onBeforeUnmount, reactive, ref } from 'vue'
import { request } from './api'

const page = ref(location.pathname === '/register' ? 'register' : 'login')
const context = ref({ registration_enabled: false, departments: [] })
const loading = ref(false)
const error = ref('')
const notice = ref('')
const application = ref(null)
const json = ref('')
const codeElement = ref(null)
const credentials = reactive({ identifier: '', password: '' })
const form = reactive({ email: '', phone: '', password: '', confirm_password: '', department_id: '' })
const departmentLabel = computed(() => context.value.departments.find(d => d.id === Number(form.department_id))?.name || '')

function navigate(next, updateHistory = true) {
  page.value = next
  error.value = ''
  notice.value = ''
  json.value = ''
  form.password = form.confirm_password = credentials.password = ''
  if (updateHistory) history.pushState({}, '', next === 'config' ? '/mcp-config' : `/${next}`)
}
function popstate() {
  const path = location.pathname
  if (path === '/mcp-config') fetchConfig()
  else navigate(path === '/register' ? 'register' : 'login', false)
}
async function perform(operation) {
  if (loading.value) return
  loading.value = true
  error.value = notice.value = ''
  try { await operation() }
  catch (e) { error.value = e.message }
  finally { loading.value = false }
}
async function register() {
  await perform(async () => {
    const result = await request('/registrations', { ...form, department_id: Number(form.department_id) })
    credentials.identifier = form.email
    application.value = result
    navigate('pending')
    // 密码清空；再次查看审核状态时输入密码验证。
  })
}
async function signIn() {
  await perform(async () => {
    try {
      await request('/login', { ...credentials })
      credentials.password = ''
      await fetchConfig()
    } catch (e) {
      credentials.password = ''
      if (e.application) { application.value = e.application; navigate('pending') }
      else throw e
    }
  })
}
async function checkStatus() {
  await perform(async () => {
    try {
      application.value = await request('/registration-status', { ...credentials })
      notice.value = '审核状态已更新'
    } finally { credentials.password = '' }
  })
}
async function fetchConfig() {
  json.value = ''
  try {
    const result = await request('/mcp-config')
    page.value = 'config'
    history.replaceState({}, '', '/mcp-config')
    json.value = JSON.stringify(result, null, 2)
    error.value = ''
  } catch (e) {
    if (e.status === 401) { navigate('login'); return }
    // 已登录但密钥吊销：仍只显示配置区及退出，不回退到管理端。
    page.value = 'config'
    history.replaceState({}, '', '/mcp-config')
    error.value = e.message
  }
}
async function signOut() {
  await perform(async () => { await request('/logout', {}); application.value = null; navigate('login') })
}
async function copy() {
  if (!json.value) return
  try {
    if (!navigator.clipboard || !window.isSecureContext) throw new Error()
    await navigator.clipboard.writeText(json.value)
    notice.value = '配置已复制'
  } catch {
    const textarea = document.createElement('textarea')
    textarea.value = json.value
    textarea.style.cssText = 'position:fixed;opacity:0'
    document.body.appendChild(textarea)
    textarea.select()
    const done = document.execCommand('copy')
    textarea.remove()
    if (done) notice.value = '配置已复制'
    else {
      const range = document.createRange()
      range.selectNodeContents(codeElement.value)
      const selection = window.getSelection()
      selection.removeAllRanges(); selection.addRange(range)
      notice.value = '已选中配置，请按 ⌘C / Ctrl+C 复制'
    }
  }
}
onMounted(async () => {
  window.addEventListener('popstate', popstate)
  try { context.value = await request('/registration-context') }
  catch (e) { error.value = e.message }
  if (location.pathname !== '/register') await fetchConfig()
})
onBeforeUnmount(() => { window.removeEventListener('popstate', popstate); json.value = ''; credentials.password = '' })
</script>

<template>
  <div class="site-shell">
    <header><a href="/login" class="brand" @click.prevent="page !== 'config' && navigate('login')"><span class="brand-symbol">D</span>DocSpace</a><span class="header-caption">账户服务</span><button v-if="page === 'config'" class="text-button" @click="signOut" :disabled="loading">退出登录 ↗</button></header>
    <main :class="{ 'config-main': page === 'config' }">
      <template v-if="page === 'register'">
        <div class="eyebrow">CREATE YOUR ACCOUNT</div><h1>创建你的账户</h1><p class="intro">填写账户信息，审核通过后即可获取 MCP 配置。</p>
        <form class="card" @submit.prevent="register">
          <div v-if="!context.registration_enabled" class="message">暂未开放注册，请联系管理员。</div>
          <label>邮箱<input v-model="form.email" type="email" autocomplete="email" maxlength="254" placeholder="you@example.com" required :disabled="loading"></label>
          <label>手机号<input v-model="form.phone" type="tel" autocomplete="tel" maxlength="32" placeholder="请输入手机号" required :disabled="loading"></label>
          <div class="form-grid"><label>密码<input v-model="form.password" type="password" autocomplete="new-password" minlength="10" maxlength="256" placeholder="至少 10 位，含字母与数字" required :disabled="loading"></label><label>确认密码<input v-model="form.confirm_password" type="password" autocomplete="new-password" minlength="10" maxlength="256" placeholder="再次输入密码" required :disabled="loading"></label></div>
          <label>所属部门<select v-model="form.department_id" required :disabled="loading"><option disabled value="">请选择你的部门</option><option v-for="d in context.departments" :key="d.id" :value="d.id">{{ d.name }}</option></select></label>
          <p v-if="!context.departments.length" class="hint">暂无可选部门，请联系管理员。</p>
          <div v-if="error" class="message error" role="alert">{{ error }}</div>
          <button class="primary" :disabled="loading || !context.registration_enabled || !context.departments.length">{{ loading ? '正在提交…' : '创建账户' }} <span>→</span></button>
          <p class="hint">账户需管理员审核后才能登录。</p>
        </form>
        <p class="switch">已有账户？<a href="/login" @click.prevent="navigate('login')">登录账户</a></p>
      </template>
      <template v-else-if="page === 'login'">
        <div class="eyebrow">WELCOME BACK</div><h1>登录你的账户</h1><p class="intro">登录后，查看并复制你的专属 MCP 配置。</p>
        <form class="card" @submit.prevent="signIn">
          <label>邮箱或手机号<input v-model="credentials.identifier" autocomplete="username" maxlength="254" placeholder="请输入邮箱或手机号" required :disabled="loading"></label>
          <label>密码<input v-model="credentials.password" type="password" autocomplete="current-password" maxlength="256" placeholder="请输入密码" required :disabled="loading"></label>
          <div v-if="error" class="message error" role="alert">{{ error }}</div>
          <button class="primary" :disabled="loading">{{ loading ? '正在登录…' : '登录' }} <span>→</span></button>
          <p class="hint">忘记密码请联系管理员。</p>
        </form>
        <p class="switch">还没有账户？<a href="/register" @click.prevent="navigate('register')">创建账户</a></p>
      </template>
      <template v-else-if="page === 'pending'">
        <div class="status-icon">{{ application?.status === 'approved' ? '✓' : application?.status === 'rejected' ? '×' : '◷' }}</div>
        <div class="eyebrow">ACCOUNT APPLICATION</div><h1>{{ { pending: '等待管理员审核', approved: '审核已通过', rejected: '申请未通过' }[application?.status] }}</h1>
        <p class="intro">{{ application?.status === 'approved' ? '你的账户已就绪，现在可以登录查看 MCP 配置。' : application?.status === 'rejected' ? '如需重新申请，请联系管理员。' : '申请已提交，审核通过后即可登录。' }}</p>
        <div class="card">
          <dl><dt>申请邮箱</dt><dd>{{ application?.email }}</dd><dt>所属部门</dt><dd>{{ application?.department_name || departmentLabel }}</dd><template v-if="application?.reason"><dt>审核说明</dt><dd>{{ application.reason }}</dd></template></dl>
          <form v-if="application?.status === 'pending'" @submit.prevent="checkStatus"><label>输入密码查看审核进度<input v-model="credentials.password" type="password" autocomplete="current-password" maxlength="256" required placeholder="申请时设置的密码"></label><button class="secondary" :disabled="loading">{{ loading ? '查询中…' : '查看审核进度' }}</button></form>
          <div v-if="error" class="message error" role="alert">{{ error }}</div><div v-if="notice" class="message success" role="status">{{ notice }}</div>
          <button class="primary" @click="navigate('login')">{{ application?.status === 'approved' ? '前往登录' : '返回登录' }} <span>→</span></button>
        </div>
      </template>
      <template v-else-if="page === 'config'">
        <div class="eyebrow">YOUR CONNECTION</div><h1>MCP 配置信息</h1><p class="intro">你的专属配置，随时查看与复制。</p>
        <section class="code-card"><div class="code-bar"><span><i></i> mcp-config.json</span><button class="copy-button" :disabled="!json" @click="copy">复制配置</button></div><pre v-if="json" ref="codeElement" tabindex="0"><code>{{ json }}</code></pre><div v-if="error" class="config-error" role="alert">{{ error }}</div></section>
        <p v-if="notice" class="copy-notice" role="status">{{ notice }}</p>
      </template>
    </main>
    <footer>DocSpace <span>·</span> 让知识连接工作</footer>
  </div>
</template>

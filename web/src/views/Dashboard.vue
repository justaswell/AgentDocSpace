<template>
  <div class="ds-page">
    <h1 class="ds-page-title">工作台</h1>
    <p class="ds-page-sub">云端文档空间概览</p>

    <div class="stat-row">
      <div v-for="card in cards" :key="card.label" class="stat-card">
        <div class="stat-num">{{ card.value }}</div>
        <div class="stat-label">{{ card.label }}</div>
      </div>
    </div>

    <div class="lower-row">
      <div class="panel">
        <div class="panel-head">
          <span class="panel-title">最近动态</span>
        </div>
        <el-timeline v-if="actions.length" class="timeline">
          <el-timeline-item v-for="a in actions" :key="a.id" :timestamp="a.created_at">
            <span class="action-text">{{ actionText(a) }}</span>
          </el-timeline-item>
        </el-timeline>
        <div v-else class="ds-empty">
          <p class="ds-empty-title">暂无操作记录</p>
          <p class="ds-empty-sub">agent 调用文档空间后会在此展示动态</p>
        </div>
      </div>

      <div class="quick-panel">
        <div class="panel-head">
          <span class="panel-title">快速入口</span>
        </div>
        <div class="quick-list">
          <button class="quick-item" @click="$router.push('/docs')">
            <span class="quick-icon">▤</span>
            <span class="quick-label">上传文档</span>
          </button>
          <button class="quick-item" @click="$router.push('/users')">
            <span class="quick-icon">👤</span>
            <span class="quick-label">管理用户</span>
          </button>
          <button class="quick-item" @click="$router.push('/settings')">
            <span class="quick-icon">⚙</span>
            <span class="quick-label">查看密钥与设置</span>
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import api from '../api'

const cards = ref([
  { label: '文档总数', value: 0 },
  { label: '部门空间数', value: 0 },
  { label: '使用用户数', value: 0 },
  { label: '调用量', value: 0 },
  { label: '存储用量', value: '0 B' },
])
const actions = ref([])
const pollTimer = ref(null)

function fmtBytes(b) {
  if (!b) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++ }
  return `${b.toFixed(1)} ${units[i]}`
}

function actionText(a) {
  const map = { read: '读取文档', search: '搜索', describe: '视觉理解', upload: '上传文档',
                delete: '删除文档', key_generate: '生成密钥', key_revoke: '吊销密钥' }
  return `${map[a.action] || a.action} ${a.detail || ''}`
}

async function load() {
  const { data } = await api.get('/dashboard')
  cards.value = [
    { label: '文档总数', value: data.documents },
    { label: '部门空间数', value: data.departments },
    { label: '使用用户数', value: data.users },
    { label: '调用量', value: data.audit_total ?? 0 },
    { label: '存储用量', value: fmtBytes(data.storage_bytes) },
  ]
  const { data: audit } = await api.get('/audit?limit=8')
  actions.value = audit
}

onMounted(() => {
  load()
  pollTimer.value = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
})
</script>

<style scoped>
.stat-row { display: flex; gap: 16px; margin-bottom: 16px; flex-wrap: wrap; }
.stat-card {
  flex: 1;
  min-width: 150px;
  background: var(--ds-surface-card);
  border-radius: var(--ds-radius-xl);
  padding: 22px 16px;
  text-align: center;
}
.stat-num {
  font-family: var(--ds-font-display);
  font-size: 30px;
  font-weight: 400;
  color: var(--ds-ink);
  line-height: 1.2;
}
.stat-label { color: var(--ds-muted); font-size: 13px; margin-top: 6px; }

.g-row { display: flex; gap: 16px; margin-top: 16px; }
.g-row > * { flex: 1; }

.lower-row { display: flex; gap: 16px; align-items: stretch; }
.lower-row > :first-child { flex: 3; }
.lower-row > :last-child { flex: 2; }

.panel, .quick-panel {
  background: var(--ds-paper);
  border: 1px solid var(--ds-hairline-soft);
  border-radius: var(--ds-radius-xl);
  padding: 20px;
}
.panel-head { display: flex; align-items: center; margin-bottom: 16px; }
.panel-title {
  font-family: var(--ds-font-ui);
  font-size: 15px;
  font-weight: 500;
  color: var(--ds-ink);
}
.timeline { padding-left: 4px; }
.action-text { font-size: 14px; color: var(--ds-body); }

.quick-list { display: flex; flex-direction: column; gap: 10px; }
.quick-item {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 12px 14px;
  background: var(--ds-surface-soft);
  border: none;
  border-radius: var(--ds-radius-md);
  font-size: 14px;
  font-weight: 500;
  color: var(--ds-body);
  cursor: pointer;
  text-align: left;
  transition: background 0.15s;
}
.quick-item:hover { background: var(--ds-primary-soft); color: var(--ds-ink); }
.quick-icon { font-size: 16px; color: var(--ds-muted); }
.quick-item:hover .quick-icon { color: var(--ds-primary); }
</style>
<template>
  <div>
    <el-card>
      <el-alert type="info" :closable="false" style="margin-bottom: 14px"
                title="问答对由 agent 回答沉淀与 record_qa 写入产生；命中后可跳过整条搜索-阅读链路，节省 LLM 调用" />
      <div class="toolbar">
        <el-button type="danger" plain @click="clearAll">一键清理</el-button>
        <span class="spacer" />
        <span class="count">共 {{ rows.length }} 条</span>
      </div>
      <el-table :data="rows" stripe empty-text="还没有问答对，agent 回答后会在此沉淀">
        <el-table-column prop="question" label="问题" min-width="260" />
        <el-table-column prop="answer_summary" label="回答摘要" min-width="220" show-overflow-tooltip />
        <el-table-column label="引用图片" min-width="160">
          <template #default="{ row }">
            <div v-if="row.images && row.images.length" class="qa-imgs">
              <el-image v-for="(u, i) in row.images" :key="i" :src="u"
                        :preview-src-list="row.images" :initial-index="i"
                        fit="cover" class="qa-thumb" />
            </div>
            <span v-else class="qa-none">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="hit_count" label="命中次数" width="100" />
        <el-table-column prop="created_at" label="创建时间" width="170" />
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api'

const rows = ref([])
const pollTimer = ref(null)

async function load() {
  const { data } = await api.get('/qa')
  rows.value = data
}

async function clearAll() {
  await ElMessageBox.confirm('将清空全部问答对，不可恢复，确认继续？', '一键清理', { type: 'warning' })
  await api.delete('/qa')
  ElMessage.success('已清理')
  load()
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
.toolbar { display: flex; align-items: center; margin-bottom: 14px; }
.spacer { flex: 1; }
.count { color: #909399; font-size: 13px; }
.qa-imgs { display: flex; gap: 6px; flex-wrap: wrap; }
.qa-thumb { width: 56px; height: 56px; border: 1px solid #e4e7ed; border-radius: 4px; cursor: pointer; }
.qa-none { color: #c0c4cc; }
</style>

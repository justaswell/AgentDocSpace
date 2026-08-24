<template>
  <div class="ds-page">
    <h1 class="ds-page-title">问答沉淀</h1>
    <p class="ds-page-sub">问答对由 agent 回答沉淀与 record_qa 写入产生；命中后可跳过整条搜索-阅读链路，节省 LLM 调用</p>

    <div class="ds-sheet">
      <div class="ds-toolbar">
        <el-input v-model="searchText" placeholder="搜索问题..." clearable style="width: 240px"
                  @clear="load" @keyup.enter="load" />
        <el-button @click="load" :icon="Search">搜索</el-button>
        <span class="ds-spacer" />
        <el-button @click="exportQa" :icon="Download">导出</el-button>
        <el-button @click="cleanup" :loading="cleanupLoading">合并去重</el-button>
        <el-button type="danger" plain @click="clearAll">一键清理</el-button>
        <span class="count">共 {{ total }} 条</span>
      </div>
      <el-table :data="rows" stripe v-loading="loading"
                empty-text="还没有问答对，agent 回答后会在此沉淀">
        <el-table-column prop="question" label="问题" min-width="260" show-overflow-tooltip />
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
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text @click="openEdit(row)">编辑</el-button>
            <el-button size="small" text type="danger" @click="deleteOne(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="ds-pagination" v-if="total > pageSize">
        <el-pagination
          v-model:current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next, total"
          @current-change="load"
        />
      </div>
    </div>

    <!-- 编辑弹窗 -->
    <el-dialog v-model="editVisible" title="编辑问答对" width="560px">
      <el-form label-width="90px">
        <el-form-item label="问题">
          <el-input v-model="editForm.question" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="回答摘要">
          <el-input v-model="editForm.answer_summary" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="片段">
          <el-input v-model="editForm.snippet" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" @click="saveEdit" :loading="editLoading">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, Download } from '@element-plus/icons-vue'
import api from '../api'

const rows = ref([])
const loading = ref(false)
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(20)
const searchText = ref('')
const cleanupLoading = ref(false)

const editVisible = ref(false)
const editLoading = ref(false)
const editForm = ref({ id: 0, question: '', answer_summary: '', snippet: '' })

async function load() {
  loading.value = true
  try {
    const params = { page: currentPage.value, page_size: pageSize.value }
    if (searchText.value) params.search = searchText.value
    const { data } = await api.get('/qa', { params })
    if (Array.isArray(data)) {
      // 兼容旧格式（全量数组）
      rows.value = data
      total.value = data.length
    } else {
      rows.value = data.items
      total.value = data.total
    }
  } finally {
    loading.value = false
  }
}

async function clearAll() {
  await ElMessageBox.confirm('将清空全部问答对，不可恢复，确认继续？', '一键清理', { type: 'warning' })
  await api.delete('/qa')
  ElMessage.success('已清理')
  load()
}

async function deleteOne(row) {
  await ElMessageBox.confirm(`确认删除该问答对？`, '删除', { type: 'warning' })
  await api.delete(`/qa/${row.id}`)
  ElMessage.success('已删除')
  load()
}

function openEdit(row) {
  editForm.value = { id: row.id, question: row.question,
                     answer_summary: row.answer_summary, snippet: row.snippet }
  editVisible.value = true
}

async function saveEdit() {
  editLoading.value = true
  try {
    await api.put(`/qa/${editForm.value.id}`, {
      question: editForm.value.question,
      answer_summary: editForm.value.answer_summary,
      snippet: editForm.value.snippet,
    })
    ElMessage.success('已保存')
    editVisible.value = false
    load()
  } finally {
    editLoading.value = false
  }
}

async function exportQa() {
  const resp = await api.get('/qa/export', { responseType: 'blob' })
  const url = URL.createObjectURL(resp.data)
  const a = document.createElement('a')
  a.href = url
  a.download = 'qa_export.json'
  a.click()
  URL.revokeObjectURL(url)
}

async function cleanup() {
  cleanupLoading.value = true
  try {
    const { data } = await api.post('/qa/cleanup')
    if (data.ok) {
      ElMessage.success(`合并完成：${data.merged_groups} 组，删除 ${data.deleted} 条冗余`)
    } else {
      ElMessage.warning(data.error || '合并失败')
    }
    load()
  } finally {
    cleanupLoading.value = false
  }
}

onMounted(() => { load() })
</script>

<style scoped>
.count { color: var(--ds-muted-soft); font-size: 13px; }
.qa-imgs { display: flex; gap: 6px; flex-wrap: wrap; }
.qa-thumb { width: 56px; height: 56px; border: 1px solid var(--ds-hairline); border-radius: var(--ds-radius-md); cursor: pointer; }
.qa-none { color: var(--ds-muted-soft); }
.ds-pagination { display: flex; justify-content: center; margin-top: 16px; }
</style>

<template>
  <div class="ds-page">
    <h1 class="ds-page-title">系统设置</h1>
    <p class="ds-page-sub">视觉、文本、向量化模型配置、资质归集复核模式</p>

    <!-- VLM 配置 -->
    <el-card header="视觉模型（VLM）配置">
      <el-form label-width="140px" style="max-width: 560px">
        <el-form-item label="Base URL">
          <el-input v-model="form.vision_base_url"
                    :placeholder="form.vision_configured ? '（已配置，留空不变；输入新值以更换）' : 'https://.../compatible-mode/v1'" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input v-model="form.vision_api_key" type="password" show-password
                    :placeholder="form.vision_api_key_set ? '（已配置，重新输入以更换）' : '未配置'" />
        </el-form-item>
        <el-form-item label="模型名">
          <el-select v-model="form.vision_model" allow-create filterable style="width: 100%">
            <el-option label="Qwen-VL-Plus" value="qwen-vl-plus" />
            <el-option label="Qwen-VL-Max" value="qwen-vl-max" />
            <el-option label="GLM-4V" value="glm-4v" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="save">保存配置</el-button>
          <el-button :loading="testingVlm" @click="testVlm">测试连通性</el-button>
        </el-form-item>
      </el-form>
      <el-alert v-if="vlmTestResult" :title="vlmTestResult.title"
                :type="vlmTestResult.ok ? 'success' : 'error'" :closable="true"
                style="margin-top: 12px" @close="vlmTestResult = null">
        <pre style="margin:0;white-space:pre-wrap">{{ vlmTestResult.detail }}</pre>
      </el-alert>
    </el-card>

    <!-- LLM 配置 -->
    <el-card header="文本模型（LLM）配置" style="margin-top: 16px">
      <el-alert type="info" :closable="false" style="margin-bottom: 16px">
        Base URL 和 API Key 留空则复用上方 VLM 配置。仅模型名默认使用独立的 LLM 模型。
      </el-alert>
      <el-form label-width="140px" style="max-width: 560px">
        <el-form-item label="Base URL">
          <el-input v-model="form.llm_base_url"
                    :placeholder="form.llm_configured ? '（已配置，留空不变；输入新值以更换）' : '留空则复用 VLM 配置'" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input v-model="form.llm_api_key" type="password" show-password
                    :placeholder="form.llm_api_key_set ? '（已配置，重新输入以更换）' : '留空则复用 VLM 配置'" />
        </el-form-item>
        <el-form-item label="模型名">
          <el-select v-model="form.llm_model" allow-create filterable style="width: 100%">
            <el-option label="Qwen-Plus" value="qwen-plus" />
            <el-option label="Qwen-Max" value="qwen-max" />
            <el-option label="Qwen-Turbo" value="qwen-turbo" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="save">保存配置</el-button>
          <el-button :loading="testingLlm" @click="testLlm">测试连通性</el-button>
        </el-form-item>
      </el-form>
      <el-alert v-if="llmTestResult" :title="llmTestResult.title"
                :type="llmTestResult.ok ? 'success' : 'error'" :closable="true"
                style="margin-top: 12px" @close="llmTestResult = null">
        <pre style="margin:0;white-space:pre-wrap">{{ llmTestResult.detail }}</pre>
      </el-alert>
    </el-card>

    <!-- Embedding 配置 -->
    <el-card header="向量化模型（Embedding）配置" style="margin-top: 16px">
      <el-alert type="info" :closable="false" style="margin-bottom: 16px">
        用于 QA 问答对语义检索。配置后 record_qa 自动合并近似问题、find_qa 按语义匹配；留空则降级为 bigram 词法匹配（旧逻辑）。
      </el-alert>
      <el-form label-width="140px" style="max-width: 560px">
        <el-form-item label="Base URL">
          <el-input v-model="form.embedding_base_url"
                    :placeholder="form.embedding_configured ? '（已配置，留空不变；输入新值以更换）' : 'https://.../compatible-mode/v1'" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input v-model="form.embedding_api_key" type="password" show-password
                    :placeholder="form.embedding_api_key_set ? '（已配置，重新输入以更换）' : '未配置'" />
        </el-form-item>
        <el-form-item label="模型名">
          <el-select v-model="form.embedding_model" allow-create filterable style="width: 100%">
            <el-option label="Text-Embedding-v3" value="text-embedding-v3" />
            <el-option label="Text-Embedding-v2" value="text-embedding-v2" />
            <el-option label="Text-Embedding-v1" value="text-embedding-v1" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="save">保存配置</el-button>
          <el-button :loading="testingEmbedding" @click="testEmbedding">测试连通性</el-button>
        </el-form-item>
      </el-form>
      <el-alert v-if="embeddingTestResult" :title="embeddingTestResult.title"
                :type="embeddingTestResult.ok ? 'success' : 'error'" :closable="true"
                style="margin-top: 12px" @close="embeddingTestResult = null">
        <pre style="margin:0;white-space:pre-wrap">{{ embeddingTestResult.detail }}</pre>
      </el-alert>
    </el-card>

    <!-- 资质复核模式 -->
    <el-card header="资质归集复核模式" style="margin-top: 16px">
      <el-alert type="info" :closable="false" style="margin-bottom: 16px">
        当文档某页含多张图片时，逐图复核方式：OCR 模式免费但依赖文字识别；VLM 模式直接看图判断，更准确但费钱；关闭则取最大图共用（旧逻辑）。单图页不受此设置影响。
      </el-alert>
      <el-form label-width="140px" style="max-width: 560px">
        <el-form-item label="复核模式">
          <el-radio-group v-model="form.qualification_recheck_mode">
            <el-radio value="ocr">OCR 逐图识别（默认）</el-radio>
            <el-radio value="vlm">VLM 逐图判断</el-radio>
            <el-radio value="off">关闭（旧逻辑）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="VLM 兜底">
          <el-switch v-model="form.qualification_vlm_fallback" />
          <span class="hint">
            开启后，OCR/LLM 判断无结果时兜底调用 VLM（费钱）；关闭则直接跳过
          </span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="save">保存配置</el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const form = reactive({
  vision_base_url: '',
  vision_api_key: '',
  vision_model: '',
  vision_api_key_set: false,
  vision_configured: false,
  llm_base_url: '',
  llm_api_key: '',
  llm_model: 'qwen-plus',
  llm_api_key_set: false,
  llm_configured: false,
  embedding_base_url: '',
  embedding_api_key: '',
  embedding_model: 'text-embedding-v3',
  embedding_api_key_set: false,
  embedding_configured: false,
  text_model: '',
  qualification_recheck_mode: 'ocr',
  qualification_vlm_fallback: false,
})

const testingVlm = ref(false)
const testingLlm = ref(false)
const testingEmbedding = ref(false)
const vlmTestResult = ref(null)
const llmTestResult = ref(null)
const embeddingTestResult = ref(null)

onMounted(async () => {
  await loadSettings()
})

async function loadSettings() {
  const { data } = await api.get('/settings')
  Object.assign(form, data)
  // VW-05: base_url 不再从后端回填，保持空值让用户重新输入
  form.vision_base_url = ''
  form.llm_base_url = ''
  form.vision_api_key = ''
  form.llm_api_key = ''
  form.embedding_base_url = ''
  form.embedding_api_key = ''
}

async function save() {
  const body = {
    vision_model: form.vision_model,
    llm_model: form.llm_model,
    embedding_model: form.embedding_model,
  }
  // VW-05: 仅当用户输入了新值才提交 base_url，避免空值覆盖已有配置
  if (form.vision_base_url) body.vision_base_url = form.vision_base_url
  if (form.llm_base_url) body.llm_base_url = form.llm_base_url
  if (form.embedding_base_url) body.embedding_base_url = form.embedding_base_url
  if (form.vision_api_key) body.vision_api_key = form.vision_api_key
  if (form.llm_api_key) body.llm_api_key = form.llm_api_key
  if (form.embedding_api_key) body.embedding_api_key = form.embedding_api_key
  if (form.qualification_recheck_mode) body.qualification_recheck_mode = form.qualification_recheck_mode
  body.qualification_vlm_fallback = form.qualification_vlm_fallback
  const { data } = await api.put('/settings', body)
  form.vision_api_key_set = data.vision_api_key_set
  form.llm_api_key_set = data.llm_api_key_set
  form.vision_configured = data.vision_configured
  form.llm_configured = data.llm_configured
  form.embedding_api_key_set = data.embedding_api_key_set
  form.embedding_configured = data.embedding_configured
  form.vision_base_url = ''
  form.llm_base_url = ''
  form.vision_api_key = ''
  form.llm_api_key = ''
  form.embedding_base_url = ''
  form.embedding_api_key = ''
  ElMessage.success('已保存')
}

async function testVlm() {
  testingVlm.value = true
  vlmTestResult.value = null
  try {
    // 先保存以便后端拿到最新配置
    await save()
    const { data } = await api.post('/settings/test', { type: 'vlm' })
    if (data.ok) {
      vlmTestResult.value = {
        ok: true,
        title: `VLM 连通正常（${data.model}）`,
        detail: `模型回复：${data.response}`,
      }
    } else {
      vlmTestResult.value = {
        ok: false,
        title: 'VLM 连接失败',
        detail: data.error || `HTTP ${data.status}`,
      }
    }
  } catch (e) {
    vlmTestResult.value = { ok: false, title: 'VLM 测试异常', detail: e.message || String(e) }
  } finally {
    testingVlm.value = false
  }
}

async function testLlm() {
  testingLlm.value = true
  llmTestResult.value = null
  try {
    await save()
    const { data } = await api.post('/settings/test', { type: 'llm' })
    if (data.ok) {
      llmTestResult.value = {
        ok: true,
        title: `LLM 连通正常（${data.model}）`,
        detail: `模型回复：${data.response}`,
      }
    } else {
      llmTestResult.value = {
        ok: false,
        title: 'LLM 连接失败',
        detail: data.error || `HTTP ${data.status}`,
      }
    }
  } catch (e) {
    llmTestResult.value = { ok: false, title: 'LLM 测试异常', detail: e.message || String(e) }
  } finally {
    testingLlm.value = false
  }
}

async function testEmbedding() {
  testingEmbedding.value = true
  embeddingTestResult.value = null
  try {
    await save()
    const { data } = await api.post('/settings/test', { type: 'embedding' })
    if (data.ok) {
      embeddingTestResult.value = {
        ok: true,
        title: `Embedding 连通正常（${data.model}）`,
        detail: data.response,
      }
    } else {
      embeddingTestResult.value = {
        ok: false,
        title: 'Embedding 连接失败',
        detail: data.error || `HTTP ${data.status}`,
      }
    }
  } catch (e) {
    embeddingTestResult.value = { ok: false, title: 'Embedding 测试异常', detail: e.message || String(e) }
  } finally {
    testingEmbedding.value = false
  }
}
</script>

<style scoped>
.hint { margin-left: 8px; font-size: 13px; color: var(--ds-muted-soft); }
</style>

<template>
  <div>
    <el-card header="视觉 API 配置">
      <el-form label-width="140px" style="max-width: 520px">
        <el-form-item label="Base URL">
          <el-input v-model="form.vision_base_url" placeholder="https://.../compatible-mode/v1" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input v-model="form.vision_api_key" type="password" show-password
                    :placeholder="form.vision_api_key_set ? '（已配置，重新输入以更换）' : '未配置'" />
        </el-form-item>
        <el-form-item label="模型名">
          <el-select v-model="form.vision_model" allow-create filterable style="width: 100%">
            <el-option label="Qwen-VL-Max" value="qwen-vl-max" />
            <el-option label="GLM-4V" value="glm-4v" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="save">保存</el-button>
        </el-form-item>
      </el-form>
    </el-card>
    <el-card header="实例信息" style="margin-top: 16px">
      <el-descriptions :column="2" border>
        <el-descriptions-item label="版本">M4 dev</el-descriptions-item>
        <el-descriptions-item label="升级通道">私有化交付时提供</el-descriptions-item>
      </el-descriptions>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, reactive } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const form = reactive({ vision_base_url: '', vision_api_key: '', vision_model: '', vision_api_key_set: false })

onMounted(async () => {
  const { data } = await api.get('/settings')
  Object.assign(form, data)
  form.vision_api_key = ''
})

async function save() {
  const body = { vision_base_url: form.vision_base_url, vision_model: form.vision_model }
  if (form.vision_api_key) body.vision_api_key = form.vision_api_key
  const { data } = await api.put('/settings', body)
  form.vision_api_key_set = data.vision_api_key_set
  form.vision_api_key = ''
  ElMessage.success('已保存')
}
</script>

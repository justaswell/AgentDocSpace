<template>
  <div class="ds-sheet">
    <div class="ds-toolbar">
      <el-radio-group
        v-model="status"
        @change="
          page = 1;
          load();
        "
        ><el-radio-button value="pending">待审核 {{ pending }}</el-radio-button
        ><el-radio-button value="approved">已通过</el-radio-button
        ><el-radio-button value="rejected"
          >已拒绝</el-radio-button
        ></el-radio-group
      ><span class="ds-spacer" /><el-button @click="load">刷新</el-button>
    </div>
    <el-table :data="rows" empty-text="暂无注册申请" v-loading="loading">
      <el-table-column
        prop="email"
        label="邮箱"
        min-width="200"
      /><el-table-column
        prop="phone"
        label="手机号"
        width="150"
      /><el-table-column
        prop="department_name"
        label="申请部门"
        min-width="120"
      /><el-table-column label="申请时间" width="175"
        ><template #default="{ row }">{{
          formatTime(row.created_at)
        }}</template></el-table-column
      ><el-table-column prop="reason" label="审核说明" min-width="150" />
      <el-table-column label="操作" width="150"
        ><template #default="{ row }"
          ><template v-if="row.status === 'pending'"
            ><el-button link type="primary" @click="openApprove(row)"
              >批准</el-button
            ><el-button link type="danger" @click="reject(row)"
              >拒绝</el-button
            ></template
          ><el-tag
            v-else
            :type="row.status === 'approved' ? 'success' : 'danger'"
            >{{ row.status === "approved" ? "已通过" : "已拒绝" }}</el-tag
          ></template
        ></el-table-column
      >
    </el-table>
    <el-pagination
      style="margin-top: 16px; justify-content: flex-end"
      layout="total,prev,pager,next"
      :total="total"
      v-model:current-page="page"
      :page-size="15"
      @current-change="load"
    />
    <el-dialog v-model="approvalOpen" title="批准注册申请" width="460px"
      ><p>{{ selected?.email }}</p>
      <el-form label-width="85px"
        ><el-form-item label="最终部门"
          ><el-select v-model="departmentId" style="width: 100%"
            ><el-option
              v-for="d in departments"
              :key="d.id"
              :value="d.id"
              :label="d.name" /></el-select></el-form-item
      ></el-form>
      <p style="color: var(--ds-muted-soft); font-size: 13px">
        批准后创建普通用户并发放 MCP 密钥，用户仅能查看自己的 MCP 配置。
      </p>
      <template #footer
        ><el-button @click="approvalOpen = false">取消</el-button
        ><el-button
          type="primary"
          :loading="submitting"
          :disabled="!departmentId"
          @click="approve"
          >确认批准</el-button
        ></template
      ></el-dialog
    >
  </div>
</template>
<script setup>
import { onMounted, onBeforeUnmount, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import api from "../api";
const emit = defineEmits(["pending", "approved"]);
const status = ref("pending"),
  rows = ref([]),
  total = ref(0),
  page = ref(1),
  pending = ref(0),
  loading = ref(false);
const approvalOpen = ref(false),
  selected = ref(null),
  departmentId = ref(null),
  departments = ref([]),
  submitting = ref(false);
let timer;
function formatTime(value) {
  return value
    ? new Date(value).toLocaleString("zh-CN", { hour12: false })
    : "—";
}
async function load() {
  loading.value = true;
  try {
    const { data } = await api.get("/registration-requests", {
      params: { status: status.value, page: page.value, page_size: 15 },
    });
    rows.value = data.items;
    total.value = data.total;
    pending.value = data.pending;
    emit("pending", data.pending);
  } finally {
    loading.value = false;
  }
}
async function openApprove(row) {
  const { data } = await api.get("/registration-requests/departments");
  departments.value = (Array.isArray(data) ? data : data.items).filter(
    (d) => !d.is_shared && !d.is_qualification,
  );
  selected.value = row;
  departmentId.value = departments.value.some((d) => d.id === row.department_id)
    ? row.department_id
    : null;
  approvalOpen.value = true;
}
async function approve() {
  submitting.value = true;
  try {
    await api.post(`/registration-requests/${selected.value.id}/approve`, {
      department_id: departmentId.value,
    });
    approvalOpen.value = false;
    ElMessage.success("已批准，用户现在可以登录");
    await load();
    emit("approved");
  } finally {
    submitting.value = false;
  }
}
async function reject(row) {
  try {
    const { value } = await ElMessageBox.prompt(
      "请输入拒绝原因，用户可在审核状态中查看。",
      "拒绝注册申请",
      {
        inputType: "textarea",
        inputValidator: (v) =>
          (!!v?.trim() && v.trim().length <= 500) || "请填写 1–500 字的原因",
        confirmButtonText: "确认拒绝",
        cancelButtonText: "取消",
      },
    );
    await api.post(`/registration-requests/${row.id}/reject`, {
      reason: value.trim(),
    });
    ElMessage.success("已拒绝");
    await load();
  } catch (e) {
    if (e !== "cancel" && e !== "close") return;
  }
}
onMounted(() => {
  load();
  timer = setInterval(load, 15000);
});
onBeforeUnmount(() => clearInterval(timer));
</script>

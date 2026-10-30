<template>
  <div class="ds-page">
    <h1 class="ds-page-title">用户管理</h1>
    <p class="ds-page-sub">
      普通用户通过注册申请开户；超管创建和管理部门管理员
    </p>

    <el-tabs v-if="canReview" v-model="activeTab"
      ><el-tab-pane label="用户列表" name="users" /><el-tab-pane
        :label="`注册审核${pendingCount ? `（${pendingCount}）` : ''}`"
        name="review"
    /></el-tabs>
    <RegistrationReview
      v-if="canReview"
      v-show="activeTab === 'review'"
      @pending="pendingCount = $event"
      @approved="load"
    />
    <div v-show="activeTab === 'users'" class="ds-sheet">
      <div class="ds-toolbar">
        <el-button v-if="canCreate" type="primary" @click="openCreate"
          >新建部门管理员</el-button
        >
        <span class="ds-spacer" />
        <el-button
          v-if="['admin', 'dept_admin'].includes(currentRole)"
          @click="viewSyncKey"
          >我的同步密钥</el-button
        >
      </div>
      <el-table :data="rows" stripe empty-text="暂无用户">
        <el-table-column label="姓名 / 邮箱" min-width="200"
          ><template #default="{ row }">{{
            row.email || row.username
          }}</template></el-table-column
        >
        <el-table-column prop="phone" label="手机号" min-width="140" />
        <el-table-column label="角色" width="130">
          <template #default="{ row }">
            <el-tag
              :type="
                { admin: 'warning', dept_admin: 'success', user: 'info' }[
                  row.role
                ] || 'info'
              "
            >
              {{
                { admin: "超管", dept_admin: "部门管理员", user: "普通用户" }[
                  row.role
                ] || row.role
              }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="部门" min-width="180">
          <template #default="{ row }">
            <span v-if="row.role === 'admin'">全部部门</span>
            <span v-else>{{ deptNames(row.department_ids) || "—" }}</span>
          </template>
        </el-table-column>
        <el-table-column label="密钥" width="110">
          <template #default="{ row }">
            <el-tag :type="row.has_key ? 'success' : 'info'" size="small">
              {{ row.has_key ? "已配置" : "未配置" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag
              :type="row.status === 'active' ? 'success' : 'danger'"
              size="small"
            >
              {{ row.status === "active" ? "正常" : "停用" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" min-width="320">
          <template #default="{ row }">
            <el-button
              v-if="canManage(row)"
              link
              type="primary"
              size="small"
              @click="openEdit(row)"
              >编辑</el-button
            >
            <el-button
              v-if="canManage(row)"
              link
              type="primary"
              size="small"
              :disabled="!row.has_key || row.status !== 'active'"
              @click="viewKey(row)"
              >查看密钥</el-button
            >
            <el-button
              v-if="canManage(row)"
              link
              type="primary"
              size="small"
              @click="genKey(row)"
              >{{ row.has_key ? "重新生成" : "生成密钥" }}</el-button
            >
            <el-popconfirm
              v-if="canManage(row)"
              title="吊销后该用户的所有 agent 连接将立即失效"
              @confirm="revoke(row)"
            >
              <template #reference
                ><el-button
                  link
                  type="danger"
                  size="small"
                  :disabled="!row.has_key"
                  >吊销</el-button
                ></template
              >
            </el-popconfirm>
            <el-button
              v-if="canManage(row)"
              link
              size="small"
              :type="row.status === 'active' ? 'warning' : 'success'"
              @click="toggleStatus(row)"
            >
              {{ row.status === "active" ? "停用" : "启用" }}
            </el-button>
            <el-popconfirm
              v-if="canManage(row)"
              title="删除后该账号与 agent 连接立即失效且不可恢复，确认删除？"
              @confirm="removeUser(row)"
            >
              <template #reference
                ><el-button link type="danger" size="small"
                  >删除</el-button
                ></template
              >
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        style="margin-top: 12px; justify-content: flex-end"
        layout="total, sizes, prev, pager, next"
        :total="total"
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :page-sizes="[10, 15, 20]"
        background
        @size-change="load"
        @current-change="load"
      />
    </div>

    <!-- 新建/编辑用户弹窗（M9：角色三态 + 部门控件三态；R2 改动 10：复用新建，提交 PATCH） -->
    <el-dialog
      v-model="dialogOpen"
      :title="editingId ? '编辑用户' : '新建部门管理员'"
      width="480px"
    >
      <el-form label-width="90px">
        <el-form-item label="姓名"
          ><el-input v-model="form.username"
        /></el-form-item>
        <el-form-item label="角色">
          <el-input
            :model-value="
              { admin: '超管', dept_admin: '部门管理员', user: '普通用户' }[
                form.role
              ]
            "
            disabled
          />
        </el-form-item>
        <el-form-item label="部门" required>
          <!-- 超管：全部部门只读展示（D8，后端不存 UserDepartment；共享区自动可见） -->
          <el-input
            v-if="form.role === 'admin'"
            value="全部部门"
            disabled
            style="width: 100%"
          />
          <el-select
            v-else-if="form.role === 'dept_admin'"
            v-model="form.department_ids"
            multiple
            placeholder="选择一个或多个部门（必选）"
            style="width: 100%"
          >
            <el-option
              v-for="d in selectableDepts"
              :key="d.id"
              :label="d.name"
              :value="d.id"
            />
          </el-select>
          <!-- 普通用户：多选必选（共享区自动可见，不列入选择） -->
          <el-select
            v-else
            v-model="form.department_ids"
            multiple
            placeholder="选择一个或多个部门（必选）"
            style="width: 100%"
          >
            <el-option
              v-for="d in selectableDepts"
              :key="d.id"
              :label="d.name"
              :value="d.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-if="form.role !== 'user' && currentRole === 'admin'"
          label="登录密码"
        >
          <el-input
            v-model="form.password"
            type="password"
            show-password
            :placeholder="
              editingId
                ? '留空保留原密码；重置后需重新登录后台'
                : '必填，至少 10 位，包含字母和数字'
            "
            autocomplete="new-password"
          />
        </el-form-item>
        <el-form-item v-if="!editingId" label="MCP 密钥">
          <el-switch v-model="form.generate_key" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button type="primary" @click="editingId ? saveEdit() : createUser()"
          >提交</el-button
        >
      </template>
    </el-dialog>

    <!-- 可重复查看的加密密钥 -->
    <el-dialog
      v-model="keyDialog"
      :title="keyKind === 'sync' ? '我的同步密钥' : 'MCP 密钥'"
      width="520px"
      :close-on-click-modal="false"
    >
      <el-alert
        type="warning"
        :closable="false"
        style="margin-bottom: 12px"
        title="密钥已加密保存，可再次查看；请勿分享给他人"
      />
      <el-input :model-value="plainKey" readonly class="plain-key-input">
        <template #append>
          <el-button @click="copyKey">复制</el-button>
        </template>
      </el-input>
      <div
        v-if="keyKind === 'mcp'"
        style="margin-top: 12px; font-size: 13px; color: var(--ds-muted-soft)"
      >
        复制到 .env：<code>DOCSPACE_API_KEY={{ plainKey }}</code>
      </div>
      <p
        v-if="keyKind === 'sync'"
        style="font-size: 13px; color: var(--ds-muted-soft)"
      >
        用于外部知识库同步。更改登录密码后密钥保持不变，权限随账号角色和部门设置生效。
      </p>
      <template #footer
        ><el-button type="primary" @click="keyDialog = false"
          >关闭</el-button
        ></template
      >
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import RegistrationReview from "./RegistrationReview.vue";
import api from "../api";

const canReview = ref(false);
const activeTab = ref("users");
const pendingCount = ref(0);
const rows = ref([]);
const total = ref(0);
const currentPage = ref(1);
const pageSize = ref(15);
const dialogOpen = ref(false);
const editingId = ref(null);
const form = reactive({
  username: "",
  role: "dept_admin",
  department_ids: [],
  generate_key: false,
  password: "",
});
// 当前登录角色（localStorage 由 Login.vue 写入）：dept_admin 编辑时角色控件禁用（后端仅超管可改角色）
const currentUser = JSON.parse(localStorage.getItem("docspace_user") || "{}");
const currentRole = currentUser.role || "";
const canCreate = currentRole === "admin";
const canManage = (row) =>
  row.id !== currentUser.id &&
  (currentRole === "admin" ||
    (currentRole === "dept_admin" && row.role === "user"));
const keyDialog = ref(false);
const plainKey = ref("");
const keyKind = ref("mcp");
const pollTimer = ref(null);

const deptNameMap = ref({});
const depts = ref([]);
// 共享区自动对所有用户可见（D4/D6），不作为「所属部门」供选择
const selectableDepts = computed(() =>
  depts.value.filter((d) => !d.is_shared && !d.is_qualification),
);

function deptNames(ids) {
  return (ids || []).map((id) => deptNameMap.value[id] || `#${id}`).join("、");
}

// 服务端分页（M10）：与 Audit.vue 同款模式，page-sizes 10/15/20 默认 15
async function load() {
  const params = { page: currentPage.value, page_size: pageSize.value };
  const { data } = await api.get("/users", { params });
  rows.value = data.items || [];
  total.value = data.total ?? rows.value.length;
}

// 部门下拉需全量（新建用户弹窗选择部门，不传分页参数——后端保持旧调用兼容）
async function loadDepts() {
  const { data } = await api.get("/departments");
  depts.value = Array.isArray(data) ? data : data.items || [];
  deptNameMap.value = Object.fromEntries(
    depts.value.map((d) => [d.id, d.name]),
  );
}

function validateDepartments() {
  if (form.role === "admin") return true;
  if (!selectableDepts.value.length) {
    ElMessage.warning("暂无可选部门，请先在「部门管理」创建部门空间");
    return false;
  }
  if (form.role === "dept_admin" && !form.department_ids.length) {
    ElMessage.warning("部门管理员须至少选择一个部门");
    return false;
  }
  if (form.role === "user" && !form.department_ids.length) {
    ElMessage.warning("请至少选择一个部门（共享区自动可见，无需选择）");
    return false;
  }
  return true;
}

async function createUser() {
  if (!form.username.trim()) {
    ElMessage.warning("请输入姓名");
    return;
  }
  if (!canCreate) return;
  if (!form.password) {
    ElMessage.warning("请输入部门管理员登录密码");
    return;
  }
  if (!validateDepartments()) return;
  const { data } = await api.post("/users", {
    ...form,
    username: form.username.trim(),
  });
  dialogOpen.value = false;
  form.password = "";
  if (data.key) showKey(data.key);
  ElMessage.success("用户已创建");
  load();
}

// R2 改动 10：编辑用户——复用新建弹窗（姓名 + 角色三态 + 部门三态），提交 PATCH
function openEdit(row) {
  editingId.value = row.id;
  form.username = row.username;
  form.role = row.role;
  form.department_ids =
    row.role === "admin" ? [] : [...(row.department_ids || [])];
  form.generate_key = false;
  form.password = "";
  loadDepts(); // 弹窗打开时重拉部门（新建部门后立刻可选）
  dialogOpen.value = true;
}

async function saveEdit() {
  if (!form.username.trim()) {
    ElMessage.warning("请输入姓名");
    return;
  }
  if (!validateDepartments()) return;
  await api.patch(`/users/${editingId.value}`, {
    username: form.username.trim(),
    role: form.role,
    department_ids: form.department_ids,
    ...(form.password ? { password: form.password } : {}),
  });
  dialogOpen.value = false;
  form.password = "";
  editingId.value = null;
  ElMessage.success("用户已更新");
  load();
}

// 新建弹窗打开时也重拉部门（部门新增后立刻可选；编辑弹窗同样处理）
function openCreate() {
  editingId.value = null;
  form.username = "";
  form.role = "dept_admin";
  form.department_ids = [];
  form.generate_key = false;
  form.password = "";
  loadDepts();
  dialogOpen.value = true;
}

function showKey(key, kind = "mcp") {
  keyKind.value = kind;
  plainKey.value = key;
  keyDialog.value = true;
}

async function viewSyncKey() {
  const { data } = await api.get("/sync-key");
  showKey(data.key, "sync");
}

async function viewKey(row) {
  const { data } = await api.get(`/users/${row.id}/key`);
  showKey(data.key);
}

async function genKey(row) {
  if (row.has_key) {
    try {
      await ElMessageBox.confirm(
        "重新生成后，旧密钥立即失效，已连接的客户端需要更新。",
        "重新生成密钥",
        { type: "warning" },
      );
    } catch {
      return;
    }
  }
  const { data } = await api.post(`/users/${row.id}/key`);
  showKey(data.key);
  load();
}

async function revoke(row) {
  await api.delete(`/users/${row.id}/key`);
  ElMessage.success("密钥已吊销");
  load();
}

async function toggleStatus(row) {
  await api.patch(`/users/${row.id}`, {
    status: row.status === "active" ? "disabled" : "active",
  });
  load();
}

async function removeUser(row) {
  await api.delete(`/users/${row.id}`);
  ElMessage.success("已删除");
  load();
}

function copyKey() {
  // 三层降级（同 Docs.vue）：① Clipboard API（安全上下文）→ ② execCommand（http://IP）→ ③ 自动全选 + 提示 Ctrl+C
  const text = plainKey.value;
  const ok = () => ElMessage.success("已复制");
  const fallback = () => {
    try {
      const tmp = document.createElement("textarea");
      tmp.value = text;
      tmp.style.cssText = "position:fixed;opacity:0";
      document.body.appendChild(tmp);
      tmp.select();
      const done = document.execCommand("copy");
      document.body.removeChild(tmp);
      if (done) return ok();
    } catch {
      /* 继续兜底 */
    }
    const input = document.querySelector(".plain-key-input input");
    if (input) input.select();
    ElMessage.warning("复制失败，已帮你全选密钥，请按 Ctrl+C 复制");
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(ok).catch(fallback);
  } else {
    fallback();
  }
}

onMounted(() => {
  api.get("/registration-requests/capabilities").then(({ data }) => {
    canReview.value = data.can_review;
  });
  load();
  loadDepts();
  pollTimer.value = setInterval(load, 10000);
});
onBeforeUnmount(() => {
  if (pollTimer.value) clearInterval(pollTimer.value);
});
</script>

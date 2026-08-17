# 部门管理 + 下载源文件 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 管理后台补齐部门管理能力（列表/新建/删除 + 文档页部门下拉修复），并支持直接下载文档源文件（不门控 is_exportable，留审计）。

**Architecture:** 后端全部改动集中在 `src/docspace/admin.py`（新增 `GET /api/admin/departments` 与 `GET /api/admin/docs/{doc_id}/download`，沿用现有 `_auth_header`/`_tenant_or_403` 模式），源文件直接从对象存储读原始字节（key 固定 `docs/{doc_id}`，`services.ingest_document` 写入处）。前端 `Users.vue` 加部门卡片（列表/新建/删除），`Docs.vue` 部门下拉改为调新接口并支持"全部"过滤，加下载按钮；`Audit.vue` 动作筛选表补 `download`。MCP/agent 侧零改动。

**Tech Stack:** FastAPI（python 后端，`.venv`）、Vue3 + Element Plus（`web/`）、pytest + httpx ASGITransport（后端测试）、`npm run build`（前端验证，项目无 vitest 基建）。

## Global Constraints

- **不门控**：后台下载对租户内所有文档可用，不检查 `is_exportable`（该开关是 agent 导出语义，与本功能无关），代码注释中写明这一决策。
- **留审计**：每次下载在 `audit_logs` 落一行 `action="download"`, `object_type="document"`, `object_id=doc.id`, `detail=doc.path`, `result="ok"`，用户取 `payload.get("user_id")`。
- 后端报错/注释用中文，与现有代码一致。
- 本方案**无数据库结构变更**（不新增表/列），不需要 `scripts.upgrade` 参与。
- 后端测试：`python -m pytest tests/xxx.py -v`（pyproject 已配 `pythonpath=src`、`asyncio_mode=auto`，无需 PYTHONPATH）；前端验证：`cd web && npm run build`。
- 测试沿用 `tests/test_admin_crud.py` 的既有模式：`seeded` fixture（sqlite + `seed_demo` + 往技术部 ingest 一个 `方案.md`）+ `_client()` + `_login()` + `_h(token)`。
- 提交信息沿用仓库中文风格（`feat:`/`docs:`），并带 `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`。

---

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `src/docspace/admin.py` | 修改 | 新增 `GET /departments`（含 doc_count）、`GET /docs/{doc_id}/download`（读存储+审计）；`/docs` 列表响应补 `original_name`；新增 `Response`/`mimetypes`/`quote` 导入 |
| `tests/test_admin_departments.py` | 新建 | 部门列表/新建重名 409/删除冲突与删除成功/vendor 未进实例 403 |
| `tests/test_admin_download.py` | 新建 | 下载字节与 Content-Disposition/审计留痕/未认证 401/不存在 404 |
| `web/src/views/Users.vue` | 修改 | 顶部加"部门空间"卡片（列表/新建弹窗/删除），保留现有用户卡片 |
| `web/src/views/Docs.vue` | 修改 | 下拉改调 `GET /departments` + "全部部门"选项 + 表格按选中部门过滤（computed）；删除死代码 `/dashboard` 调用；加"下载"按钮 |
| `web/src/views/Audit.vue` | 修改 | `actions` 数组补 `'download'` |
| `README.md` | 修改 | 追加 M6 冒烟验证记录（仓库惯例） |

---

### Task 1: 后端部门列表接口 `GET /api/admin/departments`

**Files:**
- Modify: `src/docspace/admin.py`（在 `delete_department` 端点之后插入）
- Test: `tests/test_admin_departments.py`（新建）

**Interfaces:**
- Consumes: `_auth_header`（JWT）、`_tenant_or_403`、`session_scope`、`Department`/`Document` 模型（均已存在）
- Produces: `GET /api/admin/departments` → `list[{id:int, name:str, is_shared:bool, doc_count:int}]`（按 id 升序；本租户过滤）

- [ ] **Step 1: 写失败测试**

创建 `tests/test_admin_departments.py`（复制 `test_admin_crud.py` 的 fixture/工具函数模式）：

```python
import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "# 方案\n内容".encode())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_list_departments_with_doc_count(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/departments", headers=_h(t))
        assert r.status_code == 200
        rows = {d["name"]: d for d in r.json()}
        assert set(rows) == {"法务部", "技术部", "共享区"}
        assert rows["技术部"]["doc_count"] == 1
        assert rows["法务部"]["doc_count"] == 0
        assert rows["共享区"]["is_shared"] is True


async def test_create_duplicate_department_409(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/departments", json={"name": "新部门"}, headers=_h(t))
        assert r.status_code == 200
        r2 = await c.post("/api/admin/departments", json={"name": "新部门"}, headers=_h(t))
        assert r2.status_code == 409


async def test_delete_department_conflict_and_ok(seeded):
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            tech = s.query(Department).filter(Department.name == "技术部").first()
            tech_id = tech.id
        r = await c.delete(f"/api/admin/departments/{tech_id}", headers=_h(t))
        assert r.status_code == 409  # 部门下还有文档
        r2 = await c.post("/api/admin/departments", json={"name": "空部门"}, headers=_h(t))
        dept_id = r2.json()["id"]
        r3 = await c.delete(f"/api/admin/departments/{dept_id}", headers=_h(t))
        assert r3.status_code == 200


async def test_vendor_needs_enter_instance(seeded):
    async with _client() as c:
        t = await _login(c, "vendor_ops", "vendor123")
        r = await c.get("/api/admin/departments", headers=_h(t))
        assert r.status_code == 403
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_admin_departments.py -v`
Expected: `test_list_departments_with_doc_count` FAIL（404 Not Found）；create/delete 两个测试因接口已存在应 PASS；`test_vendor_needs_enter_instance` FAIL。

- [ ] **Step 3: 实现接口**

在 `src/docspace/admin.py` 的 `delete_department` 函数之后插入：

```python
@router.get("/departments")
def list_departments(payload: dict = Depends(_auth_header)):
    """部门列表（含文档数，管理后台部门管理用）。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        depts = (session.query(Department)
                 .filter(Department.tenant_id == tenant_id)
                 .order_by(Department.id).all())
        rows = []
        for dep in depts:
            cnt = session.query(Document).filter(Document.department_id == dep.id).count()
            rows.append({"id": dep.id, "name": dep.name, "is_shared": dep.is_shared,
                         "doc_count": cnt})
        return rows
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/test_admin_departments.py -v`
Expected: 4 passed。

- [ ] **Step 5: 全量回归**

Run: `.venv/bin/python -m pytest`
Expected: 89 passed + 4 new = 93 passed，无失败。

- [ ] **Step 6: 提交**

```bash
git add src/docspace/admin.py tests/test_admin_departments.py
git commit -m "feat: 部门列表接口（含文档数）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 2: 后端下载源文件 `GET /api/admin/docs/{doc_id}/download`

**Files:**
- Modify: `src/docspace/admin.py`（`list_docs_admin` 响应补 `original_name`；在 `delete_doc` 端点之后插入下载端点；顶部导入补 `Response`、`mimetypes`、`quote`）
- Test: `tests/test_admin_download.py`（新建）

**Interfaces:**
- Consumes: `get_storage().get(tenant_id, f"docs/{doc_id}")`（返回原始 bytes；缺失时 MinIO/LocalStorage 均抛异常）、`docspace.audit.log`、`_tenant_or_403`
- Produces: `GET /api/admin/docs/{doc_id}/download` → 200 原始字节 + `Content-Disposition: attachment; filename*=UTF-8''<quoted>`；404（文档不存在/源文件缺失）；401（未认证）；403（vendor 未进实例）。同时 `GET /api/admin/docs` 每条响应新增 `original_name` 字段。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_admin_download.py`（fixture/工具函数与 Task 1 相同，可复制）：

```python
import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import AuditLog, Base, Department, Document
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "# 方案\n内容".encode())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_download_source_file_and_audit(seeded):
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            doc = s.query(Document).first()
            doc_id = doc.id
        r = await c.get(f"/api/admin/docs/{doc_id}/download", headers=_h(t))
        assert r.status_code == 200
        assert r.content == "# 方案\n内容".encode()  # 与 ingest 时一致，且不受 is_exportable 影响（默认 False）
        assert r.headers["content-disposition"].startswith("attachment")
        assert "filename*=UTF-8''" in r.headers["content-disposition"]
        # 审计留痕
        with session_scope() as s:
            rows = (s.query(AuditLog).filter(AuditLog.action == "download",
                                             AuditLog.object_id == doc_id).all())
            assert len(rows) == 1
            assert rows[0].detail == "方案.md" and rows[0].result == "ok"


async def test_download_unauthorized(seeded):
    async with _client() as c:
        r = await c.get("/api/admin/docs/1/download")
        assert r.status_code == 401


async def test_download_not_found(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/docs/9999/download", headers=_h(t))
        assert r.status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_admin_download.py -v`
Expected: 3 tests FAIL（404 Not Found）。

- [ ] **Step 3: 实现下载端点**

`src/docspace/admin.py` 顶部导入改为：

```python
import mimetypes
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Response, UploadFile
```

`list_docs_admin` 的返回字典补 `original_name`（`"original_name": d.original_name,` 加在 `"path"` 之后）。

在 `delete_doc` 端点之后、`create_department` 之前插入：

```python
@router.get("/docs/{doc_id}/download")
def download_doc(doc_id: int, payload: dict = Depends(_auth_header)):
    """下载源文件（管理后台）。不门控 is_exportable：管理员对租户内文档有全权，
    该开关是 agent 侧导出语义，与此无关；每次下载留审计痕迹。"""
    from docspace.audit import log
    from docspace.storage import get_storage

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = session.query(Document).filter(
            Document.id == doc_id, Document.tenant_id == tenant_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        try:
            data = get_storage().get(tenant_id, f"docs/{doc.id}")
        except Exception:
            raise HTTPException(status_code=404, detail="源文件缺失，请重新上传")
        log(session, tenant_id, payload.get("user_id"), "download", "document",
            doc.id, detail=doc.path, result="ok")
        session.commit()
    media_type = mimetypes.guess_type(doc.original_name)[0] or "application/octet-stream"
    disposition = f"attachment; filename*=UTF-8''{quote(doc.original_name)}"
    return Response(content=data, media_type=media_type,
                    headers={"Content-Disposition": disposition})
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/test_admin_download.py -v`
Expected: 3 passed。

- [ ] **Step 5: 全量回归**

Run: `.venv/bin/python -m pytest`
Expected: 96 passed（93 + 3），无失败。

- [ ] **Step 6: 提交**

```bash
git add src/docspace/admin.py tests/test_admin_download.py
git commit -m "feat: 管理后台下载源文件（不门控，留审计）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 3: 前端部门管理 + 文档页部门下拉修复

**Files:**
- Modify: `web/src/views/Users.vue`（顶部加部门卡片，保留用户卡片）
- Modify: `web/src/views/Docs.vue`（下拉改调 `GET /departments`、加"全部部门"、表格 computed 过滤、删死代码）

**Interfaces:**
- Consumes: Task 1 的 `GET /api/admin/departments`（`[{id, name, is_shared, doc_count}]`）；`POST /api/admin/departments`、`DELETE /api/admin/departments/{id}`（已存在，409 时 axios 拦截器会弹出 `detail`）

- [ ] **Step 1: Users.vue 加部门空间卡片**

在 `web/src/views/Users.vue` 模板最外层 `<div>` 内、现有用户 `el-card` **之前**插入部门卡片；`<script setup>` 补部门状态与函数；`onMounted` 同时加载部门：

```vue
    <el-card style="margin-bottom: 16px">
      <div class="toolbar">
        <el-button type="primary" @click="deptDialog = true">新建部门</el-button>
        <span class="spacer" />
      </div>
      <el-table :data="depts" stripe empty-text="暂无部门空间">
        <el-table-column prop="name" label="部门" min-width="160" />
        <el-table-column label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="row.is_shared ? 'success' : 'info'" size="small">
              {{ row.is_shared ? '共享区' : '部门空间' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="doc_count" label="文档数" width="100" />
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-popconfirm :title="row.doc_count ? '部门下还有文档，无法删除' : '确认删除该部门？'"
                           @confirm="removeDept(row)">
              <template #reference><el-button link type="danger">删除</el-button></template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
```

在 `</el-card>`（用户卡片结束）之后、`</div>` 之前插入新建部门弹窗：

```vue
    <!-- 新建部门弹窗 -->
    <el-dialog v-model="deptDialog" title="新建部门" width="420px">
      <el-form label-width="90px">
        <el-form-item label="部门名"><el-input v-model="deptForm.name" /></el-form-item>
        <el-form-item label="共享区">
          <el-switch v-model="deptForm.is_shared" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="deptDialog = false">取消</el-button>
        <el-button type="primary" @click="createDept">提交</el-button>
      </template>
    </el-dialog>
```

`<script setup>` 中 `const users = ref([])` 之后追加：

```js
const depts = ref([])
const deptDialog = ref(false)
const deptForm = reactive({ name: '', is_shared: false })

async function loadDepts() {
  const { data } = await api.get('/departments')
  depts.value = data
}

async function createDept() {
  await api.post('/departments', deptForm)
  deptDialog.value = false
  deptForm.name = ''
  deptForm.is_shared = false
  ElMessage.success('部门已创建')
  loadDepts()
}

async function removeDept(row) {
  await api.delete(`/departments/${row.id}`)
  ElMessage.success('已删除')
  loadDepts()
}
```

`onMounted(load)` 改为 `onMounted(() => { load(); loadDepts() })`。

- [ ] **Step 2: Docs.vue 修复部门下拉与过滤**

`web/src/views/Docs.vue`：

模板下拉加"全部部门"选项（`<el-select>` 块整体替换）：

```vue
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
```

表格 `:data="docs"` 改为 `:data="visibleDocs"`。

`<script setup>` 的 `load()` 整体替换（删除死代码 `/dashboard` 调用，下拉数据改调新接口）：

```js
async function load() {
  const [{ data: docsData }, { data: deptRows }] = await Promise.all([
    api.get('/docs'),
    api.get('/departments'),
  ])
  docs.value = docsData
  depts.value = deptRows
}

const visibleDocs = computed(() =>
  dept.value ? docs.value.filter((d) => d.dept === dept.value) : docs.value,
)
```

`import { onMounted, ref } from 'vue'` 改为 `import { computed, onMounted, ref } from 'vue'`。
`<el-select>` 上的 `@change="load"` 移除（表格过滤已由 computed 响应式驱动，下拉只决定上传目标）。

- [ ] **Step 3: 构建验证**

Run: `cd web && npm run build`
Expected: 构建成功，无编译错误。

- [ ] **Step 4: 提交**

```bash
git add web/src/views/Users.vue web/src/views/Docs.vue
git commit -m "feat: 部门管理 UI + 文档页部门下拉修复" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 4: 文档下载按钮 + 审计动作表补 download

**Files:**
- Modify: `web/src/views/Docs.vue`（操作列加"下载"按钮）
- Modify: `web/src/views/Audit.vue`（`actions` 数组补 `'download'`）

**Interfaces:**
- Consumes: Task 2 的 `GET /api/admin/docs/{doc_id}/download` 与 `/docs` 列表新增的 `original_name` 字段

- [ ] **Step 1: Docs.vue 加下载按钮**

操作列模板（现有删除按钮之前）：

```vue
            <el-button link type="primary" @click="download(row)">下载</el-button>
```

`remove` 函数之后追加（axios blob 下载，文件名用原始名；响应出错时拦截器提示 `err.message`，blob 错误体无 detail 属预期）：

```js
async function download(row) {
  const res = await api.get(`/docs/${row.id}/download`, { responseType: 'blob' })
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = row.original_name || row.path.split('/').pop()
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success('已开始下载')
}
```

- [ ] **Step 2: Audit.vue 补动作**

`web/src/views/Audit.vue` 的 `actions` 数组 `'upload'` 与 `'delete'` 之间补 `'download'`：

```js
const actions = ['read', 'search', 'describe', 'find_qa', 'record_qa', 'upload', 'download', 'delete', 'key_generate', 'key_revoke']
```

- [ ] **Step 3: 构建验证**

Run: `cd web && npm run build`
Expected: 构建成功。

- [ ] **Step 4: 提交**

```bash
git add web/src/views/Docs.vue web/src/views/Audit.vue
git commit -m "feat: 文档下载按钮 + 审计动作表补 download" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 5: 冒烟验证 + README 记录（仓库惯例）

**Files:**
- Modify: `README.md`（追加 M6 冒烟验证记录）

- [ ] **Step 1: 后端全量回归**

Run: `.venv/bin/python -m pytest`
Expected: 96 passed。

- [ ] **Step 2: 手工冒烟（真实 MySQL/MinIO，本机服务已在跑）**

```bash
PYTHONPATH=src .venv/bin/uvicorn docspace.main:app --port 8000 &
# 1) 部门列表
curl -s -X POST localhost:8000/api/admin/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin123"}' | tee /tmp/tok.json | .venv/bin/python -m json.tool
TOKEN=$(cd /tmp && .venv/bin/python -c "import json;print(json.load(open('/tmp/tok.json'))['token'])" 2>/dev/null)
curl -s localhost:8000/api/admin/departments -H "Authorization: Bearer $TOKEN" | .venv/bin/python -m json.tool
# 2) 下载源文件（doc 1 = 冒烟/测试.md）
curl -s -D /tmp/h.txt -o /tmp/dl.bin localhost:8000/api/admin/docs/1/download -H "Authorization: Bearer $TOKEN"
grep -i content-disposition /tmp/h.txt && cat /tmp/dl.bin
# 3) 审计留痕（应见 download 一行）
curl -s "localhost:8000/api/admin/audit?action=download" -H "Authorization: Bearer $TOKEN" | .venv/bin/python -m json.tool
kill %1
```

Expected: 部门列表 3 条（法务部/技术部/共享区，技术部 doc_count=16 视上传情况）；下载返回原始文件字节 + `filename*=UTF-8''` 头；审计查询返回 download 记录。

- [ ] **Step 3: README 追加 M6 冒烟记录**

在 README 项目总览表格后按既有 M5 记录格式追加"## M6 管理后台补全冒烟验证记录"：验证日期 2026-08-17、环境本机 WSL2（真实 MySQL + MinIO）、验证链路（部门列表含文档数/新建/删除冲突 409/下载字节一致/不门控 is_exportable 默认 False 仍可下载/审计留痕）+ 坑位（管理后台下载不门控开关为 agent 语义，审计动作 download）。

- [ ] **Step 4: 提交**

```bash
git add README.md
git commit -m "docs: M6 冒烟验证记录（部门管理 + 下载源文件）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

## Self-Review

- **规格覆盖**：部门列表后端（T1）✓ 部门管理前端 UI（T3）✓ 文档页下拉修复/全部过滤（T3）✓ 下载端点（T2）✓ 不门控（T2 无 `is_exportable` 判断 + 注释写明）✓ 留审计（T2 `log(..., "download", ...)` + T4 Audit.vue 补动作）✓ 前端下载按钮（T4）✓ README 冒烟记录（T5）✓
- **占位符扫描**：所有步骤含可执行代码/命令，无 TBD。
- **类型一致性**：审计动作统一 `"download"`、对象类型 `"document"`、端点 `/docs/{doc_id}/download`、前端函数 `download(row)`、字段 `original_name`（T2 后端响应 → T4 前端消费）一致；`visibleDocs` computed 在 T3 定义并被模板引用，无跨任务名称漂移。
- **越权口径**：下载 404 与"文档不存在"同口径（不泄露跨租户文档存在性），与现有 `delete_doc` 一致。

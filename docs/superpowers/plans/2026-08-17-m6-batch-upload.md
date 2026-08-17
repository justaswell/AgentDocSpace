# 文件夹批量上传 实施计划（修订版）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 管理后台支持**选择文件夹**上传：一次把文件夹中所有能解析的文档（递归含子目录）全部上传到当前部门空间，**不设文档数限制**，逐文件独立处理并展示结果。

**Architecture:** 浏览器原生 `<input type="file" webkitdirectory multiple>` 支持选文件夹（el-upload 不暴露该能力，故不用 el-upload），文件对象自带 `webkitRelativePath`（如 `方案包/子目录/a.md`）——把它作为部门内相对路径。**传输技巧**：`FormData.append('file', raw, webkitRelativePath)` 第三参数把相对路径作为 multipart 文件名字段发给后端，后端 `path` 缺省取 `f.filename`（上一版批量端点的既有逻辑），**后端零新增逻辑**。前端按白名单（txt/md/pdf/docx/pptx/xlsx/doc/ppt/xls，与后端 `TEXT_FORMATS` + `pipeline._HANDLERS` 一致）过滤"能解析"的文档，被过滤的单独提示跳过。一次请求提交全部文件（后端 `list[UploadFile]` 无数量限制），逐文件独立事务隔离失败。nginx 反代层默认 `client_max_body_size 1m` 会挡大文件夹请求，交付配置需放开。MCP/agent 侧零改动。

**Tech Stack:** 原生 File API（`webkitdirectory`/`webkitRelativePath`，Chrome/Edge/Firefox/Safari 均支持）、FastAPI `list[UploadFile]` multipart、pytest + httpx（`files=[("file", ("批量包/子/a.md", ...))]` 模拟带目录文件名）、nginx.conf 静态校验。

## Global Constraints

- **字段名保持 `file`**：签名 `list[UploadFile]` 但字段名不变，单文件旧请求自动兼容。
- **每文件 path = 其 `webkitRelativePath`**（含顶层文件夹名与子目录结构，如 `方案包/子/a.md`）；由 multipart 文件名字段承载，后端 `path` 参数不再被批量请求使用（保留参数以兼容旧单文件调用）。
- **只传能解析的格式**：前端白名单 `txt/md/pdf/docx/pptx/xlsx/doc/ppt/xls`，其余（含图片——PaddleOCR 未装保持 pending，不属"能解析"）跳过并在页面提示。
- **不设文档数限制**：后端 `list[UploadFile]` 天然不限；前端移除一切 limit；nginx `client_max_body_size 0`（不限制请求体大小，交付层必须，否则默认 1m 挡批量）。
- **逐文件隔离**：单个文件失败（重复路径等）返回 `{path, error}` 条目，不中断整批。
- **审计补全**：每文件一条 `audit_logs`（`action="upload"`, `object_id=doc.id`, `detail=path`, `result="ok"|"failed"`）。
- 响应结构：`list[{id, path, status}]`，失败条目 `{path, error}`——调用方仅前端与 `tests/test_admin_crud.py::test_upload_doc`，同步适配。
- 本方案**无数据库结构变更**。
- 后端测试：`python -m pytest tests/xxx.py -v`；前端验证：`cd web && npm run build`（无 vitest 基建）。
- 报错/注释中文；提交信息沿用仓库风格并带 `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`。

---

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `src/docspace/admin.py` | 修改 | `/upload` 签名改 `list[UploadFile]`，逐文件独立 session + 审计，path 缺省取 `f.filename` |
| `tests/test_admin_upload_batch.py` | 新建 | 批量多文件/子目录 path/重复路径隔离/部门 404/未认证 401/审计留痕 |
| `tests/test_admin_crud.py` | 修改 | `test_upload_doc` 适配响应结构（dict → list[0]） |
| `deploy/nginx.conf` | 修改 | `/api/` 块加 `client_max_body_size 0`（放开上传体积） |
| `tests/test_deploy.py` | 修改 | `test_nginx_proxies_api_and_mcp` 补 `client_max_body_size` 断言 |
| `web/src/views/Docs.vue` | 修改 | 原生 input `webkitdirectory` 选文件夹 + 白名单过滤 + 跳过提示 + 上传按钮/进度/结果区，移除 el-upload |
| `README.md` | 修改 | 追加文件夹批量上传冒烟验证记录 |

---

### Task 1: 后端批量上传端点 + 审计 + 测试

**Files:**
- Modify: `src/docspace/admin.py`（`upload_doc_admin` 整体替换）
- Create: `tests/test_admin_upload_batch.py`
- Modify: `tests/test_admin_crud.py:57-64`（`test_upload_doc` 适配）

**Interfaces:**
- Consumes: `ingest_document(session, tenant_id, department_id, path, original_name, data)`（内部自 commit，失败置 pending/failed 不外抛）、`docspace.audit.log`、`_tenant_or_403`
- Produces: `POST /api/admin/upload`（multipart：`file` 字段可多个，每个文件名即部门内相对路径（可含 `/`）+ `dept` + 可选 `path`）→ `list[{id:int, path:str, status:str}]`；失败条目 `{path:str, error:str}`。`dept` 不存在 → 404 整批拒绝；未认证 → 401。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_admin_upload_batch.py`（fixture/工具函数沿用 `test_admin_crud.py` 模式；httpx 的 `files` 元组第二元素支持带 `/` 的文件名，模拟 `webkitRelativePath`）：

```python
import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import AuditLog, Base, Department, Document
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_upload_batch_multiple(seeded):
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A\n正文".encode(), "text/markdown")),
                 ("file", ("b.md", "# B\n正文".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 2
        assert all(row["status"] == "ready" for row in rows)
        assert {row["path"] for row in rows} == {"a.md", "b.md"}
        with session_scope() as s:
            assert s.query(Document).count() == 2
            # 审计：每文件一条 upload
            audit = s.query(AuditLog).filter(AuditLog.action == "upload").all()
            assert len(audit) == 2


async def test_upload_filename_with_subdir(seeded):
    """文件夹上传：multipart 文件名为 webkitRelativePath（含顶层文件夹/子目录）→
    path 保留目录结构且格式仍按后缀识别。"""
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("方案包/子目录/a.md", "# 子文档\n正文".encode(), "text/markdown")),
                 ("file", ("方案包/b.pptx", b"", "application/octet-stream"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 2
        assert rows[0]["path"] == "方案包/子目录/a.md"
        assert rows[0]["status"] == "ready"


async def test_upload_batch_duplicate_path_isolated(seeded):
    """同批重复路径：第一条成功，第二条返回 error，不中断整批。"""
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A".encode(), "text/markdown")),
                 ("file", ("a.md", "# A2".encode(), "text/markdown")),
                 ("file", ("b.md", "# B".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 3
        ok = [row for row in rows if "id" in row]
        err = [row for row in rows if "error" in row]
        assert len(ok) == 2 and len(err) == 1
        assert err[0]["path"] == "a.md"
        assert "error" in err[0] and err[0]["error"]


async def test_upload_batch_dept_not_found(seeded):
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "不存在的部门"}, headers=_h(t))
        assert r.status_code == 404


async def test_upload_batch_unauthorized(seeded):
    async with _client() as c:
        files = [("file", ("a.md", "# A".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files, data={"dept": "技术部"})
        assert r.status_code == 401
```

修改 `tests/test_admin_crud.py` 的 `test_upload_doc`（响应从 dict 变 list，兼容性断言：单文件旧字段调用仍可用）：

```python
async def test_upload_doc(seeded):
    async with _client() as c:
        t = await _login(c)
        files = {"file": ("新文档.md", "# 新文档\n正文".encode(), "text/markdown")}
        data = {"dept": "技术部", "path": "新文档.md"}
        r = await c.post("/api/admin/upload", files=files, data=data, headers=_h(t))
        assert r.status_code == 200
        assert r.json()[0]["status"] == "ready"
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_admin_upload_batch.py tests/test_admin_crud.py::test_upload_doc -v`
Expected: 新测试 5 个 FAIL；`test_upload_doc` FAIL（响应还是 dict，`[0]` 取不到）。

- [ ] **Step 3: 实现批量端点**

`src/docspace/admin.py` 的 `upload_doc_admin` 整体替换：

```python
@router.post("/upload")
async def upload_doc_admin(file: list[UploadFile] = File(...), dept: str = Form(...),
                           path: str | None = Form(None),
                           payload: dict = Depends(_auth_header)):
    """批量上传（file 字段可多个，同批一个部门）。文件名即部门内相对路径，
    文件夹上传时前端以 webkitRelativePath 作文件名（含子目录）。逐文件独立
    事务：单个失败（如重复路径）返回 error 条目，不中断整批。每文件留审计。"""
    from docspace.audit import log
    from docspace.services import ingest_document

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dep = (session.query(Department)
               .filter(Department.tenant_id == tenant_id, Department.name == dept).first())
        if dep is None:
            raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
    results = []
    for f in file:
        try:
            data = await f.read()
            p = path or (f.filename or "未命名")
            with session_scope() as session:
                doc = ingest_document(session, tenant_id, dep.id, p, f.filename or p, data)
                log(session, tenant_id, payload.get("user_id"), "upload", "document",
                    doc.id, detail=p,
                    result="ok" if doc.status == "ready" else "failed")
                session.commit()
            results.append({"id": doc.id, "path": p, "status": doc.status})
        except Exception as e:
            results.append({"path": getattr(f, "filename", "?"), "error": str(e)[:200]})
    return results
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/test_admin_upload_batch.py tests/test_admin_crud.py::test_upload_doc -v`
Expected: 6 passed。

- [ ] **Step 5: 全量回归**

Run: `.venv/bin/python -m pytest`
Expected: 96 + 5 = 101 passed，无失败。

- [ ] **Step 6: 提交**

```bash
git add src/docspace/admin.py tests/test_admin_upload_batch.py tests/test_admin_crud.py
git commit -m "feat: 批量上传（文件名即相对路径，逐文件隔离 + 审计）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 2: nginx 放开上传体积（交付层）

**Files:**
- Modify: `deploy/nginx.conf`（`/api/` 块）
- Modify: `tests/test_deploy.py`（`test_nginx_proxies_api_and_mcp` 补断言）

**Interfaces:**
- 无（独立静态配置变更；被 Task 4 冒烟覆盖）

- [ ] **Step 1: 改配置**

`deploy/nginx.conf` 的 `location /api/` 块加一行（默认 `client_max_body_size 1m` 会拒绝文件夹批量请求，必须放开）：

```nginx
    # 管理后台 API（含批量/文件夹上传，不限制请求体大小）
    location /api/ {
        client_max_body_size 0;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
```

- [ ] **Step 2: 补静态校验**

`tests/test_deploy.py` 的 `test_nginx_proxies_api_and_mcp` 追加：

```python
    assert "client_max_body_size 0" in text
```

- [ ] **Step 3: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/test_deploy.py -v`
Expected: 6 passed。

- [ ] **Step 4: 提交**

```bash
git add deploy/nginx.conf tests/test_deploy.py
git commit -m "chore: nginx 放开上传体积（client_max_body_size 0）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 3: 前端文件夹选择上传（Docs.vue）

**Files:**
- Modify: `web/src/views/Docs.vue`（toolbar、`<script setup>`、结果区）

**Interfaces:**
- Consumes: Task 1 的 `POST /api/admin/upload`（同名多 `file` 字段，文件名即相对路径；响应 `[{id, path, status}]`，失败条目含 `error`）；Task 2 的 nginx 放开（交付环境）
- Produces: 选择文件夹 → 白名单过滤 + 跳过提示 → 一次请求上传全部 → 进度条 + 结果表；上传成功后刷新文档表格

- [ ] **Step 1: 模板改造**

`web/src/views/Docs.vue` 的 `<div class="toolbar">` 块整体替换（el-upload 移除——其不暴露 webkitdirectory；改用原生 input + 按钮触发）：

```vue
      <div class="toolbar">
        <el-select v-model="dept" placeholder="部门空间" style="width: 160px">
          <el-option label="全部部门" value="" />
          <el-option v-for="d in depts" :key="d.id" :label="d.name" :value="d.name" />
        </el-select>
        <span class="spacer" />
        <input ref="dirInput" type="file" webkitdirectory multiple hidden @change="onDirSelected" />
        <el-button :disabled="!dept" @click="dirInput.click()">选择文件夹</el-button>
        <el-button type="primary" :disabled="!dept || !pendingFiles.length || uploading"
                   :loading="uploading" @click="uploadBatch">
          上传 {{ pendingFiles.length }} 个文件
        </el-button>
      </div>
      <div v-if="skipped.length" style="color: #e6a23c; font-size: 13px; margin-bottom: 10px">
        已跳过 {{ skipped.length }} 个不支持的文件：{{ skipped.slice(0, 5).join('、') }}{{ skipped.length > 5 ? ' 等' : '' }}
      </div>
```

`el-card` 内文档表格之后、`</el-card>` 之前插入待传列表 + 结果区：

```vue
      <el-card v-if="pendingFiles.length || results.length" style="margin-top: 16px">
        <template #header>
          本次上传
          <el-progress v-if="uploading" :percentage="progress" style="margin-top: 6px" />
        </template>
        <el-table :data="results.length ? results : pendingFiles" size="small" max-height="320">
          <el-table-column prop="path" label="文件" min-width="260" />
          <el-table-column label="大小" width="100">
            <template #default="{ row }">{{ fmtBytes(row.size ?? row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="180">
            <template #default="{ row }">
              <el-tag v-if="!results.length" type="info">待上传</el-tag>
              <el-tag v-else :type="row.status === 'ready' ? 'success' : (row.error ? 'danger' : 'info')">
                {{ row.status === 'ready' ? '就绪' : (row.error || statusText(row.status)) }}
              </el-tag>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
```

> 注：`depts`/`visibleDocs`/`statusText`/`fmtBytes` 为既有或部门管理计划内容，本 Task 复用；`row.size`（待传）与 `row.size_bytes`（上传后）二选一展示。

- [ ] **Step 2: 脚本改造**

`<script setup>` 中 `doUpload` 整体替换为（`el-upload` 相关删除）：

```js
const dirInput = ref(null)
const pendingFiles = ref([])  // {raw, path, size}
const skipped = ref([])
const results = ref([])
const uploading = ref(false)
const progress = ref(0)
// 与后端 TEXT_FORMATS + pipeline._HANDLERS 一致；图片（PaddleOCR 未装）不属"能解析"
const SUPPORTED = new Set(['txt', 'md', 'pdf', 'docx', 'pptx', 'xlsx', 'doc', 'ppt', 'xls'])

function onDirSelected(e) {
  const files = Array.from(e.target.files || [])
  const pending = []
  const skip = []
  for (const f of files) {
    const ext = (f.name.split('.').pop() || '').toLowerCase()
    if (SUPPORTED.has(ext)) {
      pending.push({ raw: f, path: f.webkitRelativePath || f.name, size: f.size })
    } else {
      skip.push(f.webkitRelativePath || f.name)
    }
  }
  pendingFiles.value = pending
  skipped.value = skip
  results.value = []
  e.target.value = ''  // 允许再次选择同一文件夹
}

async function uploadBatch() {
  const fd = new FormData()
  fd.append('dept', dept.value)
  for (const p of pendingFiles.value) fd.append('file', p.raw, p.path)
  uploading.value = true
  progress.value = 0
  try {
    const { data } = await api.post('/upload', fd, {
      onUploadProgress: (e) => {
        progress.value = e.total ? Math.round((e.loaded * 100) / e.total) : 0
      },
    })
    results.value = data
    ElMessage.success(`已提交 ${data.length} 个文件`)
    load()
  } finally {
    uploading.value = false
  }
}
```

- [ ] **Step 3: 构建验证**

Run: `cd web && npm run build`
Expected: 构建成功。

- [ ] **Step 4: 提交**

```bash
git add web/src/views/Docs.vue
git commit -m "feat: 文件夹选择批量上传（webkitdirectory + 格式过滤 + 无数量限制）" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 4: 冒烟验证 + README 记录（仓库惯例）

**Files:**
- Modify: `README.md`（在 M6 记录后追加文件夹上传冒烟记录）

- [ ] **Step 1: 后端全量回归**

Run: `.venv/bin/python -m pytest`
Expected: 101 passed。

- [ ] **Step 2: 手工冒烟（真实 MySQL/MinIO + 浏览器，本机服务已在跑）**

```bash
PYTHONPATH=src .venv/bin/uvicorn docspace.main:app --port 8000 &
cd web && npm run dev &
# 浏览器操作（人工核对）：
# 1) 文档管理 → 选部门 → 点「选择文件夹」→ 选一个含子目录、多个格式的文件夹（含 1 个 png 或其他不支持格式）
# 2) 页面显示待传列表 + 「已跳过 N 个不支持的文件」提示
# 3) 点「上传 N 个文件」→ 进度条走完 → 结果区全部就绪（重复路径条目显示失败原因）
# 4) 文档表格出现 顶层文件夹名/子目录/... 结构（MCP list("技术部") 可见对应目录树）
# 5) 审计页按 upload 筛选，条目数 == 成功+失败数
```

Expected: 目录结构保留、格式过滤生效、失败隔离、审计留痕；单文件旧调用回归（管理后台之前的上传路径或直接 curl 单文件验证）。

- [ ] **Step 3: README 追加记录**

在 README M6 记录后追加"文件夹批量上传"小节：验证日期 2026-08-17、环境同前、链路（选文件夹递归上传/子目录结构/不支持格式跳过提示/无数量限制/逐文件隔离/审计）+ 坑位（`webkitRelativePath` 经 multipart 文件名承载 path，后端零新逻辑；nginx 默认 1m 限制须 `client_max_body_size 0`；图片格式因 PaddleOCR 未装被过滤）。

- [ ] **Step 4: 提交**

```bash
git add README.md
git commit -m "docs: M6 文件夹批量上传冒烟验证记录" -m "Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

## Self-Review

- **规格覆盖**：选择文件夹（T3 `webkitdirectory`）✓ 一次传所有能解析的文档（T3 白名单过滤 + 跳过提示；T1 批量端点）✓ 递归含子目录（T1 `test_upload_filename_with_subdir` + T3 `webkitRelativePath`）✓ 不设文档数限制（T1 无 limit + T3 无 limit + T2 nginx 放开）✓ 逐文件独立（T1）✓ 结果展示（T3）✓ 冒烟与 README（T4）✓
- **占位符扫描**：所有步骤含可执行代码/命令，无 TBD。
- **类型一致性**：条目字段统一 `id/path/status` + 失败 `path/error`（T1 → T3）；`pendingFiles`/`skipped`/`uploading`/`progress` 在 T3 定义即用；`SUPPORTED` 与后端格式集一致（txt/md + pdf/docx/pptx/xlsx + doc/ppt/xls = 9 种）；multipart 文件名字段统一 `file`。
- **风险提示**：python-multipart 对文件名含 `/` 的解析按原始字节处理，T1 `test_upload_filename_with_subdir` 即为该路径的回归锚点；`e.target.value = ''` 保证重复选择同一文件夹仍触发 change。

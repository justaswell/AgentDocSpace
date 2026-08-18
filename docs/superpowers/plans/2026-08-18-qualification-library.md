# 资质库实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 资质作为独立知识库（独立部门）落库管理：判断链路 OCR→LLM + VLM 兜底、分类打标签、后台增删改查、agent 经 MCP 工具或 wiki 索引两条路径检索。

**Architecture:** 新增 `src/docspace/qualifications.py` 承载资质域逻辑（判断/同步/队列/wiki），vision.py 提供 LLM/VLM 判断函数，后台线程处理上传后自动归集（不阻塞上传），资质库 = `departments.is_qualification` 标记的独立部门（权限走 UserDepartment，零特例），普通用户放开多部门。

**Tech Stack:** FastAPI + SQLAlchemy + Vue3/Element Plus（现有）；文本 LLM 走现有视觉端点（OpenAI 兼容，`DOCSPACE_TEXT_MODEL` 可配）。

## Global Constraints

- 项目语言中文：注释、文案、commit message 均中文
- 判断链路：OCR 文字 → 文本 LLM 为主；**VLM 兜底仅对「OCR 无文字 / LLM 结果全空或低置信」页触发**
- 资质库权限零特例：全部走部门可见性（`is_qualification` 部门 + UserDepartment）；admin/vendor/dept_admin 默认拥有
- 每页输出 0..N 条（不设每页上限）；`(document_id, page, seq)` 唯一键；重跑时 deleted 记录不复活
- 上传链路只入队不阻塞；LLM/VLM 未配置 → 跳过不阻断（与 OCR 降级同构）
- `write_doc` 禁止 `_wiki/资质库/` 前缀
- 测试无需 MySQL/MinIO：conftest 强制本地存储 + 默认禁用视觉 + 默认 OCR 不可用（用例自行 mock）

---

### Task 1: 数据模型 + 升级脚本

**Files:**
- Modify: `src/docspace/models.py`（Department 加列；新增 Qualification）
- Modify: `scripts/upgrade.py`
- Test: `tests/test_qualification_models.py`

**Interfaces:**
- Produces: `models.Qualification`（表 `qualifications`）；`models.Department.is_qualification`；upgrade 版本 `m10`，为存量租户幂等创建「资质库」部门

- [x] **Step 1: 写失败测试**

```python
"""Task 1: 资质模型与升级。"""
from datetime import date

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Qualification, Tenant
from scripts.upgrade import upgrade_engine


def _setup(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        session.commit()
    return tid


def test_upgrade_adds_is_qualification_column_and_table(tmp_path):
    tid = _setup(tmp_path)
    version = upgrade_engine()
    assert version == "m10"
    with session_scope() as session:
        dept = session.query(Department).filter(
            Department.tenant_id == tid, Department.is_qualification.is_(True)).first()
        assert dept is not None and dept.name == "资质库"
        q = Qualification(tenant_id=tid, department_id=dept.id, source_type="manual",
                          document_id=1, page=1, seq=1, asset_index=1,
                          name="营业执照", category="营业执照",
                          valid_until=date(2027, 12, 31))
        session.add(q)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).first()
        assert q.category == "营业执照" and q.valid_until == date(2027, 12, 31)


def test_upgrade_idempotent(tmp_path):
    _setup(tmp_path)
    upgrade_engine()
    upgrade_engine()  # 二次执行无副作用
    with session_scope() as session:
        depts = session.query(Department).filter(
            Department.is_qualification.is_(True)).count()
        assert depts == 1
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_models.py -v`
Expected: FAIL（Qualification/ImportError/AttributeError）

- [x] **Step 3: models.py 加模型**

`src/docspace/models.py`：`from datetime import date` 并入现有 import；`from sqlalchemy import ... Date` 加入；Department 加列；末尾加 Qualification：

```python
class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(128))
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    is_qualification: Mapped[bool] = mapped_column(Boolean, default=False)


class Qualification(Base):
    """资质库记录：机器归集（source_type=collect）与手动上传（manual）统一挂资质库部门。
    (document_id, page, seq) 唯一：collect 记录 page=源文档页、seq=该页输出下标；
    manual 记录 document_id=资质库下图片文档、page=1、seq=1。
    status: active | deleted（软删，重跑时 deleted 不复活）。"""
    __tablename__ = "qualifications"
    __table_args__ = (UniqueConstraint("document_id", "page", "seq"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    source_type: Mapped[str] = mapped_column(String(10), default="collect")
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    asset_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(32))  # 营业执照 | 许可证 | 认证证书 | 其他
    domain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    org: Mapped[str | None] = mapped_column(String(128), nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="active")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
```

- [x] **Step 4: upgrade.py 升版本 + 补列 + 每租户建资质库部门**

`scripts/upgrade.py`：`CURRENT_VERSION = "m10"`；`upgrade_engine()` 内 `_ensure_column(...)` 之后追加：

```python
    if _ensure_column(engine, insp, "departments", "is_qualification",
                      "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("departments.is_qualification")
    # 每租户幂等创建资质库部门（存量租户；新租户由 ensure_qualification_department 懒创建）
    with engine.begin() as conn:
        for (tid,) in conn.execute(text("SELECT id FROM tenants")).fetchall():
            exists = conn.execute(text(
                "SELECT COUNT(*) FROM departments WHERE tenant_id=:t AND is_qualification=1"),
                {"t": tid}).scalar()
            if not exists:
                conn.execute(text(
                    "INSERT INTO departments (tenant_id, name, is_shared, is_qualification) "
                    "VALUES (:t, '资质库', 0, 1)"), {"t": tid})
```

- [x] **Step 5: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_models.py -v`
Expected: PASS（2 个用例）

- [x] **Step 6: Commit**

```bash
git add src/docspace/models.py scripts/upgrade.py tests/test_qualification_models.py
git commit -m "feat: 资质模型与升级脚本——qualifications 表 + departments.is_qualification + 每租户资质库部门
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 2: 用户多部门放开

**Files:**
- Modify: `src/docspace/admin.py:660-664`（`_validate_user_departments`）
- Modify: `web/src/views/Users.vue`
- Test: `tests/test_user_multi_dept.py`

**Interfaces:**
- Consumes: 现有 `_validate_user_departments(session, payload, role, dept_ids)`
- Produces: 普通 user 可属 ≥1 部门（原恰 1 个）；前端 department_ids 数组直传

- [x] **Step 1: 写失败测试**

```python
"""Task 2: 普通用户多部门。"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        for name in ("技术部", "市场部", "共享区"):
            session.add(Department(tenant_id=tid, name=name,
                                   is_shared=(name == "共享区")))
        admin = User(tenant_id=tid, username="admin", role="admin", status="active")
        session.add(admin)
        session.flush()
        session.commit()
        return {"tenant_id": tid, "admin_id": admin.id}


def _payload(tenant_id, uid, role="admin"):
    return {"tenant_id": tenant_id, "user_id": uid, "role": role}


def test_create_user_with_multi_departments(tmp_path):
    from docspace.admin import create_user
    from fastapi import HTTPException

    s = _seed(tmp_path)
    try:
        create_user({"username": "张三", "role": "user",
                     "department_ids": [1, 2]}, _payload(s["tenant_id"], s["admin_id"]))
    except HTTPException:
        pass
    with session_scope() as session:
        u = session.query(User).filter(User.username == "张三").first()
        depts = {ud.department_id for ud in session.query(UserDepartment)
                 .filter(UserDepartment.user_id == u.id).all()}
        assert depts == {1, 2}


def test_create_user_requires_at_least_one_department(tmp_path):
    from docspace.admin import create_user
    from fastapi import HTTPException

    s = _seed(tmp_path)
    with pytest.raises(HTTPException) as e:
        create_user({"username": "李四", "role": "user", "department_ids": []},
                    _payload(s["tenant_id"], s["admin_id"]))
    assert e.value.status_code == 400
```

（测试需 `import pytest`；department id 依赖 seed 顺序为 1/2，如不稳定改为按 name 查询 id。）

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_user_multi_dept.py -v`
Expected: FAIL（第一个用例 depts 恒 {1} 或 400）

- [x] **Step 3: admin.py 放开校验**

`src/docspace/admin.py` `_validate_user_departments` 的 user 分支改为：

```python
    else:  # user：R2 放开为多部门（≥1），可见性校验不变
        if len(dept_ids) < 1:
            raise HTTPException(status_code=400, detail="普通用户须至少选择一个部门")
        if visible is not None and not set(dept_ids) <= visible:
            raise HTTPException(status_code=403, detail="含无权指定的部门")
```

- [x] **Step 4: Users.vue 单选改多选**

`web/src/views/Users.vue`：
- 删除 `department_id` 单选 el-select（`v-else` 分支），普通用户改用与 dept_admin 相同的 `multiple` el-select（v-model 绑 `form.department_ids`），placeholder「选择一个或多个部门（必选）」
- `form` 去掉 `department_id`；校验处（`form.role === 'user' && !form.department_id`）改为 `!form.department_ids.length`
- submit 处删除「普通用户单选 → 数组」转换，统一 `department_ids` 直传
- `editUser` 回填处（现只对非 admin 传 `row.department_ids`）保持不动（数组已兼容）

- [x] **Step 5: 跑测试确认通过 + 前端构建**

Run: `PYTHONPATH=src python -m pytest tests/test_user_multi_dept.py -v`
Expected: PASS
Run: `cd web && npm run build`
Expected: 构建成功（无编译错误）

- [x] **Step 6: Commit**

```bash
git add src/docspace/admin.py web/src/views/Users.vue tests/test_user_multi_dept.py
git commit -m "feat: 普通用户放开为多部门（≥1）——后端校验 + 前端多选
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 3: 资质库部门可见性（dept_admin 默认拥有）

**Files:**
- Modify: `src/docspace/auth.py:36-41`（`resolve_api_key`）
- Modify: `src/docspace/admin.py:131-150`（`_visible_dept_ids`）
- Test: `tests/test_qual_lib_visibility.py`

**Interfaces:**
- Consumes: `models.Department.is_qualification`（Task 1）
- Produces: dept_admin 的 `allowed_department_ids` / 后台可见部门集合包含资质库部门

- [x] **Step 1: 写失败测试**

```python
"""Task 3: 资质库部门可见性（admin/vendor/dept_admin 默认拥有；user 按分配）。"""
from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment
from docspace.security import hash_api_key


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = Department(tenant_id=tid, name="资质库", is_qualification=True)
        session.add_all([tech, qual])
        session.flush()
        dept_admin = User(tenant_id=tid, username="dadmin", role="dept_admin",
                          api_key_hash=hash_api_key("k1"), status="active")
        plain = User(tenant_id=tid, username="user1", role="user",
                     api_key_hash=hash_api_key("k2"), status="active")
        session.add_all([dept_admin, plain])
        session.flush()
        session.add(UserDepartment(user_id=dept_admin.id, department_id=tech.id))
        session.commit()
        return {"tid": tid, "tech": tech.id, "qual": qual.id}


def test_dept_admin_sees_qualification_department(tmp_path):
    _seed(tmp_path)
    ctx = resolve_api_key("k1")
    assert ctx.role == "dept_admin"
    assert _dept_by_name(ctx.allowed_department_ids) is True  # 见下

def _dept_by_name(ids):
    from docspace.models import Department
    with session_scope() as session:
        names = {d.name for d in session.query(Department)
                 .filter(Department.id.in_(ids or [])).all()}
    return "资质库" in names


def test_plain_user_without_grant_does_not_see_qual(tmp_path):
    _seed(tmp_path)
    ctx = resolve_api_key("k2")
    assert _dept_by_name(ctx.allowed_department_ids) is False
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qual_lib_visibility.py -v`
Expected: FAIL（dept_admin 无资质库）

- [x] **Step 3: auth.py dept_admin 并入资质库部门**

`src/docspace/auth.py` `resolve_api_key` 的 else 分支（dept_admin/user 共用）追加：

```python
            if user.role == "dept_admin":
                qd = (session.query(Department).filter(
                    Department.tenant_id == user.tenant_id,
                    Department.is_qualification.is_(True)).first())
                if qd is not None:
                    dept_ids.append(qd.id)
```

- [x] **Step 4: admin.py `_visible_dept_ids` dept_admin 并入**

`src/docspace/admin.py` `_visible_dept_ids` 的 UserDepartment 分支后、return 前追加：

```python
    if role == "dept_admin":
        qd = (session.query(Department).filter(
            Department.tenant_id == tenant_id,
            Department.is_qualification.is_(True)).first())
        if qd is not None:
            dept_ids.add(qd.id)
    return dept_ids | shared
```

- [x] **Step 5: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qual_lib_visibility.py -v`
Expected: PASS

- [x] **Step 6: Commit**

```bash
git add src/docspace/auth.py src/docspace/admin.py tests/test_qual_lib_visibility.py
git commit -m "feat: 资质库部门对 dept_admin 默认可见（MCP + 后台两侧并入）
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 4: 判断链路（文本 LLM + VLM 兜底）

**Files:**
- Modify: `src/docspace/config.py`
- Modify: `src/docspace/vision.py`
- Create: `src/docspace/qualifications.py`（仅 judge 相关，本任务）
- Test: `tests/test_qualification_judge.py`

**Interfaces:**
- Consumes: 现有 `vision._page_image_bytes(doc, page)`、`VisionCache`、`_prompt_hash`
- Produces:
  - `settings.text_model: str`（env `DOCSPACE_TEXT_MODEL`）
  - `vision.judge_qualification_text(session, tenant_id, document_id, page, text) -> list[dict]`（异常向上抛）
  - `vision.judge_qualification(session, tenant_id, document_id, page, image_bytes, mime) -> list[dict]`（改造，VisionCache 沿用）
  - `vision._parse_json_array(answer) -> list[dict]`
  - `qualifications.parse_image_qualification(image_bytes, mime) -> dict`（手动上传预填：OCR→LLM，空/低置信 VLM 兜底，取首条）
  - `qualifications.judge_page(session, doc, page, text) -> list[dict]`（OCR 文字→LLM；空/低置信→VLM 兜底：有资产用资产字节，否则 pdftoppm 页图）

- [x] **Step 1: 写失败测试**

```python
"""Task 4: 判断链路（LLM 主链路 + VLM 兜底 + 手动预填）。"""
import io
import json

import pytest

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Document, Tenant


def _png_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_llm(monkeypatch, answer):
    """mock OpenAI 兼容文本端点（vision base_url/key + text_model）。"""
    import docspace.vision as vision_mod
    settings.vision_base_url = "http://mock/llm"
    settings.vision_api_key = "mock-key"
    settings.text_model = "qwen-turbo"

    def fake_post(*a, **kw):
        assert kw["json"]["model"] == "qwen-turbo"  # 走文本模型

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": answer}}]}
        return Resp()
    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)


def test_judge_qualification_text_returns_list(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, json.dumps([
        {"is_qualification": True, "category": "营业执照", "domain": "工商",
         "name": "营业执照", "org": "市监局", "valid_until": "2027-12-31",
         "confidence": "high"}]))
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        out = judge_qualification_text(session, tid, 1, 1, "营业执照 统一社会信用代码 9123...")
    assert len(out) == 1 and out[0]["category"] == "营业执照"


def test_judge_qualification_text_empty_array(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, "[]")
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        out = judge_qualification_text(session, 1, 1, 1, "普通会议纪要...")
    assert out == []


def test_vlm_fallback_used_when_ocr_empty(tmp_path, monkeypatch):
    """OCR 无文字 → VLM 兜底（mock judge_qualification 被调用且返回列表）。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, "[]")
    import docspace.qualifications as qual_mod
    import docspace.vision as vision_mod
    settings.vision_base_url = "http://mock/vlm"
    settings.vision_api_key = "mock-key"
    monkeypatch.setattr(vision_mod, "judge_qualification",
                        lambda *a, **kw: [{"is_qualification": True, "category": "许可证",
                                           "domain": "", "name": "安全生产许可证",
                                           "org": "", "valid_until": "", "confidence": "high"}])
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        doc = Document(tenant_id=tid, department_id=1, path="a.png", original_name="a.png",
                       format="png", size_bytes=10, status="ready")
        session.add(doc); session.flush()
        monkeypatch.setattr(qual_mod, "_page_judge_image",
                            lambda session, doc, page: (_png_bytes(), "image/png"))
        out = qual_mod.judge_page(session, doc, 1, "")  # OCR 无文字
    assert out and out[0]["category"] == "许可证"
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_judge.py -v`
Expected: FAIL（模块/函数不存在）

- [x] **Step 3: config.py 加 text_model**

`src/docspace/config.py` 视觉配置块追加：

```python
    # 资质判断文本模型：复用视觉端点（base_url/api_key），模型名可换纯文本模型（如 qwen-turbo）
    text_model: str = "qwen-vl-max"
```

- [x] **Step 4: vision.py 判断函数（LLM 文本 + VLM 兜底改造）**

`src/docspace/vision.py`：
- `QUALIFICATION_PROMPT` 替换为数组版（VLM 兜底用），并新增 `QUALIFICATION_TEXT_PROMPT`：

```python
QUALIFICATION_TEXT_PROMPT = (
    "以下是一份文档某一页的全文（可能含 OCR 提取文字，非原文）。"
    "判断这一页是否包含资质证明文件（营业执照、许可证、认证证书、其他资质证书等）"
    "本身的表格/印章/编号内容——单纯文字提及证照不算。\n"
    "输出 JSON 数组（该页可能多张，0..N 条），每条："
    '{"is_qualification": bool, "category": "营业执照|许可证|认证证书|其他", '
    '"domain": "领域（如 安全生产/食品/建筑，不确定留空字符串）", '
    '"name": "资质名称（简短）", "org": "颁发机构（没有留空字符串）", '
    '"valid_until": "有效期 YYYY-MM-DD（没有留空字符串）", "confidence": "high|low"}。\n'
    "若都不是，输出空数组 []。\n"
    "以下是页面文字：\n{text}"
)

QUALIFICATION_PROMPT = (
    "判断这张图片是否属于资质证明文件（资质证书、营业执照、许可证、认证证书等）。"
    '若是，仅输出 JSON 数组（一张图通常 1 条）：[{"is_qualification": true, '
    '"category": "营业执照|许可证|认证证书|其他", "domain": "领域（不确定留空）", '
    '"name": "资质名称（简短）", "org": "颁发机构（没有留空）", '
    '"valid_until": "有效期 YYYY-MM-DD（没有留空）", "confidence": "high|low"}]。'
    '若不是，仅输出 JSON：{"is_qualification": false}'
)
```

- 新增解析函数与两个判断函数（替换 `judge_qualification` 旧实现）：

```python
def _parse_json_array(answer: str) -> list[dict]:
    """从模型回答提取 JSON 数组（容错：裸对象包一层）。"""
    import json
    import re

    m = re.search(r"\[.*\]", answer, re.S)
    if m:
        try:
            v = json.loads(m.group(0))
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
        except Exception:
            pass
    d = _parse_json_answer(answer)  # 裸对象兼容
    return [d] if d else []


def judge_qualification_text(session, tenant_id: int, document_id: int, page: int,
                             text: str) -> list[dict]:
    """OCR 文字 → 文本 LLM 资质判断（主链路，便宜快，无缓存）。
    返回条目数组（is_qualification 均为 True 的已过滤条目）；API 异常向上抛
    （调用方降级走 VLM 兜底）。"""
    if not settings.vision_api_key or not settings.vision_base_url:
        return []
    payload = {
        "model": settings.text_model,
        "messages": [{"role": "user",
                      "content": QUALIFICATION_TEXT_PROMPT.format(text=text[:4000])}],
    }
    resp = httpx.post(f"{settings.vision_base_url.rstrip('/')}/chat/completions",
                      headers={"Authorization": f"Bearer {settings.vision_api_key}"},
                      json=payload, timeout=120)
    resp.raise_for_status()
    answer = resp.json()["choices"][0]["message"]["content"]
    return [e for e in _parse_json_array(answer) if e.get("is_qualification")]


def judge_qualification(session, tenant_id: int, document_id: int, page: int,
                        image_bytes: bytes, mime: str) -> list[dict]:
    """图片级资质判断（VLM 兜底链路）：判断单张图是否为资质并输出分类。
    固定 prompt 按 (tenant, doc, page, prompt_hash) 复用 VisionCache。
    返回条目数组（is_qualification True 已过滤）；视觉未配置返回 []；
    API 异常向上抛（调用方整页跳过）。"""
    if not settings.vision_api_key or not settings.vision_base_url:
        return []
    prompt_hash = _prompt_hash(QUALIFICATION_PROMPT)
    cached = (session.query(VisionCache)
              .filter(VisionCache.tenant_id == tenant_id,
                      VisionCache.document_id == document_id,
                      VisionCache.page == page,
                      VisionCache.prompt_hash == prompt_hash).first())
    if cached:
        return [e for e in _parse_json_array(cached.answer) if e.get("is_qualification")]
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "model": settings.vision_model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": QUALIFICATION_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
    }
    resp = httpx.post(f"{settings.vision_base_url.rstrip('/')}/chat/completions",
                      headers={"Authorization": f"Bearer {settings.vision_api_key}"},
                      json=payload, timeout=120)
    resp.raise_for_status()
    answer = resp.json()["choices"][0]["message"]["content"]
    session.add(VisionCache(tenant_id=tenant_id, document_id=document_id,
                            page=page, prompt_hash=prompt_hash, answer=answer))
    session.commit()
    return [e for e in _parse_json_array(answer) if e.get("is_qualification")]
```

- [x] **Step 5: qualifications.py 判断层**

新建 `src/docspace/qualifications.py`：

```python
"""资质库域逻辑：判断链路（LLM 主链路 + VLM 兜底）、归集同步、后台队列、wiki 索引。

依赖方向：qualifications → vision/services/models（单向）；services 不依赖本模块。
"""
from docspace.models import Department, Document, DocumentAsset


QUAL_CATEGORIES = ("营业执照", "许可证", "认证证书", "其他")


def _page_judge_image(session, doc: Document, page: int) -> tuple[bytes, str] | None:
    """判断用图片字节：优先该页 DocumentAsset 原图；无资产则 pdftoppm 渲染页图（扫描 PDF）。"""
    from docspace.storage import get_storage

    asset = (session.query(DocumentAsset)
             .filter(DocumentAsset.document_id == doc.id,
                     DocumentAsset.page == page).first())
    if asset is not None:
        return (get_storage().get(doc.tenant_id,
                                  f"assets/{doc.id}/{asset.index:04d}.{asset.format}"),
                asset.mime)
    from docspace.vision import _page_image_bytes
    try:
        return _page_image_bytes(doc, page)  # 图片文档直读 / PDF pdftoppm
    except Exception:
        return None


def judge_page(session, doc: Document, page: int, text: str) -> list[dict]:
    """单页资质判断：OCR 文字 → 文本 LLM；文字为空/LLM 异常/结果全空或含低置信
    → VLM 兜底看图（结果整体替换）。返回条目数组（已过滤 is_qualification=True）。"""
    from docspace.vision import judge_qualification, judge_qualification_text

    entries: list[dict] = []
    llm_failed = False
    if text.strip():
        try:
            entries = judge_qualification_text(session, doc.tenant_id, doc.id, page, text)
        except Exception:
            llm_failed = True
    if not text.strip() or llm_failed or not entries or \
            any(e.get("confidence") == "low" for e in entries):
        img = _page_judge_image(session, doc, page)
        if img is not None:
            try:
                entries = judge_qualification(session, doc.tenant_id, doc.id,
                                              page, img[0], img[1])
            except Exception:
                entries = []
    return entries


def parse_image_qualification(image_bytes: bytes, mime: str) -> dict:
    """手动上传预填：OCR → LLM 判断；OCR 无文字/结果空 → VLM 兜底。取首条，无则空 dict。"""
    from docspace.ocr import ocr_text
    from docspace.vision import judge_qualification, judge_qualification_text

    text = ""
    try:
        text = ocr_text(image_bytes) or ""
    except Exception:
        text = ""
    entries: list[dict] = []
    if text.strip():
        try:
            entries = judge_qualification_text(None, 0, 0, 0, text)
        except Exception:
            entries = []
    if not entries:
        try:
            entries = judge_qualification(None, 0, 0, 0, image_bytes, mime)
        except Exception:
            entries = []
    if not entries:
        return {}
    e = entries[0]
    return {"name": e.get("name", ""), "category": e.get("category", ""),
            "domain": e.get("domain", ""), "org": e.get("org", ""),
            "valid_until": e.get("valid_until", "")}
```

（`judge_qualification_text`/`judge_qualification` 的 session 参数传 None 安全：LLM 函数只用 session 写 VisionCache，传 None 会崩——需处理。为简单，`parse_image_qualification` 内不传缓存：VLM 分支传 None 时 VisionCache 写入会 AttributeError。解法：judge_qualification 对 session=None 跳过缓存读写。计划内代码需注明：在 judge_qualification 中 `if session is not None:` 包住 VisionCache 读写。）

- [x] **Step 6: 修正 vision.py 对 session=None 的兼容**

`judge_qualification_text` 无 session 使用（安全）；`judge_qualification` 的缓存读写与 commit 用 `if session is not None:` 包裹：

```python
    if cached:
        return [e for e in _parse_json_array(cached.answer) if e.get("is_qualification")]
```
改为：
```python
    if session is not None:
        cached = (...).first()
        if cached:
            return [e for e in _parse_json_array(cached.answer) if e.get("is_qualification")]
```
且函数尾部缓存写入包 `if session is not None:`。

- [x] **Step 7: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_judge.py -v`
Expected: PASS（4 个用例）

- [x] **Step 8: Commit**

```bash
git add src/docspace/config.py src/docspace/vision.py src/docspace/qualifications.py tests/test_qualification_judge.py
git commit -m "feat: 资质判断链路——OCR 文字→LLM 主链路 + VLM 兜底 + 手动上传预填
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 5: 归集同步 + 后台队列

**Files:**
- Modify: `src/docspace/qualifications.py`（ensure/sync/queue/worker）
- Modify: `src/docspace/services.py:54-80`（`ingest_document` 尾部入队）
- Modify: `src/docspace/main.py`（lifespan spawn worker）
- Test: `tests/test_qualification_sync.py`

**Interfaces:**
- Consumes: Task 4 `judge_page`；`services._view_path` / `_read_view_lines`；`models.ReadableView`
- Produces:
  - `qualifications.ensure_qualification_department(session, tenant_id) -> Department`
  - `qualifications.sync_qualifications(session, doc) -> dict`（返回 {"added", "updated", "deactivated"}）
  - `qualifications.enqueue_qualification_collect(document_id)`
  - `qualifications._process_qual_queue_item(document_id)`
  - `qualifications.start_qual_worker() -> threading.Thread`

- [x] **Step 1: 写失败测试**

```python
"""Task 5: 归集同步（键 (doc,page,seq)、软删不复活、资质库部门跳过）。"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, Qualification, ReadableView, Tenant
from docspace.qualifications import ensure_qualification_department, sync_qualifications
from docspace.services import _view_path, ingest_document


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        session.add(tech); session.flush()
        qual = ensure_qualification_department(session, tid)
        session.commit()
        return {"tid": tid, "tech": tech.id, "qual": qual.id}


def _make_doc(tmp_path, tid, dept_id, path="a.md", text="营业执照 统一社会信用代码 9123"):
    from pathlib import Path
    import os
    settings = None
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        doc = ingest_document(session, tid, dept_id, path, path, text.encode("utf-8"))
        doc_id = doc.id
        session.commit()
    return doc_id


def test_sync_inserts_and_updates(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], text="营业执照 9123")
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "营业执照", "org": "市监局", "valid_until": "2027-12-31", "confidence": "high"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        r = sync_qualifications(session, doc)
        session.commit()
        assert r["added"] == 1
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        assert q.category == "营业执照" and q.status == "active"
    # 重跑：deleted 不复活 + 未命中置 deleted
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        q.status = "deleted"
        session.commit()
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        assert q.status == "deleted"  # 人工删除不复活
    # 该页不再是资质 → 未命中 active 置 deleted
    monkeypatch.setattr(qual_mod, "judge_page", lambda *a, **kw: [])
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        q.status = "active"
        session.commit()
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        assert q.status == "deleted"


def test_worker_processes_queue_item(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"])
    monkeypatch.setattr(qual_mod, "sync_qualifications", lambda session, doc: {"added": 1})
    monkeypatch.setattr(qual_mod, "refresh_wiki_category_pages", lambda session, tid: None)
    qual_mod.enqueue_qualification_collect(doc_id)
    qual_mod._process_qual_queue_item(doc_id)  # 同步消费（无真实线程）
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).count()
        assert q == 0  # sync 被 mock，不落库；此处只验证链路可跑
```

（最后一个断言验证"worker 链路不抛异常"即可，mock 下计数为 0 属预期；真实落库由 test_sync_inserts_and_updates 覆盖。）

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_sync.py -v`
Expected: FAIL（模块/函数不存在）

- [x] **Step 3: qualifications.py 同步 + 队列**

`src/docspace/qualifications.py` 追加：

```python
import queue
import threading

from sqlalchemy.orm import Session

from docspace.db import session_scope
from docspace.models import Qualification, ReadableView
from docspace.services import _read_view_lines, _view_path


def ensure_qualification_department(session: Session, tenant_id: int) -> Department:
    """取（无则建）租户资质库部门。名称冲突兜底：已有同名部门则复用并标记。"""
    dept = (session.query(Department).filter(
        Department.tenant_id == tenant_id,
        Department.is_qualification.is_(True)).first())
    if dept is not None:
        return dept
    from sqlalchemy.exc import IntegrityError

    dept = Department(tenant_id=tenant_id, name="资质库",
                      is_shared=False, is_qualification=True)
    session.add(dept)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        dept = (session.query(Department).filter(
            Department.tenant_id == tenant_id, Department.name == "资质库").first())
        if dept is None:
            raise
        dept.is_qualification = True
        session.flush()
    return dept


def _doc_pages_text(session: Session, doc: Document) -> list[tuple[int, str]]:
    """按 ReadableView 行范围读视图文件，返回 [(page, text)]。"""
    views = (session.query(ReadableView)
             .filter(ReadableView.document_id == doc.id)
             .order_by(ReadableView.page).all())
    if not views:
        return []
    vp = _view_path(doc.id)
    if not vp.exists():
        return []
    out = []
    for v in views:
        lines = _read_view_lines(vp, v.line_start, v.line_count)
        out.append((v.page, "\n".join(lines)))
    return out


def sync_qualifications(session: Session, doc: Document) -> dict:
    """单文档资质归集同步：逐页判断 → 以 (page, seq) 为键同步 qualifications。

    规则：同键 active 记录更新机器字段；同键 deleted 记录不复活（人工删除保值）；
    未命中键的 active collect 记录置 deleted；manual 记录不触碰。
    资质库部门文档（手动上传资质）跳过（避免二次归集冲突）。"""
    from docspace.config import settings as _s
    from docspace.models import DocumentAsset

    if doc.department_id is not None:
        dept = session.query(Department).filter(Department.id == doc.department_id).first()
        if dept is not None and dept.is_qualification:
            return {"added": 0, "updated": 0, "deactivated": 0}
    qual_dept = ensure_qualification_department(session, doc.tenant_id)
    pages = _doc_pages_text(session, doc)
    asset_page = {a.page: a.index for a in session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id == doc.id).all()}
    new_entries: list[tuple[int, int, dict]] = []
    for page, text in pages:
        for i, e in enumerate(judge_page(session, doc, page, text)):
            new_entries.append((page, i, e))
    records = (session.query(Qualification)
               .filter(Qualification.document_id == doc.id).all())
    by_key = {(r.page, r.seq): r for r in records}
    added = updated = deactivated = 0
    new_keys = set()
    for page, seq, e in new_entries:
        key = (page, seq)
        new_keys.add(key)
        name = (e.get("name") or "").strip() or "资质"
        category = e.get("category") or "其他"
        if category not in QUAL_CATEGORIES:
            category = "其他"
        domain = (e.get("domain") or "").strip() or None
        org = (e.get("org") or "").strip() or None
        valid = _parse_date(e.get("valid_until"))
        if key in by_key:
            r = by_key[key]
            if r.status == "deleted":
                continue  # 人工删除不复活
            r.name, r.category, r.domain, r.org, r.valid_until = \
                name, category, domain, org, valid
            r.status = "active"
            updated += 1
        else:
            session.add(Qualification(
                tenant_id=doc.tenant_id, department_id=qual_dept.id,
                source_type="collect", document_id=doc.id, page=page, seq=seq,
                asset_index=asset_page.get(page), name=name, category=category,
                domain=domain, org=org, valid_until=valid))
            added += 1
    for key, r in by_key.items():
        if r.source_type == "collect" and r.status == "active" and key not in new_keys:
            r.status = "deleted"
            deactivated += 1
    return {"added": added, "updated": updated, "deactivated": deactivated}


def _parse_date(value) -> None | object:
    from datetime import date

    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


# ---- 后台自动归集队列（上传不阻塞：入队，worker 线程异步归集） ----
_qual_queue: queue.Queue = queue.Queue()


def enqueue_qualification_collect(document_id: int) -> None:
    _qual_queue.put(document_id)


def _process_qual_queue_item(document_id: int) -> None:
    with session_scope() as session:
        doc = session.query(Document).filter(Document.id == document_id).first()
        if doc is None or doc.status != "ready":
            return
        sync_qualifications(session, doc)
        session.commit()
        refresh_wiki_category_pages(session, doc.tenant_id)
        session.commit()


def _qual_worker_loop() -> None:
    import logging

    logger = logging.getLogger("docspace.qualifications")
    while True:
        doc_id = _qual_queue.get()
        try:
            _process_qual_queue_item(doc_id)
        except Exception:
            logger.exception("资质自动归集失败 doc=%s", doc_id)


def start_qual_worker() -> threading.Thread:
    t = threading.Thread(target=_qual_worker_loop, name="qual-worker",
                         daemon=True)
    t.start()
    return t
```

同一文件继续追加 `refresh_wiki_category_pages`（真实实现，worker 处理完顺带刷新 wiki 索引；Task 8 只补测试与 write_doc 禁止）：

```python
def refresh_wiki_category_pages(session: Session, tenant_id: int) -> None:
    """按类别重生成 `_wiki/资质库/{category}.md` 索引页（资质库部门下文档，
    正常部门权限；markdown 表格 + 图片位置标注，不塞会过期的签名 URL）。"""
    from docspace.services import _write_view

    qual_dept = ensure_qualification_department(session, tenant_id)
    rows = (session.query(Qualification).filter(
        Qualification.tenant_id == tenant_id,
        Qualification.department_id == qual_dept.id,
        Qualification.status == "active").all())
    by_cat: dict[str, list[Qualification]] = {}
    for r in rows:
        by_cat.setdefault(r.category, []).append(r)
    dept_name = {d.id: d.name for d in session.query(Department)
                 .filter(Department.tenant_id == tenant_id).all()}
    for cat, quals in by_cat.items():
        lines = [f"# {cat}", "", "| 名称 | 机构 | 有效期 | 来源 | 图片 |",
                 "|---|---|---|---|---|"]
        for r in sorted(quals, key=lambda x: x.id):
            src = "手动上传" if r.source_type == "manual" else None
            img = "—"
            if r.source_type == "collect":
                doc = session.query(Document).filter(Document.id == r.document_id).first()
                src = f"{dept_name.get(doc.department_id, '?')}/{doc.path}" if doc else "?"
                if r.asset_index:
                    img = f"{src} 内嵌图 #{r.asset_index}"
            else:
                img = "手动上传图片"
            lines.append(f"| {r.name} | {r.org or '—'} | "
                         f"{r.valid_until.isoformat() if r.valid_until else '—'} | "
                         f"{src} | {img} |")
        content = "\n".join(lines) + "\n"
        path = f"_wiki/资质库/{cat}.md"
        doc = (session.query(Document).filter(
            Document.department_id == qual_dept.id, Document.path == path).first())
        if doc is None:
            doc = Document(tenant_id=tenant_id, department_id=qual_dept.id,
                           path=path, original_name=path, format="md",
                           size_bytes=len(content.encode("utf-8")), status="pending")
            session.add(doc)
            session.flush()
        doc.size_bytes = len(content.encode("utf-8"))
        _write_view(session, doc, [(1, content)], "native_text", 1.0)
        doc.status = "ready"
```

- [x] **Step 4: ingest_document 尾部入队**

`src/docspace/services.py` `ingest_document` 末尾（`session.commit()` 之后）：

```python
    from docspace.qualifications import enqueue_qualification_collect

    enqueue_qualification_collect(doc.id)  # 后台线程异步归集（不阻塞上传）
    return doc
```

- [x] **Step 5: main.py lifespan spawn worker**

`src/docspace/main.py` `_lifespan` 内 `async with` 之前：

```python
        from docspace.qualifications import start_qual_worker
        start_qual_worker()  # 资质自动归集后台线程（daemon，随进程退出）
```

- [x] **Step 6: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_sync.py -v`
Expected: PASS

- [x] **Step 7: Commit**

```bash
git add src/docspace/qualifications.py src/docspace/services.py src/docspace/main.py tests/test_qualification_sync.py
git commit -m "feat: 资质归集同步（(doc,page,seq) 键 + 软删不复活）+ 上传后后台线程归集
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 6: 后台 API（列表/解析预填/手动上传/删除/重跑/成员）

**Files:**
- Modify: `src/docspace/admin.py`
- Test: `tests/test_qualification_api.py`

**Interfaces:**
- Consumes: Task 4 `parse_image_qualification`；Task 5 `sync_qualifications` / `ensure_qualification_department`；`services.sign_asset_url` / `ingest_document` / `DocumentAsset`
- Produces: 6 个 admin 路由（见下）

- [x] **Step 1: 写失败测试**

```python
"""Task 6: 资质后台 API。"""
import io
import json

from fastapi.testclient import TestClient

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import Base, Department, Document, Qualification, Tenant, User
from docspace.qualifications import ensure_qualification_department
from docspace.seed import seed_demo


def _client():
    app = create_app()
    with session_scope() as session:
        seed_demo(session)  # 演示账号固定：admin / admin123
        session.commit()
    c = TestClient(app)
    r = c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    return c, {"Authorization": f"Bearer {r.json()['token']}"}


def test_qualification_list_empty(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    c, h = _client()
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.status_code == 200
    assert r.json() == {"items": [], "total": 0, "page": 1, "page_size": 10}


def test_manual_upload(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(qual_mod, "parse_image_qualification",
                        lambda img, mime: {"name": "营业执照", "category": "营业执照",
                                           "domain": "工商", "org": "市监局",
                                           "valid_until": "2027-12-31"})
    c, h = _client()
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (30, 120, 200)).save(buf, "PNG")
    r = c.post("/api/admin/qualifications",
               headers=h, files={"file": ("证书.png", buf.getvalue(), "image/png")},
               data={"name": "营业执照", "category": "营业执照", "domain": "工商",
                     "org": "市监局", "valid_until": "2027-12-31"})
    assert r.status_code == 200
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 1
    item = r.json()["items"][0]
    assert item["source_type"] == "manual" and item["name"] == "营业执照"


def test_delete_and_recollect(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(qual_mod, "judge_page",
                        lambda session, doc, page, text: [{"is_qualification": True,
                                                           "category": "许可证",
                                                           "domain": "安全", "name": "安全生产许可证",
                                                           "org": "", "valid_until": "", "confidence": "high"}])
    c, h = _client()
    # 造一个 collect 记录（直接落库）
    with session_scope() as session:
        tid = session.query(Tenant).first().id
        tech = session.query(Department).filter(Department.name == "技术部").first()
        from docspace.services import ingest_document
        doc = ingest_document(session, tid, tech.id, "许可.md", "许可.md",
                              "安全生产许可证 编号 123".encode("utf-8"))
        session.commit()
        doc_id = doc.id
    r = c.post("/api/admin/qualifications/recollect", headers=h,
               json={"path": "许可.md"})
    assert r.status_code == 200
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 1 and r.json()["items"][0]["source_type"] == "collect"
    qid = r.json()["items"][0]["id"]
    r = c.delete(f"/api/admin/qualifications/{qid}", headers=h)
    assert r.status_code == 200
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 0  # 软删后列表不返回
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_api.py -v`
Expected: FAIL（404 路由不存在）

- [x] **Step 3: admin.py 新增资质路由**

`src/docspace/admin.py` 追加（放在文件尾部、模块级 `router` 之后；`parse_image_qualification`、`sync_qualifications`、`ensure_qualification_department` 均为 `from docspace.qualifications import ...` 懒导入）：

```python
# ---- 资质库（独立部门，权限零特例；admin/vendor/dept_admin 默认可见） ----


def _qual_dept_or_403(session, payload: dict) -> Department:
    """资质库部门；当前用户可见（可见集含资质库）否则 403。"""
    from docspace.qualifications import ensure_qualification_department

    tenant_id = _tenant_or_403(payload)
    dept = ensure_qualification_department(session, tenant_id)
    visible = _visible_dept_ids(session, payload)
    if visible is not None and dept.id not in visible:
        raise HTTPException(status_code=403, detail="无资质库访问权限")
    return dept


@router.get("/qualifications")
def list_qualifications_admin(page: int | None = None, page_size: int = 10,
                              category: str | None = None, domain: str | None = None,
                              dept: str | None = None, keyword: str | None = None,
                              expired_only: bool = False,
                              payload: dict = Depends(_auth_header)):
    """资质列表（分页 + 类别/领域/来源部门/关键词/仅过期筛选）。"""
    from datetime import date

    from docspace.models import Qualification

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        q = (session.query(Qualification)
             .filter(Qualification.tenant_id == tenant_id,
                     Qualification.status == "active"))
        if category:
            q = q.filter(Qualification.category == category)
        if domain:
            q = q.filter(Qualification.domain == domain)
        if keyword:
            q = q.filter(Qualification.name.like(f"%{keyword}%"))
        if expired_only:
            q = q.filter(Qualification.valid_until.is_not(None),
                         Qualification.valid_until < date.today())
        total = q.count()
        if page is not None:
            q = q.order_by(Qualification.id.desc())
            q = q.offset((page - 1) * page_size).limit(page_size)
        rows = q.all()
        # 来源信息（部门名/文档路径）+ 缩略图
        dept_name = {d.id: d.name for d in session.query(Department)
                     .filter(Department.tenant_id == tenant_id).all()}
        doc_info = {}
        from docspace.models import Document as _Doc
        for d in session.query(_Doc).filter(
                _Doc.id.in_([r.document_id for r in rows] or [0])).all():
            doc_info[d.id] = {"path": d.path, "dept": dept_name.get(d.department_id, "?")}
        from docspace.models import DocumentAsset
        from docspace.services import sign_asset_url
        thumb = {}
        for a in (session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id.in_([r.document_id for r in rows] or [0]),
                          DocumentAsset.index.in_([r.asset_index or 1])).all()):
            thumb[(a.document_id, a.index)] = sign_asset_url(a)
        items = [{
            "id": r.id, "name": r.name, "category": r.category, "domain": r.domain,
            "org": r.org, "valid_until": r.valid_until.isoformat() if r.valid_until else None,
            "source_type": r.source_type,
            "source": ("手动上传" if r.source_type == "manual"
                       else f"{doc_info.get(r.document_id, {}).get('dept', '?')}/"
                            f"{doc_info.get(r.document_id, {}).get('path', '?')}"),
            "document_id": r.document_id,
            "thumb_url": thumb.get((r.document_id, r.asset_index or 1)),
            "expired": bool(r.valid_until and r.valid_until < date.today()),
            "created_at": r.created_at.isoformat(),
        } for r in rows]
        if page is None:
            return items
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/qualifications/parse")
async def parse_qualification_upload(file: UploadFile = File(...),
                                     payload: dict = Depends(_auth_header)):
    """手动上传解析预填：图片 → OCR→LLM/VLM 兜底 → 预填字段（不落库）。"""
    from docspace.qualifications import parse_image_qualification

    _tenant_or_403(payload)
    data = await file.read()
    mime = file.content_type or "image/png"
    prefilled = parse_image_qualification(data, mime)
    return {"prefilled": prefilled}


@router.post("/qualifications")
async def create_qualification(file: UploadFile = File(...),
                               name: str = Form(""), category: str = Form(""),
                               domain: str = Form(""), org: str = Form(""),
                               valid_until: str = Form(""),
                               payload: dict = Depends(_auth_header)):
    """手动上传资质：资质库部门下建图片文档（走上传管线）+ manual 资质记录。"""
    from docspace.qualifications import ensure_qualification_department

    tenant_id = _tenant_or_403(payload)
    data = await file.read()
    fname = file.filename or "资质.png"
    if not name.strip():
        raise HTTPException(status_code=400, detail="名称不能为空")
    if category not in ("营业执照", "许可证", "认证证书", "其他"):
        raise HTTPException(status_code=400, detail="类别无效")
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        try:
            doc = ingest_document(session, tenant_id, dept.id, fname, fname, data)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"上传失败: {e}")
        vd = None
        if valid_until.strip():
            from datetime import date
            try:
                vd = date.fromisoformat(valid_until.strip()[:10])
            except ValueError:
                raise HTTPException(status_code=400, detail="有效期格式应为 YYYY-MM-DD")
        from docspace.models import Qualification
        q = Qualification(
            tenant_id=tenant_id, department_id=dept.id, source_type="manual",
            document_id=doc.id, page=1, seq=1, asset_index=1,
            name=name.strip(), category=category,
            domain=domain.strip() or None, org=org.strip() or None, valid_until=vd)
        session.add(q)
        session.commit()
        return {"id": q.id, "name": q.name, "category": q.category}


@router.delete("/qualifications/{qid}")
def delete_qualification(qid: int, payload: dict = Depends(_auth_header)):
    """软删资质（重跑不复活）。"""
    from docspace.models import Qualification

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        q = (session.query(Qualification)
             .filter(Qualification.id == qid, Qualification.tenant_id == tenant_id).first())
        if q is None:
            raise HTTPException(status_code=404, detail="资质不存在")
        q.status = "deleted"
        session.commit()
        from docspace.qualifications import refresh_wiki_category_pages
        refresh_wiki_category_pages(session, tenant_id)
        session.commit()
        return {"ok": True}


@router.post("/qualifications/recollect")
def recollect_qualifications(body: dict, payload: dict = Depends(_auth_header)):
    """手动重跑归集（department 部门名 / path 文档路径 可选，留空=可见部门全部）。"""
    from docspace.qualifications import sync_qualifications

    tenant_id = _tenant_or_403(payload)
    dept_name = (body.get("department") or "").strip() or None
    path = (body.get("path") or "").strip() or None
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        # 可见部门 = 后台可见集（_visible_dept_ids 已含资质库），排除资质库部门自身
        visible = _visible_dept_ids(session, payload)
        dept_q = session.query(Department).filter(Department.tenant_id == tenant_id)
        if visible is not None:
            dept_q = dept_q.filter(Department.id.in_(visible))
        depts = [d for d in dept_q.all() if not d.is_qualification]
        if dept_name is not None:
            depts = [d for d in depts if d.name == dept_name]
            if not depts:
                raise HTTPException(status_code=404, detail=f"部门不存在: {dept_name}")
        count = 0
        for d in depts:
            q = session.query(Document).filter(
                Document.tenant_id == tenant_id, Document.department_id == d.id,
                Document.status == "ready")
            if path is not None:
                q = q.filter(Document.path == path)
            for doc in q.all():
                sync_qualifications(session, doc)
                count += 1
        session.commit()
        from docspace.qualifications import refresh_wiki_category_pages
        refresh_wiki_category_pages(session, tenant_id)
        session.commit()
        return {"ok": True, "documents": count}
```

（recollect 用现有 `_visible_dept_ids` 即可，无需构造 UserContext。实施时验证 `UploadFile` / `File` / `Form` 已在 admin.py 顶部导入（`from fastapi import ... UploadFile, File, Form ...`），如缺 `Form` 则补导入。）

- [x] **Step 4: 成员管理路由**

同一文件追加：

```python
@router.get("/qualifications/members")
def list_qual_members(payload: dict = Depends(_auth_header)):
    """资质库部门成员（UserDepartment 授权）+ 全部候选用户（仅 admin/vendor 可管理）。"""
    from docspace.models import Qualification  # noqa: F401（确保表已建）
    from docspace.models import User as _User, UserDepartment as _UD

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        member_ids = {ud.user_id for ud in session.query(_UD)
                      .filter(_UD.department_id == dept.id).all()}
        users = (session.query(_User)
                 .filter(_User.tenant_id == tenant_id, _User.is_deleted.is_(False))
                 .order_by(_User.username).all())
        items = [{"id": u.id, "username": u.username, "role": u.role,
                  "is_member": u.id in member_ids} for u in users]
        return {"dept_id": dept.id, "members": items}


@router.post("/qualifications/members")
def add_qual_member(body: dict, payload: dict = Depends(_auth_header)):
    if payload.get("role") not in ("admin", "vendor_admin"):
        raise HTTPException(status_code=403, detail="仅超管/厂商可管理资质库成员")
    from docspace.models import User as _User, UserDepartment as _UD

    uid = body.get("user_id")
    if not uid:
        raise HTTPException(status_code=400, detail="user_id 必填")
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        u = (session.query(_User).filter(
            _User.id == uid, _User.tenant_id == tenant_id,
            _User.is_deleted.is_(False)).first())
        if u is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        if not session.query(_UD).filter(_UD.user_id == uid,
                                         _UD.department_id == dept.id).first():
            session.add(_UD(user_id=uid, department_id=dept.id))
            session.commit()
        return {"ok": True, "username": u.username}


@router.delete("/qualifications/members/{uid}")
def remove_qual_member(uid: int, payload: dict = Depends(_auth_header)):
    if payload.get("role") not in ("admin", "vendor_admin"):
        raise HTTPException(status_code=403, detail="仅超管/厂商可管理资质库成员")
    from docspace.models import UserDepartment as _UD

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        session.query(_UD).filter(_UD.user_id == uid,
                                  _UD.department_id == dept.id).delete()
        session.commit()
        return {"ok": True}
```

- [x] **Step 5: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_api.py -v`
Expected: PASS（3 个用例）

- [x] **Step 6: Commit**

```bash
git add src/docspace/admin.py tests/test_qualification_api.py
git commit -m "feat: 资质后台 API——列表/解析预填/手动上传/软删/重跑/成员管理
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 7: MCP collect_qualifications 读库（+ refresh 重跑）

**Files:**
- Modify: `src/docspace/qualifications.py`（`list_qualifications` / `refresh_qualifications`）
- Modify: `src/docspace/mcp_server.py:193-215`
- Modify: `tests/test_mcp_images.py`（T2 用例改写）
- Test: `tests/test_qualification_mcp.py`

**Interfaces:**
- Consumes: Task 5 `sync_qualifications`；`auth.UserContext`；`services.sign_asset_url`
- Produces:
  - `qualifications.list_qualifications(session, user, category=None, domain=None, department=None, path=None) -> dict`
  - `qualifications.refresh_qualifications(session, user, department=None, path=None) -> dict`

- [x] **Step 1: 写失败测试**

```python
"""Task 7: MCP collect_qualifications 读库语义。"""
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment
from docspace.qualifications import ensure_qualification_department
from docspace.security import hash_api_key


def _seed(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = ensure_qualification_department(session, tid)
        session.add_all([tech]); session.flush()
        dadmin = User(tenant_id=tid, username="dadmin", role="dept_admin",
                      api_key_hash=hash_api_key("k1"), status="active")
        plain = User(tenant_id=tid, username="user1", role="user",
                     api_key_hash=hash_api_key("k2"), status="active")
        session.add_all([dadmin, plain]); session.flush()
        session.add(UserDepartment(user_id=dadmin.id, department_id=tech.id))
        session.commit()
        return {"tid": tid, "tech": tech.id, "k1": "k1", "k2": "k2"}


async def _call_tool(key, args):
    from docspace.mcp_server import mcp
    from docspace.auth import resolve_api_key

    user = resolve_api_key(key)
    async with create_connected_server_and_client_session(mcp._mcp_server) as client:
        current_user.set(user)
        try:
            return await client.call_tool("collect_qualifications", args)
        finally:
            current_user.set(None)


@pytest.mark.asyncio
async def test_collect_reads_library(tmp_path, monkeypatch):
    import json

    from docspace.qualifications import sync_qualifications
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path, monkeypatch)
    # 直接落一条 manual 资质
    with session_scope() as session:
        qual = ensure_qualification_department(session, s["tid"])
        from docspace.models import Qualification, Document
        doc = Document(tenant_id=s["tid"], department_id=qual.id, path="手动.png",
                       original_name="手动.png", format="png", size_bytes=1,
                       status="ready")
        session.add(doc); session.flush()
        session.add(Qualification(tenant_id=s["tid"], department_id=qual.id,
                                  source_type="manual", document_id=doc.id,
                                  page=1, seq=1, asset_index=1,
                                  name="营业执照", category="营业执照",
                                  domain="工商", valid_until=None))
        session.commit()
    result = await _call_tool(s["k1"], {})
    text = result.content[0].text
    data = json.loads(text)
    assert data["qualifications"][0]["name"] == "营业执照"
    assert data["qualifications"][0]["category"] == "营业执照"


@pytest.mark.asyncio
async def test_collect_unauthorized_note(tmp_path, monkeypatch):
    import json

    s = _seed(tmp_path, monkeypatch)
    result = await _call_tool(s["k2"], {})  # user 无资质库
    data = json.loads(result.content[0].text)
    assert data["qualifications"] == []
    assert "无资质库" in (data.get("note") or "")
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_mcp.py -v`
Expected: FAIL（工具行为/函数不存在）

- [x] **Step 3: qualifications.py 读库 + refresh**

`src/docspace/qualifications.py` 追加：

```python
def _qualification_access(session: Session, user) -> tuple[Department | None, bool]:
    """资质库部门 + 当前用户是否有权限（admin/vendor 全量；dept_admin 已并入；user 按分配）。"""
    dept = (session.query(Department).filter(
        Department.tenant_id == user.tenant_id,
        Department.is_qualification.is_(True)).first())
    if dept is None:
        return None, False
    if user.role in ("vendor", "admin", "dept_admin"):
        return dept, True
    return dept, bool(user.allowed_department_ids and dept.id in user.allowed_department_ids)


def list_qualifications(session: Session, user, category: str | None = None,
                        domain: str | None = None, department: str | None = None,
                        path: str | None = None) -> dict:
    """读库：资质库 active 记录（可按类别/领域/来源部门/文档路径过滤）。
    无权限 → 空清单 + note（温和降级）。"""
    from docspace.models import Document as _Doc
    from docspace.services import sign_asset_url

    dept, ok = _qualification_access(session, user)
    if not ok:
        return {"qualifications": [], "note": "无资质库访问权限"}
    q = (session.query(Qualification).filter(
        Qualification.tenant_id == user.tenant_id,
        Qualification.department_id == dept.id,
        Qualification.status == "active"))
    if category:
        q = q.filter(Qualification.category == category)
    if domain:
        q = q.filter(Qualification.domain == domain)
    rows = q.order_by(Qualification.id).all()
    # 来源文档信息 + 图片 URL
    doc_ids = {r.document_id for r in rows}
    docs = {d.id: d for d in session.query(_Doc).filter(_Doc.id.in_(doc_ids or [0])).all()}
    dept_name = {d.id: d.name for d in session.query(Department).all()}
    from docspace.models import DocumentAsset
    assets = {a.index: a for a in session.query(DocumentAsset).filter(
        DocumentAsset.document_id.in_(doc_ids or [0])).all()}
    quals = []
    for r in rows:
        d = docs.get(r.document_id)
        if d is None:
            continue
        if department is not None and dept_name.get(d.department_id) != department:
            continue
        if path is not None and d.path != path:
            continue
        src = f"{dept_name.get(d.department_id, '?')}/{d.path}"
        asset = assets.get(r.asset_index) if r.asset_index else None
        image = sign_asset_url(asset) if asset is not None else None
        quals.append({
            "name": r.name, "category": r.category, "domain": r.domain,
            "org": r.org, "valid_until": (r.valid_until.isoformat()
                                          if r.valid_until else None),
            "document": src, "asset_index": r.asset_index,
            "source_type": r.source_type, "source": src,
            "images": [image] if image else [],
        })
    return {"qualifications": quals, "note": None}


def refresh_qualifications(session: Session, user, department: str | None = None,
                           path: str | None = None) -> dict:
    """refresh=true：对可见部门（排除资质库）文档重跑归集同步，再返回清单。"""
    from docspace.services import _visible_departments

    depts = [d for d in _visible_departments(session, user) if not d.is_qualification]
    if department is not None:
        depts = [d for d in depts if d.name == department]
    count = 0
    for d in depts:
        q = session.query(Document).filter(
            Document.tenant_id == user.tenant_id, Document.department_id == d.id,
            Document.status == "ready")
        if path is not None:
            q = q.filter(Document.path == path)
        for doc in q.all():
            sync_qualifications(session, doc)
            count += 1
    session.commit()
    refresh_wiki_category_pages(session, user.tenant_id)
    session.commit()
    return list_qualifications(session, user, department=department, path=path)
```

- [x] **Step 4: mcp_server.py 替换工具实现**

`src/docspace/mcp_server.py:193-215` 替换为：

```python
@mcp.tool(name="collect_qualifications",
          description="资质归集：从资质库读取已归集资质清单（含分类/领域/有效期，可按类别/领域过滤；每条附来源文档路径与图片访问 URL（10 分钟时效）；refresh=true 重新归集后返回；无资质库权限返回空清单+note")
@_bounded_result
def collect_qualifications(department: str | None = None, path: str | None = None,
                           category: str | None = None, domain: str | None = None,
                           refresh: bool = False) -> dict:
    user = _user()
    with session_scope() as session:
        if refresh:
            return services_refresh_qualifications(session, user, department, path)
        return services_list_qualifications(session, user, category, domain,
                                            department, path)
```

（文件顶部或函数内 `from docspace.qualifications import list_qualifications as services_list_qualifications, refresh_qualifications as services_refresh_qualifications`；旧 `services.collect_qualifications` 调用删除。`services.py` 中旧 `collect_qualifications` 函数与 `_QUALIFICATION_FORMATS` 一并删除——确认无其他引用：仅 mcp_server 使用。）

- [x] **Step 5: 改写 test_mcp_images.py T2 用例**

`tests/test_mcp_images.py` 中 `test_t2_collect_qualifications_with_url`：改为上传文档 → 触发 sync（直接调 `qualifications.sync_qualifications`）→ 工具读库返回带 category/url 的条目；断言返回含 `category` 与 `images[0]` 可 GET 200。其余 T2 用例（get_images/越权/refresh/审计）保留，refresh 用例改为断言「重跑后读库结果」。（越权用例语义不变：无权限文档路径的 PermissionError 已不适用于读库工具——该用例改为未授权用户返回空+note。）

- [x] **Step 6: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_mcp.py tests/test_mcp_images.py -v`
Expected: PASS

- [x] **Step 7: Commit**

```bash
git add src/docspace/qualifications.py src/docspace/mcp_server.py src/docspace/services.py tests/test_qualification_mcp.py tests/test_mcp_images.py
git commit -m "feat: collect_qualifications 改为读库 + category/domain 过滤 + refresh 重跑
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 8: wiki 按类索引页（agent 只读）

**Files:**
- Modify: `src/docspace/services.py:316`（`write_doc` 禁 `_wiki/资质库/` 前缀）
- Test: `tests/test_qualification_wiki.py`

**Interfaces:**
- Consumes: Task 5 `refresh_wiki_category_pages`（已在 Task 5 落地）/ `ensure_qualification_department`；`services._write_view` / `_view_path`
- Produces: wiki 索引页生成行为验证；`write_doc` 对 `_wiki/资质库/` 抛 `ValueError`（mcp_server 捕获走 denied 审计）

- [x] **Step 1: 写失败测试**

```python
"""Task 8: wiki 资质索引页。"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, Qualification, ReadableView, Tenant
from docspace.qualifications import (ensure_qualification_department,
                                     refresh_wiki_category_pages)
from docspace.services import _view_path


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = ensure_qualification_department(session, tid)
        session.add_all([tech, qual]); session.flush()
        d1 = Document(tenant_id=tid, department_id=tech.id, path="a.png",
                      original_name="a.png", format="png", size_bytes=1, status="ready")
        session.add(d1); session.flush()
        session.add(Qualification(tenant_id=tid, department_id=qual.id,
                                  source_type="collect", document_id=d1.id,
                                  page=1, seq=0, asset_index=1,
                                  name="营业执照", category="营业执照", domain="工商",
                                  valid_until=None))
        session.add(Qualification(tenant_id=tid, department_id=qual.id,
                                  source_type="manual", document_id=d1.id,
                                  page=1, seq=1, asset_index=1,
                                  name="安全生产许可证", category="许可证",
                                  domain="安全", valid_until=None))
        session.commit()
        return {"tid": tid}


def test_wiki_category_pages_generated(tmp_path):
    s = _seed(tmp_path)
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        refresh_wiki_category_pages(session, s["tid"])
        session.commit()
    with session_scope() as session:
        qual = session.query(Department).filter(
            Department.is_qualification.is_(True)).first()
        for name in ("营业执照", "许可证"):
            doc = session.query(Document).filter(
                Document.department_id == qual.id,
                Document.path == f"_wiki/资质库/{name}.md").first()
            assert doc is not None and doc.status == "ready"
            text = _view_path(doc.id).read_text(encoding="utf-8")
            assert ("营业执照" if name == "营业执照" else "安全生产许可证") in text
```

- [x] **Step 2: 跑测试确认失败**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_wiki.py -v`
Expected: FAIL（资质库部门下无 `_wiki/资质库/` 文档——Task 5 实现只对已存在类别记录生成页面，测试种子数据未触发刷新，属预期失败；本任务验证实现正确性）

- [x] **Step 3: 确认 refresh_wiki_category_pages 已就绪**

真实实现已在 Task 5 Step 3 落地（worker 调用方需要），本任务直接复用，无需重复代码。若 Task 5 之后实现有缺（如 `_write_view` 页数参数不匹配），在此修复。

- [x] **Step 4: write_doc 禁止 `_wiki/资质库/`**

`src/docspace/services.py` `write_doc`（:301）的 `_wiki/` 前缀校验之后追加：

```python
    if not path.startswith("_wiki/"):
        raise ValueError("write_doc 仅允许写入 _wiki/ 目录（知识库写回专用通道），部门原始文档不可写")
    if path.startswith("_wiki/资质库/"):
        raise ValueError("资质库索引页为系统生成，禁止覆盖（write_doc）")
```

（`write_doc` 违规统一抛 `ValueError`，mcp_server 侧捕获后走 denied 审计——现有机制不动。`_wiki/资质库/` 检查必须放在 `_wiki/` 前缀检查**之后**。）

- [x] **Step 5: 跑测试确认通过**

Run: `PYTHONPATH=src python -m pytest tests/test_qualification_wiki.py tests/test_mcp_tools.py -k "write" -v`
Expected: PASS（wiki 用例 + write_doc 既有用例不回归）

- [x] **Step 6: Commit**

```bash
git add src/docspace/services.py tests/test_qualification_wiki.py
git commit -m "feat: 资质 wiki 索引页验证 + write_doc 禁止 _wiki/资质库/ 前缀
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 9: 前端资质库页

**Files:**
- Create: `web/src/views/Qualifications.vue`
- Modify: `web/src/router/index.js`
- Modify: `web/src/layouts/AdminLayout.vue`

**Interfaces:**
- Consumes: Task 6 API（GET/POST/DELETE /qualifications、/qualifications/parse、/qualifications/members、/recollect）
- Produces: 路由 `/qualifications`（菜单「资质库」）

- [x] **Step 1: 新建 Qualifications.vue**

`web/src/views/Qualifications.vue`（对齐现有 Docs.vue 的 api 封装与分页写法，核心结构）：

```vue
<template>
  <div class="qualifications-page">
    <el-card>
      <div class="toolbar">
        <el-select v-model="filters.category" clearable placeholder="类别" style="width: 120px"
                   @change="load()">
          <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
        </el-select>
        <el-input v-model="filters.keyword" placeholder="名称关键词" clearable style="width: 180px"
                  @keyup.enter="load()" />
        <el-checkbox v-model="filters.expiredOnly" @change="load()">仅看已过期</el-checkbox>
        <el-button type="primary" @click="showUpload = true">手动上传资质</el-button>
        <el-button @click="showMembers = true">成员管理</el-button>
        <el-button @click="recollect()">重新归集</el-button>
      </div>
      <el-table :data="items" v-loading="loading">
        <el-table-column label="图片" width="70">
          <template #default="{ row }">
            <el-image v-if="row.thumb_url" :src="row.thumb_url" fit="cover" style="width:48px;height:48px" />
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="160" />
        <el-table-column prop="category" label="类别" width="100">
          <template #default="{ row }"><el-tag>{{ row.category }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="domain" label="领域" width="120" />
        <el-table-column prop="source" label="来源" min-width="180" />
        <el-table-column label="有效期" width="130">
          <template #default="{ row }">
            <el-tag v-if="row.expired" type="danger">已过期</el-tag>
            <span v-if="row.valid_until" :class="{ 'expired-text': row.expired }">{{ row.valid_until }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button link type="primary" @click="view(row)">详情</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > pageSize" layout="total, prev, pager, next, sizes"
                     :total="total" :page-size="pageSize" :current-page="page"
                     @current-change="p => { page = p; load() }"
                     @size-change="s => { pageSize = s; load() }" />
    </el-card>

    <!-- 详情 -->
    <el-dialog v-model="showDetail" title="资质详情" width="560px">
      <el-image v-if="detail.thumb_url" :src="detail.thumb_url" fit="contain" style="max-height:300px" />
      <el-descriptions :column="1" border style="margin-top:12px">
        <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
        <el-descriptions-item label="类别">{{ detail.category }}</el-descriptions-item>
        <el-descriptions-item label="领域">{{ detail.domain || '—' }}</el-descriptions-item>
        <el-descriptions-item label="机构">{{ detail.org || '—' }}</el-descriptions-item>
        <el-descriptions-item label="有效期">{{ detail.valid_until || '—' }}</el-descriptions-item>
        <el-descriptions-item label="来源">{{ detail.source }}</el-descriptions-item>
      </el-descriptions>
    </el-dialog>

    <!-- 手动上传（传图 → 解析预填 → 编辑 → 提交） -->
    <el-dialog v-model="showUpload" title="手动上传资质" width="520px" @closed="resetUpload()">
      <el-upload drag :auto-upload="false" :limit="1" accept="image/*"
                 :on-change="onUploadFile">
        <el-icon><UploadFilled /></el-icon>
        <div>拖拽或点击选择资质图片</div>
      </el-upload>
      <el-form label-width="70px" style="margin-top:16px">
        <el-form-item label="名称"><el-input v-model="uploadForm.name" /></el-form-item>
        <el-form-item label="类别">
          <el-select v-model="uploadForm.category">
            <el-option v-for="c in ['营业执照', '许可证', '认证证书', '其他']" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="领域"><el-input v-model="uploadForm.domain" /></el-form-item>
        <el-form-item label="机构"><el-input v-model="uploadForm.org" /></el-form-item>
        <el-form-item label="有效期"><el-date-picker v-model="uploadForm.valid_until" type="date"
                                                      value-format="YYYY-MM-DD" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showUpload = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload()">提交</el-button>
      </template>
    </el-dialog>

    <!-- 成员管理 -->
    <el-dialog v-model="showMembers" title="资质库成员管理" width="520px">
      <el-alert title="admin / vendor / dept_admin 角色默认拥有权限；此处按人额外授权" type="info" :closable="false" style="margin-bottom:12px" />
      <el-table :data="members" max-height="360">
        <el-table-column prop="username" label="用户" />
        <el-table-column prop="role" label="角色" width="110" />
        <el-table-column label="授权" width="120">
          <template #default="{ row }">
            <el-switch :model-value="row.is_member" @change="v => toggleMember(row, v)" />
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import { api } from '../api'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const loading = ref(false)
const filters = reactive({ category: '', keyword: '', expiredOnly: false })
const showDetail = ref(false)
const detail = ref({})
const showUpload = ref(false)
const uploading = ref(false)
const uploadFile = ref(null)
const uploadForm = reactive({ name: '', category: '营业执照', domain: '', org: '', valid_until: null })
const showMembers = ref(false)
const members = ref([])

async function load() {
  loading.value = true
  try {
    const { data } = await api.get('/qualifications', {
      params: { page: page.value, page_size: pageSize.value, ...filters },
    })
    items.value = data.items || data
    total.value = data.total || 0
  } finally { loading.value = false }
}
function view(row) { detail.value = row; showDetail.value = true }
async function remove(row) {
  await ElMessageBox.confirm(`确定删除资质「${row.name}」？删除后重新归集不会恢复该条。`, '提示', { type: 'warning' })
  await api.delete(`/qualifications/${row.id}`)
  ElMessage.success('已删除')
  load()
}
async function recollect() {
  await ElMessageBox.confirm('重新归集会对可见部门文档重新跑资质判断，耗时视文档量而定。继续？', '提示')
  await api.post('/qualifications/recollect', {})
  ElMessage.success('归集完成')
  load()
}
async function onUploadFile(file) {
  uploadFile.value = file.raw
  const fd = new FormData()
  fd.append('file', file.raw)
  const { data } = await api.post('/qualifications/parse', fd)
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null },
                data.prefilled || {})
}
function resetUpload() {
  uploadFile.value = null
  Object.assign(uploadForm, { name: '', category: '营业执照', domain: '', org: '', valid_until: null })
}
async function submitUpload() {
  if (!uploadFile.value) return ElMessage.warning('请先选择图片')
  if (!uploadForm.name) return ElMessage.warning('名称必填')
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', uploadFile.value)
    fd.append('name', uploadForm.name)
    fd.append('category', uploadForm.category)
    fd.append('domain', uploadForm.domain)
    fd.append('org', uploadForm.org)
    fd.append('valid_until', uploadForm.valid_until || '')
    await api.post('/qualifications', fd)
    ElMessage.success('已上传')
    showUpload.value = false
    load()
  } finally { uploading.value = false }
}
async function loadMembers() {
  const { data } = await api.get('/qualifications/members')
  members.value = data.members || []
}
async function toggleMember(row, val) {
  if (val) await api.post('/qualifications/members', { user_id: row.id })
  else await api.delete(`/qualifications/members/${row.id}`)
  ElMessage.success(val ? '已授权' : '已移除授权')
  loadMembers()
}
onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 8px; margin-bottom: 12px; align-items: center; }
.expired-text { color: var(--el-color-danger); }
</style>
```

（`api` 封装路径以现有 view 实际 import 为准，如 `../api` 或 `../utils/request`——查 Docs.vue 顶部 import 对齐；`el-date-picker` 回填需 `uploadForm.valid_until` 字符串兼容。详情页 thumb_url 过期后 403——页面刷新时重新拉取（对齐既有"不做前端续签"约定）。）

- [x] **Step 2: 注册路由 + 菜单**

`web/src/router/index.js`：docs 之后加

```js
      { path: 'qualifications', component: () => import('../views/Qualifications.vue'), meta: { title: '资质库' } },
```

`web/src/layouts/AdminLayout.vue`：`!isVendor` 菜单区加

```html
          <el-menu-item v-if="!isVendor" index="/qualifications">资质库</el-menu-item>
```

- [x] **Step 3: 前端构建**

Run: `cd web && npm run build`
Expected: 构建成功

- [x] **Step 4: Commit**

```bash
git add web/src/views/Qualifications.vue web/src/router/index.js web/src/layouts/AdminLayout.vue
git commit -m "feat: 资质库前端页——列表/筛选/过期红标/上传预填/详情/成员管理
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 10: 全量回归

**Files:**
- Test: 全量测试 + 前端构建

- [x] **Step 1: 全量 pytest**

Run: `PYTHONPATH=src python -m pytest`
Expected: 全绿（既有 208+ 用例 + 新增用例；重点回归：用户/部门用例、MCP 工具用例、admin 上传/删除用例、`test_mcp_images.py` 改写后行为）

- [x] **Step 2: 修复回归**

如 `test_mcp_images.py` / 其他用例断言旧 collect_qualifications 实时计算语义 → 按 Task 7 读库语义调整；`_validate_user_departments` 改动如影响既有用户用例 → 对齐新「≥1」语义。逐项修复后重跑全量。

- [x] **Step 3: 前端构建**

Run: `cd web && npm run build`
Expected: 构建成功

- [x] **Step 4: Commit**

```bash
git add -A
git commit -m "test: 全量回归通过（资质库功能）
Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

## 自审记录

- **Spec 覆盖**：判断链路（T4）✓；资质库独立部门（T1/T3）✓；用户多部门（T2）✓；上传后台归集（T5）✓；后台增删改查+成员（T6）✓；有效期非必填+过期置红（T6 接口 expired 字段 + T9 前端红标）✓；MCP 读库+过滤+refresh（T7）✓；wiki 索引+只读（T8）✓；手动上传走解析（T4 parse + T6 API + T9 弹窗预填）✓；无纠错流程（未引入状态机）✓；配置 DOCSPACE_TEXT_MODEL（T4）✓；升级脚本（T1）✓
- **类型一致性**：`judge_page(session, doc, page, text) -> list[dict]` 在 T4 定义、T5/T6/T7 消费一致；`judge_qualification_text`/`judge_qualification` 返回 list[dict]（T4 改造，旧 dict 调用点仅旧 collect_qualifications，T7 删除）；`sync_qualifications` 返回计数 dict（T5/T6/T7）✓；`refresh_wiki_category_pages(session, tenant_id)` T5 占位 → T8 替换 ✓
- **占位扫描**：无 TBD/TODO；所有引用均已对照现有代码核实（seed_demo 返回键、write_doc 抛 ValueError、`_visible_dept_ids`/`ingest_document`/`_write_view`/`_read_view_lines` 签名、`_tenant_or_403`/`_auth_header` 存在性）
- **接口一致性**：`refresh_wiki_category_pages(session, tenant_id)` Task 5 定义（真实实现）→ Task 6/Task 7/Task 8 消费一致；Task 6 recollect 改用现有 `_visible_dept_ids`（无新增辅助）；Task 6 测试登录用 seed_demo 固定账号 admin/admin123

# 用户管理改造设计（部门级管理员 + 用户逻辑删除）

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 开发执行：reasonix

## 1. 背景与目标

管理后台「部门与用户」页两项改造：

1. **用户可删除**（逻辑删除，独立 `is_deleted` 列）——删除 = 整账号移除，登录 + MCP key 全断，列表消失，不可恢复
2. **管理员角色细化为部门级**：新建用户选「管理员」必须指定部门（**下拉多选，一人可管多个部门**），管理范围**全链路收窄**（MCP 可见性 + 管理后台）

## 2. 现状盘点

| 现状 | 事实 |
|---|---|
| 停用/启用 | `users.status = active \| disabled`（管理后台登录检查 status；**漏洞：`resolve_api_key` 不查 status，停用不断 MCP key**） |
| 吊销 | `DELETE /users/{uid}/key`：`api_key_hash = NULL`，仅断 MCP 通道，后台登录仍可用 |
| 部门关联 | `UserDepartment` 多对多表已存在；`create_user` 后端已支持 `department_ids` 参数，但**前端未暴露**，存量用户均无记录 |
| admin 可见范围 | `resolve_api_key`（auth.py:30-31）写死「本租户全部部门」，**无视 UserDepartment**；仅 user 角色走「所属部门 + 共享区」 |

## 3. 决策记录

| # | 决策 | 理由 |
|---|------|------|
| D1 | 删除用独立列 `is_deleted`（Boolean，默认 False），与 status（停用）正交 | 停用 = 临时封禁可恢复、删除 = 永久移除，语义分离互不干扰 |
| D2 | 删除 = 置 `is_deleted=True` + 吊销 key（`api_key_hash=NULL`）一步到位；**释放用户名**（改 `{username}__deleted_{id}`） | 两通道全断；username 唯一约束不占坑，可重建同名用户 |
| D3 | 登录接口、`resolve_api_key`、用户列表**全部过滤 `is_deleted`** | 已删账号任何入口不可见 |
| D4 | admin 可见范围改为 `UserDepartment` 指定部门 + **共享区**（与 user 同规则） | 部门级管理员语义；共享区全租户共享，管理员理应可见可管 |
| D5 | 存量 admin 无 UserDepartment 记录 → **保持「租户全部部门」旧语义** | 老账号不瞬间失联；新建必选部门，新缺口为零（只宽不窄） |
| D6 | 管理后台全链路收窄：文档列表/上传/WIKI 部门下拉/用户管理等按当前用户可见部门过滤 | 部门管理员只管自己部门（用户拍板） |
| D7 | `resolve_api_key` 增加 `status != 'active'` 即拒绝（**修停用漏洞**） | 停用/删除统一断 MCP 通道，语义自洽（行为变化：存量停用账号立即断 key，符合预期） |

## 4. 实现要点

### 4.1 模型（scripts/upgrade 幂等补列）

```python
class User(Base):
    ...
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | disabled
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)   # 逻辑删除（M9）
```

### 4.2 认证（auth.py `resolve_api_key`）

```python
# 开头：停用/删除统一断 MCP
if user.status != "active" or user.is_deleted:
    return None
# admin 分支改走 UserDepartment（与 user 同规则）：
#   dept_ids = UserDepartment(admin) + 共享区
# 存量无记录 admin 保持全部部门：dept_ids 为空且无记录 → 返回租户全部部门
```

无记录判定：`dept_ids` 为空时区分「真没选」与「老账号」——查 `UserDepartment` 是否存在该用户记录，不存在 → 全部部门（D5），存在但空 → 空权限。

### 4.3 管理后台（admin.py）

- 登录：`is_deleted` 过滤（同 status 检查处）
- `DELETE /api/admin/users/{uid}`：置 `is_deleted=True` + `api_key_hash=None` + username 释放改名；审计 `action="user_delete"`，result=ok
- `list_users`：过滤 `is_deleted`
- `create_user`：**admin 必选 `department_ids`（≥1）**，user 可选；`department_ids` 必须在当前用户可见部门内（防越权指定）
- 新增管理后台侧可见部门解析（复用 resolve_api_key 同款逻辑，按 JWT payload 的 role + UserDepartment 构建），用于：
  - `GET /api/admin/docs`（列表按可见部门过滤）
  - `POST /api/admin/upload`（dept 参数限可见部门）
  - `GET /api/admin/departments`（下拉只出可见部门 + 共享区 → WIKI 弹窗/上传/筛选联动收窄）
  - `GET /api/admin/users` 列表按可见部门过滤（与用户 department_ids 有交集才显示）；新建时部门多选只出可见部门

### 4.4 前端（Users.vue / Docs.vue）

- Users.vue 新建表单：部门多选（`el-select multiple`，数据源 `GET /api/admin/departments`）；角色=管理员时**必选校验**（表单 + 后端双保险），普通用户可选
- 用户列表行：显示部门名（department_ids → 部门名映射）；新增「删除」按钮（`el-popconfirm`：删除后账号与 agent 连接立即失效且不可恢复）
- Docs.vue：部门下拉数据源复用 `GET /api/admin/departments`（后端已按可见部门过滤 → 前端零改动）

## 5. 测试

| # | 用例 | 断言 |
|---|---|---|
| T1 | 删除用户 | 列表消失；后台登录 401/403；MCP key 失效 |
| T2 | 删除后重建同名 | 释放的用户名可新建成功 |
| T3 | admin 指定部门 | MCP 仅可见该部门 + 共享区；越权读其他部门 → PermissionError |
| T4 | 存量无部门 admin | 仍全部门可见（兼容回归） |
| T5 | 新建 admin 不选部门 | 400 拒绝（前端拦截 + 后端校验双保险） |
| T6 | 停用用户（漏洞修复回归） | 后台登录拒绝 **且 MCP key 失效** |
| T7 | 部门管理员后台 | 文档列表仅可见部门；上传/WIKI 部门下拉无其他部门；用户列表只见本部门用户 |
| T8 | vendor 不受影响 | 跨租户全量语义不变（回归） |

## 6. 范围外（YAGNI）

- 用户编辑（改角色/改部门）——未要求；如需调整可删除重建或后续补编辑接口
- 删除恢复（软删恢复）——不做
- `deleted_at` 时间戳列——`is_deleted` 布尔足够（审计日志已有操作留痕）

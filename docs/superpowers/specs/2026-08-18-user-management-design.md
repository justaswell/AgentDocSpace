# 用户管理改造设计（角色细分 + 用户逻辑删除）

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 开发执行：reasonix

## 1. 背景与目标

管理后台「部门与用户」页改造，用户拍板的权限模型（2026-08-18）：

| 角色 | 语义 | 部门范围 | 管理后台登录 | 新建时部门设置 |
|---|---|---|---|---|
| `admin` | **超管**（租户级） | 全部部门 | ✅ | 勾选所有部门（只读展示） |
| `dept_admin` | **部门管理员**（新增角色） | UserDepartment 指定部门 + 共享区 | ✅ | 多选必选（一人可管多部门，一个部门可有多管理员） |
| `user` | 普通用户 | **唯一部门** + 共享区 | ❌ 拒绝 | 单选必选 |
| `vendor` | 厂商 | 跨租户全量 | ✅ | —（不变） |

附带需求：**用户可删除**（逻辑删除，独立 `is_deleted` 列）。

## 2. 现状盘点

| 现状 | 事实 |
|---|---|
| 停用/启用 | `users.status = active \| disabled`（后台登录检查 status；**漏洞：`resolve_api_key` 不查 status，停用不断 MCP key**） |
| 吊销 | `DELETE /users/{uid}/key`：`api_key_hash = NULL`，仅断 MCP 通道 |
| 后台登录权限 | **现状任何角色（含 user）都能登录管理后台**（login 只查密码 + status）——需收窄为 admin/dept_admin/vendor |
| 部门关联 | `UserDepartment` 多对多已存在；`create_user` 后端已收 `department_ids`，前端未暴露 |
| admin 可见范围 | 租户全部部门（**符合超管语义，保持不变**） |
| user 可见范围 | UserDepartment 所属部门 + 共享区（逻辑已存在；**唯一部门约束缺前端单选与后端校验**） |

## 3. 决策记录

| # | 决策 | 理由 |
|---|------|------|
| D1 | 删除用独立列 `is_deleted`（Boolean，默认 False），与 status（停用）正交 | 停用 = 临时封禁可恢复、删除 = 永久移除，语义分离 |
| D2 | 删除 = 置 `is_deleted=True` + 吊销 key 一步到位；**释放用户名**（改 `{username}__deleted_{id}`） | 两通道全断；username 唯一约束不占坑，可重建同名 |
| D3 | 登录接口、`resolve_api_key`、用户列表全部过滤 `is_deleted` | 已删账号任何入口不可见 |
| D4 | **admin = 超管**，租户全部部门（原语义不变，不依赖 UserDepartment）；新增 **`dept_admin`** 角色 = UserDepartment 指定部门 + 共享区（与 user 同可见性规则） | 用户拍板：超管全部门、部门管理员按勾选 |
| D5 | **仅 admin / dept_admin / vendor 可登录管理后台**；user 登录 → 403（提示用 API key 走 MCP） | 后台是管理入口，普通用户是 agent 使用方 |
| D6 | user 新建时**部门单选必选**（唯一部门）；后端校验仅 1 个 department_id；可见性 = 所属部门 + 共享区（现有逻辑） | 用户拍板：普通用户唯一部门 |
| D7 | `resolve_api_key` 增加 `status != 'active'` 或 `is_deleted` 即拒绝（**修停用漏洞**） | 停用/删除统一断 MCP 通道（行为变化：存量停用账号立即断 key） |
| D8 | 超管 UI 形态：角色=admin 时部门区**默认勾选全部且只读**（展示「全部部门」）；后端不存 UserDepartment（admin 恒为全部门） | 用户拍板「超管就勾选所有部门就可以了」；后端零存储 |
| D9 | 管理后台按角色收窄：dept_admin 的文档列表/上传/WIKI 部门下拉/用户列表按可见部门过滤（**全链路收窄**，用户拍板）；admin/vendor 全量 | 部门管理员只管自己部门 |

## 4. 实现要点

### 4.1 模型（scripts/upgrade 幂等补列）

```python
class User(Base):
    ...
    role: Mapped[str] = mapped_column(String(20))  # vendor | admin | dept_admin | user
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | disabled
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)   # 逻辑删除
```

role 是 String(20)，新增 `dept_admin` 无需 DDL；仅 `is_deleted` 走 upgrade 补列。

### 4.2 认证（auth.py `resolve_api_key`）

```python
# 开头（D7）：停用/删除统一断 MCP
if user.status != "active" or user.is_deleted:
    return None
# 分支：
#   vendor   → None（不限部门）
#   admin    → 租户全部部门（原逻辑不变，D4）
#   dept_admin → UserDepartment 指定部门 + 共享区（新增分支，与 user 同规则）
#   user     → UserDepartment 所属部门 + 共享区（原逻辑不变）
```

### 4.3 管理后台（admin.py）

- 登录（D5）：`role not in (admin, dept_admin, vendor)` → 403「普通用户不可登录管理后台，请使用 API key」
- 登录 + `resolve_api_key` 同点过滤 `is_deleted`
- `DELETE /api/admin/users/{uid}`（D2）：置 `is_deleted=True` + `api_key_hash=None` + username 释放改名；审计 `action="user_delete"`
- `list_users`：过滤 `is_deleted`；返回 `department_ids`（已有）
- `create_user` 校验（D6/D8/D9）：
  - `admin`：不接收/忽略 `department_ids`（恒全部门）
  - `dept_admin`：`department_ids` 多选必选（≥1），且须在当前用户可见部门内（防越权指定）
  - `user`：`department_ids` **恰 1 个**，且须在可见部门内
- 管理后台侧可见部门解析（按 JWT payload 的 role + UserDepartment 构建，dept_admin 收窄），用于：
  - `GET /api/admin/docs`（列表按可见部门过滤）
  - `POST /api/admin/upload`（dept 限可见部门）
  - `GET /api/admin/departments`（下拉只出可见部门 + 共享区 → WIKI 弹窗/上传联动收窄）
  - `GET /api/admin/users`（dept_admin 只见与自己部门有交集的用户；新建时部门可选范围同步收窄）

### 4.4 前端（Users.vue）

- 角色下拉三项：超管 / 部门管理员 / 普通用户（映射 admin / dept_admin / user）
- 部门控件三态：
  - 超管 → 部门多选**默认全选 + 禁用**（只读「全部部门」）
  - 部门管理员 → `el-select multiple` **多选必选**（前端校验 + 后端双保险）
  - 普通用户 → `el-select` **单选必选**
- 用户列表：角色标签（超管/部门管理员/普通用户）+ 部门名列（department_ids → 部门名映射）+「删除」按钮（`el-popconfirm`：删除后账号与 agent 连接立即失效且不可恢复）
- Docs.vue：部门下拉复用 `GET /api/admin/departments`（后端已按角色过滤 → 前端零改动）

## 5. 测试

| # | 用例 | 断言 |
|---|---|---|
| T1 | 删除用户 | 列表消失；后台登录拒绝；MCP key 失效 |
| T2 | 删除后重建同名 | 释放的用户名可新建成功 |
| T3 | dept_admin 指定多部门 | MCP 仅可见指定部门 + 共享区；越权读其他部门 → PermissionError |
| T4 | dept_admin 后台 | 文档列表仅可见部门；上传/WIKI 部门下拉无其他部门；用户列表只见本部门用户 |
| T5 | 超管 admin | 全部门可见可管（回归）；新建时部门区只读全选、后端不存 UserDepartment |
| T6 | 新建 dept_admin 不选部门 / user 不选或选多个 | 400 拒绝（前端 + 后端双校验） |
| T7 | 普通用户登录后台 | 403 拒绝（用 API key 走 MCP 正常） |
| T8 | 停用用户（漏洞修复回归） | 后台登录拒绝 **且 MCP key 失效** |
| T9 | vendor 不受影响 | 跨租户全量语义不变（回归） |

## 6. 范围外（YAGNI）

- 用户编辑（改角色/改部门）——未要求；如需调整可删除重建或后续补编辑接口
- 删除恢复（软删恢复）——不做
- `deleted_at` 时间戳列——`is_deleted` 布尔足够（审计日志已有操作留痕）
- 存量多部门 user 迁移——不做（业务约束从新建起保证；存量数据保留现状）

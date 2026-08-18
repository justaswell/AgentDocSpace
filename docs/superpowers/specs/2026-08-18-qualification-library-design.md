# 资质库设计方案（独立部门 + 用户多部门 + 判断链路 OCR→LLM/VLM 兜底）

> 日期：2026-08-18
> 前置：M8 资质归集（`collect_qualifications` 实时计算，无落库）；M10 图片资产（`document_assets` + 对象存储）；OCR-VLM 分层（RapidOCR 文字层已交付）
> 定稿决策（brainstorming 确认）：范围两块全做（后台资质管理 + 判断链路改造）；管理型但**无纠错流程**（单纯增删改查）；上传自动归集**后台线程跑**；**资质库 = 独立部门**（权限零特例）；普通用户放开为**多部门**；VLM 保留为**兜底**

## 1. 背景与目标

agent 写作时提出「我需要 xxx 资质」，现在只能靠 `collect_qualifications` 的实时归集 + agentic search 全库检索。目标：把资质**分类打标签**（营业执照/许可证/认证证书 + 领域 + 有效期），让 agent 按类别快速定位；资质作为**独立知识库**（全图片）落库管理，可手动增删；agent 可经 MCP 工具或 wiki 索引页两条路径检索。

定位：**优化点而非必须点**（资质文件不多、文档间有重复）；准确率 > 速度——判断链路以 OCR→LLM 为主（快/便宜）是速度成本妥协，**VLM 必须保留兜底**保证准确率下限。

## 2. 范围

**做**：
- 判断链路：OCR 文字 → 文本 LLM 分类判断，VLM 看图兜底（OCR 失败/低置信）
- 资质落库 + 后台资质管理页（列表/筛选/详情/手动上传/删除/成员管理）
- 资质库 = 独立部门，权限走部门机制（UserDepartment），精确到人
- 普通用户放开为多部门（原恰 1 个）
- 上传后自动归集（后台线程，不阻塞上传）
- wiki 按类别生成索引页（`_wiki/资质库/`，agent 只读）

**不做**：
- 核对/纠错流程（无状态机、无人工修正字段）
- 定时任务（仅上传自动 + 手动重跑）
- 资质导出
- 类别自定义（category 固定枚举：营业执照/许可证/认证证书/其他）
- 单文档归集的并发/批量加速（顺序执行维持）

## 3. 设计

### 3.1 判断链路（collect_qualifications 核心改造）

```
上传后（OCR 已完成，视图文件就绪）
  → 逐页读 OCR 文字 → 文本 LLM（DOCSPACE_TEXT_MODEL，复用 vision base_url/api_key）
  → 输出数组 [{"is_qualification", "category", "domain", "name", "org", "valid_until", "confidence"}, ...]（每页 0..N 条）
  ├─ 该页 OCR 为空/失败 或 confidence=low → VLM 兜底看图（judge_qualification 改造版，prompt 升级为输出同构 JSON）
  │    ├─ 内嵌图页：读 document_assets 字节
  │    └─ 扫描 PDF 页：pdfimages 按页抽图（复用 M8 提取逻辑）→ VLM
  └─ 非资质 → 无记录
```

- **prompt 约束**：单纯文字提及证照不算（避免「我们持有营业执照」误判）；每页输出 0..N 条（**不设每页上限**，防遗漏）
- category 枚举：`营业执照` / `许可证` / `认证证书` / `其他`；domain 自由文本（如 安全生产、食品、建筑）；valid_until 可空
- `judge_qualification` **保留改造为 VLM 兜底**（不删除）；`QUALIFICATION_PROMPT` 随 VLM 兜底 prompt 升级，旧 vision_cache 条目因 prompt_hash 变化自然失效，无需清理
- 深度解析（transcribe_image）与 describe 的 VLM 路径不动
- 文本 LLM 便宜快 → 判断结果不需要 VisionCache 缓存；VLM 兜底沿用 VisionCache

### 3.2 数据模型

**`departments` 加列** `is_qualification`（bool，默认 false）。升级时每个租户**幂等创建**「资质库」部门（is_qualification=true）。

**新表 `qualifications`**：

| 字段 | 说明 |
|---|---|
| id | 自增 |
| tenant_id / department_id | 恒为资质库部门 id（权限统一走部门） |
| source_type | `collect`（机器归集）/ `manual`（手动上传） |
| document_id | 来源文档（机器归集=源文档；手动上传=资质库部门下的图片文档） |
| page / seq | 机器归集：源文档页 + 该页输出数组下标；`(document_id, page, seq)` 唯一 |
| asset_index | 机器归集：源文档内嵌图序号（可空，扫描件页无图）；手动上传恒 1 |
| name / category / domain / org / valid_until | valid_until 可空（date） |
| status | `active` / `deleted`（软删） |
| created_at / updated_at | |

图片统一经 `document_id + asset_index` 走现有 `sign_asset_url` 获取，**无独立图片字段**（手动上传 = 资质库部门下建图片文档，走现有上传 OCR 管线，原文件即 DocumentAsset index=1）。

**授权**：不建独立权限表——**UserDepartment 即授权表**（资质库部门的成员 = 有权限的人）。

### 3.3 资质库部门与可见性（权限零特例）

| 角色 | 资质库部门可见性 |
|---|---|
| admin / vendor | 全量（既有逻辑天然覆盖） |
| dept_admin | UserDepartment + 共享区 + **资质库部门**（可见部门逻辑并入一行，与共享区并入同构）——「默认拥有」 |
| user | UserDepartment（多部门）+ 共享区；**不含资质库**，除非被分配 |

- 可见性逻辑 `_visible_dept_ids`（admin.py）/ `_visible_departments`（services.py）同步修改，**无路径特例**（read/search 全走正常部门权限）
- 未授权 agent 调 collect_qualifications：可见部门无资质库 → 空结果 + note，温和降级
- 成员管理：仅 admin/vendor 可管理资质库部门成员（dept_admin 不显示入口）；添加/移除 = 增删 UserDepartment 记录

### 3.4 用户多部门（放开限制）

- `_validate_user_departments`（admin.py:661）：普通 user 从「恰 1 个」改为「≥1 个」（dept_admin 逻辑不变）
- Users.vue：普通用户部门单选改多选（复用 dept_admin 多选组件），显示层 `deptNames(row.department_ids)` 已兼容
- 存量数据兼容：单部门用户不受影响；可见性逻辑本就是 set 合并，天然支持

### 3.5 上传自动归集（后台线程，不阻塞上传）

- 上传成功后文档 id 入**内存队列**（`queue.Queue`）
- app 启动 spawn **daemon 后台线程**（参照现有 audit 30s flush 模式）：逐个文档跑判断链路 → 写 qualifications（挂资质库部门）→ 刷新 wiki 类别页
- 幂等：重建同步逻辑以 `(document_id, page, seq)` 为键——同键 active 更新、deleted 不复活、未命中置 deleted；多 worker 重复处理无害
- LLM/VLM 全未配置 → 跳过该文档并记日志，不阻断
- 上传接口本身仅多一行入队，耗时不变

### 3.6 后台资质管理页（Qualifications.vue + 路由「资质库」+ 菜单）

- **列表**：名称、类别 tag、领域、机构、来源（机器归集→部门/文档路径，手动→「手动上传」）、有效期（**过期红标「已过期」**，为空不标）、操作（详情/删除）
- **筛选**：类别 / 领域 / 部门 / 关键词 / 仅看已过期；分页对齐现有 docs 列表（10/15/20）
- **详情**：图片大图 + 全字段 + 来源文档跳转
- **手动上传弹窗**：传图 → 自动解析（OCR→LLM，无文字/低置信 VLM 兜底）→ 字段预填（可编辑）→ 提交；提交 = 资质库部门下建图片文档（走上传管线）+ qualifications 记录
- **删除**：确认弹窗，软删（重跑不复活）
- **成员管理入口**：弹窗列出资质库部门成员，按人添加/移除（仅 admin/vendor 可见入口）；顶部提示「admin / vendor / dept_admin 角色默认拥有权限」

### 3.7 后端接口（admin.py 新增，全部走部门可见性校验）

```
GET    /api/admin/qualifications               列表+筛选+分页（含 expired 标记）
POST   /api/admin/qualifications               手动上传（multipart 图 + 可编辑字段，后端解析预填）
DELETE /api/admin/qualifications/{id}          软删
POST   /api/admin/qualifications/recollect     手动重跑；参数 department（部门名）/path（文档路径）可选，留空=全部，对齐 collect_qualifications 签名
GET    /api/admin/qualifications/members       成员列表（含可添加用户候选）
POST   /api/admin/qualifications/members       添加成员（仅 admin/vendor）
DELETE /api/admin/qualifications/members/{uid} 移除成员（仅 admin/vendor）
```

### 3.8 MCP 工具 `collect_qualifications`（语义变更：读库为主）

- 默认**读库**：范围 = 资质库部门下 active 记录；签名加可选 `category` / `domain` 过滤；返回含 category/domain/valid_until/source/source_type/images（签名 URL）
- **旧字段兼容**：name/org/valid_until/document 保留
- `refresh=true` → 重跑判断链路并同步库（含 VLM 兜底）后返回
- 无资质库权限 → `{"qualifications": [], "note": "无资质库访问权限"}`（温和降级不抛错）

### 3.9 wiki 按类索引（agent 第二条检索路径）

- 按类别生成 `_wiki/资质库/{category}.md`（资质库部门下的文档，**正常部门权限，零特例**）：markdown 表格（名称/机构/有效期/来源 + 图片位置标注「文档 X 内嵌图 #N」，不塞会过期的签名 URL——agent 要图走工具拿新 URL）
- 资质记录变更（归集/手动/删除/重跑）→ 重生成对应类别页（后台线程内顺带执行）
- `write_doc` 禁止 `_wiki/资质库/` 前缀（系统生成物，agent 只读）
- 系统生成文档走服务层内部写入通道（不走 write_doc 校验）

### 3.10 配置与升级

- 新增 `DOCSPACE_TEXT_MODEL`（默认 `qwen-vl-max`，可换 qwen-turbo 等纯文本模型）；base_url/api_key 复用现有视觉配置，零新增凭据
- `scripts/upgrade` 新版本（幂等）：departments 加 `is_qualification` 列 + 每租户建「资质库」部门 + 建 `qualifications` 表（含唯一键 `(document_id, page, seq)`、索引）

## 4. 测试

| 测试 | 内容 |
|---|---|
| 判断链路 | mock LLM 数组输出；OCR 空/低置信 → VLM 兜底（mock）；扫描 PDF 页图兜底 |
| 上传后台归集 | 上传 → 入队 → worker 处理 → 资质生成（mock LLM）；LLM/VLM 未配置 → 跳过不阻断 |
| 重建同步 | 新命中插入 / 未命中置 deleted / 人工删除不复活 / 多 worker 重复无害 |
| 手动上传 | 解析预填（可编辑）、图片文档创建、软删 |
| 多部门 | user 创建/编辑 ≥2 部门；可见性合并；存量单部门兼容 |
| 权限 | admin/vendor/dept_admin 默认可见资质库；user 未分配不可见；成员管理仅 admin/vendor |
| wiki | 类别页生成/更新；write_doc 拒 `_wiki/资质库/`；未授权 agent 不可读 |
| collect_qualifications | 读库/category-domain 过滤/refresh/无权限 note/旧字段兼容 |
| 前端 | 列表/筛选/过期红标/上传弹窗/成员管理；npm run build |
| 回归 | 既有全量用例（208+） |

## 5. 风险与现有业务影响

- **上传链路**：仅加一行入队，不阻塞 → 无感知
- **用户多部门**：能力增加，存量单部门兼容 → 低风险
- **dept_admin 可见部门**：并入资质库（新增可见项，不影响既有部门）→ 低风险
- **collect_qualifications 语义**：实时计算 → 读库；旧字段全保留；未授权空+note → 行为变化但温和，需回归 agent 用例
- **权限逻辑**：无路径特例，仅资质库部门并入 dept_admin 可见集（与共享区同构）→ 低风险
- **write_doc**：新增一条禁止前缀 → 影响面极小

## 6. 明确不做（YAGNI）

- VLM 兜底之外的准确率保障（agentic search 兜底）
- 人工纠错/核对状态机、资质导出、定时任务、类别自定义
- 归集并发加速、批量上传资质

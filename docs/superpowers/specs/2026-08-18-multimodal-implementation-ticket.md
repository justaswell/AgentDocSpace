# 多模态通道与图片 VLM 化实施执行单（reasonix）

> 状态：**改动 1–9 已完成（reasonix R1，2026-08-18 验证）；剩余工作（改动 3 修订 + 改动 10 + 改动 11）见 `2026-08-18-multimodal-implementation-ticket-r2.md`**
> 日期：2026-08-18 ｜ 依据：`2026-08-18-multimodal-channel-design.md`（决策 D1–D10）
> 范围：① URL 通道 + ② MCP 工具化 + ③ 上传即转述（阈值自动 + 手动批量，2026-08-18 修订）+ D9 find_qa 增强 + ④ 管理后台展示 + 改动 8/9/10/11（部门用户拆分分页、服务端安全带、用户编辑+部门删除校验、文档批量操作，2026-08-18 确认）
> 边界：agent 侧渲染不做（要素可触达即可）；PaddleOCR 永不引入

## 改动 1：资源访问通道（D1）

- `src/docspace/services.py` 新增：
  - `asset_url(session, user, doc_id, index, ttl=600) -> str`：`_resolve_doc` 可见性校验 + `document_assets` 存在校验 → `HMAC-SHA256(admin_secret, f"{tenant_id}/{doc_id}/{index}.{ext}:{expiry_ts}")` 签名 URL
  - `verify_asset_token(token, path) -> bool`：时效 + 路径匹配校验
- `src/docspace/main.py`：主应用根路由 `GET /assets/{tenant_id}/{doc_id}/{index}.{ext}`（校验 token → 对象存储读字节 → 按 mime 返回）；**AuthMiddleware 对 `/assets/` 前缀显式放行**（token 自带鉴权，不走 Bearer/JWT）

## 改动 2：MCP 工具化 8→10（D2）

- `src/docspace/mcp_server.py` 新增工具（薄封装 + session_scope，审计由 AuditMiddleware 通用 JSON-RPC 自动留痕）：
  - `get_images(path, refresh=False)` → `extract_images` 包装，返回 `{"path", "images": [{index, page, format, size_bytes, mime, url}]}`
  - `collect_qualifications(refresh=False)` → 包装，返回 `{"qualifications": [{name, institution, categories, summary, sources, images: [url...]}]}`
- `src/docspace/services.py`：`extract_images` / `collect_qualifications` 返回的 `url` 字段由 `None` 改为 `asset_url(...)` 签发（可见性已由调用者校验）

## 改动 3：上传即 VLM 转述——阈值自动 + 手动批量（D3/D4/D5/D7/D8 修订，2026-08-18）

- 自动阈值：单次上传**文件数 ≤10 且图片总数 ≤20** → 全量自动转述（图片文档 + 内嵌图逐张，原链路）；超过 → **跳过 VLM 转述**（文本提取照旧）
- 图片总数预数：图片文档 = 1 张/文件；PDF 用 `pdfimages -list` 计数；docx/pptx/xlsx 用 zipfile 数 media 条目（M8 提取逻辑轻量复用，本地快操作）
- 超过阈值时：图片文档保持 pending；普通文档文本照常 ready，内嵌图**不拼转述段落**（document_assets 提取照旧，转述跳过）——手动解析见改动 11
- `src/docspace/vision.py` 新增 `transcribe_image(doc, data, mime)`：固定转述 prompt（方案 3.3 原文）+ 复用 describe_page 的 httpx 调用骨架 + VisionCache（租户/文档/页=1/prompt hash）
- `src/docspace/pipeline/`：
  - **图片文档**：新增 image handler（`IMAGE_FORMATS`）→ `Extraction`（source_type="vision"，confidence 低值）→ 视图文件 + ReadableView
  - **内嵌图**：ingest 组装视图时——解析文本页（现有）→ 提取内嵌图（复用 M8 `_extract_pdf_images` / `_extract_ooxml_images`）→ 逐张转述 → 段落拼入所属页末尾（方案 3.3 格式，含图片 index/format 标注）
- 降级（D8）：单图转述失败 → 段落标注「转述失败，可用 describe/get_images 查看原图」文档仍 ready；视觉 API 未配置 → 内嵌图段落跳过、纯图文档保持 pending
- `ReadableView.source_type` 新值 `"vision"`：确认无枚举约束；若存在需 `scripts/upgrade` 放宽（m9+ 版本）

## 改动 4：find_qa 增强（D9）

- `src/docspace/qa.py`：每个 match 附加 `images: [url...]`——doc_ids（已过可见性校验）→ 查 document_assets → `asset_url` 签发；无资产 → 空列表

## 改动 5：管理后台展示（D10）

- `src/docspace/admin.py`：`GET /api/admin/docs/{id}/assets`（JWT + `_visible_dept_ids` 过滤）→ 资产清单含 `asset_url` URL
- `web/src/views/Docs.vue`：预览面板——图片格式文档：原图 + 转述文本视图；普通文档：内嵌图缩略图网格（点击放大）
- `web/src/views/QA.vue`：问答对行内展示引用文档图片（doc_ids → assets → 缩略图）

## 改动 6：存量补转述（D6）

- `scripts/transcribe_images.py`（幂等）：扫描 pending 图片格式文档 + 含未转述内嵌图文档（document_assets 有记录但视图无转述段落）→ 逐文档转述 → 重写视图；打印进度与失败列表

## 改动 7：测试（对应方案 T1–T6，26 用例 + 回归）

| 文件 | 组 | 覆盖 |
|---|---|---|
| `tests/test_asset_url.py` | T1 | 签发/访问 200；过期 403；篡改 403；不可见部门签发拒绝 |
| `tests/test_mcp_images.py` | T2 | get_images 清单含可用 url（GET 200）；collect_qualifications 含 url；越权 PermissionError；refresh 重建；审计留痕 |
| `tests/test_transcribe.py` | T3 | 上传 png → read 转述文本（mock VLM）；source_type=vision；VisionCache 命中；视觉未配置 → pending；search 命中转述文本；PDF 内嵌图 → read(该页) 含转述段落 + search 命中图内文字；单图失败段落标注、文档 ready；内嵌图文档视觉未配置段落跳过 |
| `tests/test_transcribe_images.py` | T4 | 幂等（只补未转述）；失败列表打印 |
| `tests/test_find_qa_images.py` | T5 | match 附带 url（GET 200）；无资产空列表；越权沿用 |
| `tests/test_admin_assets.py` | T6 | 可见 200 / 越权 403；Q&A 页渲染数据正确 |
| `tests/test_admin_pagination.py` | T7 | departments/users 分页（total 正确）；收窄 + 分页共存（dept_admin 不可见用户不计入 total）；不传参数全量兼容旧调用 |
| `tests/test_limits.py` | T8 | 5000 行文档不传 limit → 1000 行 + truncated + note + total_lines=5000 + next_offset=1000；显式 limit=5000 同样截断；search 200 命中 → 50 条 + total=200 + note；体积兜底（mock 超长行截断）；正常调用零影响（回归全绿） |
| `tests/test_user_edit.py` | T9 | patch_user 改名成功 / 重名 409；改部门（UserDepartment 差异更新）；dept_admin 指定不可见部门 403；普通用户 0/2 个部门 400；共享区指定 400；删部门有用户 409 / 无用户成功；删除后用户列表无孤儿 id |
| `tests/test_doc_batch.py` | T10 | batch-delete 多文档全生命周期清理；部分失败返回 deleted/failed；越权 403；clear 部门数量正确 / 空部门 deleted=0 / 越权 403；审计留痕 |
| `tests/test_transcribe_threshold.py` | T11 | 阈值内自动转述（mock VLM 调用计数 = 图片数）；超阈值降级（图片文档 pending、普通文档 ready 无转述段落、资产已提取）；手动解析 processing → ready；幂等不重复调用；无资产文档跳过提示；轮询数据正确 |

## 改动 8：部门管理 / 用户管理拆分 + 分页（用户口头需求，2026-08-18 确认）

- `web/src/router/index.js`：新增 `/departments` → Departments.vue（标题「部门管理」）；`/users` 标题改「用户管理」；侧边菜单自动挂载
- `web/src/views/Departments.vue`（新建）：从 Users.vue 拆出部门卡片——列表/新建/删除
- `web/src/views/Users.vue`：移除部门卡片，仅保留用户管理
- 两个页面分页统一为 Audit.vue 模式：`page-sizes=[10, 15, 20]` 默认 15，`layout="total, sizes, prev, pager, next"`，size/current 变化重新加载
- `src/docspace/admin.py`：`/departments`、`/users` 加可选 `page`/`page_size`（**不传 = 全量返回**，兼容旧调用——部门下拉/Docs/WIKI 不受影响）；传参返回 `{"total", "items"}`
- **dept_admin 收窄先于分页**：先内存过滤可见性再分页切片（不破坏 D9 权限）

## 改动 9：服务端上下文安全带（MCP 工具单次返回上限，2026-08-18 用户确认）

> 背景：上下文溢出（5.4M > 1M token）根因 = 本地 Claude Code 工具（Read/Grep/Bash）自带截断，自定义 MCP 工具未移植同等保护——read 不传 limit 读全文（services.py read_doc 无上限）、search 命中不封顶。

- `src/docspace/config.py` 新增（`DOCSPACE_` 前缀可配，默认即安全值）：
  - `max_read_lines = 1000`：read 单次硬上限（**显式传大 limit 同样受约束**，统一安全带）
  - `max_search_results = 50`：search 命中硬上限
  - `max_return_bytes = 524288`：返回体积兜底（mcp_server 返回前检查，超长字段截断，防超长单行/异常大页）
- `src/docspace/services.py` read_doc 截断：超限返回前 1000 行 + `truncated: true` + `note`（「内容较长（共 N 行），已截断前 1000 行，请用 offset/limit 分段读取」）+ `total_lines` + **`next_offset`**（服务端算好的下一次读取起点 = 本次实际返回行数 + 1，agent 循环 `read(path, offset=next_offset)` 即可，免自算）
- search 截断：命中超限保留前 50 条（按路径排序）+ `total` + note（「命中过多（共 N 条），已返回前 50 条，请缩小关键词或加 dept/path 限定」）
- `src/docspace/mcp_server.py`：返回前统一体积检查
- 语义对齐 M8 `truncated`/`note` 先例；`list` 不限制（单层目录天然安全）
- **边界**：服务端管单次上限，不管会话累积（客户端靠 /compact + 使用纪律）——安全带是拦失控的底线，不是全部解药

## 改动 10：用户编辑 + 部门删除校验（2026-08-18 确认，方案 `2026-08-18-admin-batch-edit-design.md`）

- `src/docspace/admin.py`：
  - `delete_department` 新增 UserDepartment 检查 → 409「部门下还有 N 个用户，请先重新指派或删除用户」；文档检查文案带上数量（「部门下还有 N 篇文档」）
  - `patch_user` 扩展 `username` / `department_ids`：改名重名 409；部门校验复用 create_user（dept_admin 不可指定不可见部门 403、普通用户恰 1 个部门 400、共享区不可指定 400、超管不接收/不存储 UserDepartment）；`UserDepartment` 先删后插差异更新；role 权限沿用（仅超管/厂商可改角色）
- `web/src/views/Users.vue`：操作列加「编辑」按钮 → 弹窗复用新建（姓名 + 角色三态 + 部门三态），提交 PATCH；编辑超管部门控件只读「全部部门」；**新建/编辑弹窗打开时重拉 `/departments`**（不依赖页面挂载时机，新增部门后立刻可选）
- **依赖约束**：409 检查与编辑功能同批上线——只有 409 没有编辑时，部门下用户「删不掉也移不走」

## 改动 11：文档批量操作（2026-08-18 确认，同方案）

- 单文件上传：Docs.vue 加普通 `<input type="file" multiple>` +「选择文件」按钮（与「选择文件夹」并排），走现有 pendingFiles/uploadBatch 流程（path = 文件名），零后端改动
- 多选删除：el-tree 加 `show-checkbox`（仅叶子勾选）→「批量删除（N）」按钮 + popconfirm → `POST /api/admin/docs/batch-delete` `{doc_ids}`：逐条复用单删全生命周期（对象存储 + 视图文件 + ReadableView + DocumentAsset + VisionCache + 审计），单条失败 try/except 不阻断，返回 `{"deleted": N, "failed": M}`
- 一键清空：「清空部门」按钮（当前筛选部门，未选部门时禁用）→ ElMessageBox 二次确认（部门名 + 文档数）→ `POST /api/admin/departments/{dep_id}/docs/clear`：可见性校验（`_visible_dept_ids`，越权 403）→ 批量删 → 返回 `{"deleted": N}`（空部门返回 deleted=0）
- 手动解析：行内「解析」按钮（status=pending 且为图片格式或含资产时显示）+ 多选「解析图片（N）」→ `POST /api/admin/docs/transcribe` `{doc_ids}`：可见性校验 → 无资产且无内嵌图文档跳过（返回提示，不报错）→ 其余置 `processing` → 后台线程逐文档转述（复用 scripts/transcribe_images 核心：转述 → 重写视图 → ready/failed）；幂等（VisionCache + 只转未转述）；`Document.status` 新值 `processing`（String(20) 无枚举约束，免 upgrade）
- 前端：检测到 processing 行时 3s 轮询 load()，全部非 processing 停止；processing 期间解析按钮禁用

## 验收标准

| # | 检查 | 通过标准 |
|---|---|---|
| V1 | 通道 | `/assets/` 签名 URL 可访问、过期/篡改拒绝；`/assets/` 不被中间件拦截（无 Bearer 也通，token 校验兜底） |
| V2 | 工具 | 工具列表 10 个；get_images / collect_qualifications 返回含可用 URL；越权拒绝 |
| V3 | 转述 | 上传 png 立即转述（read 有内容、search 可搜图内文字）；PDF 内嵌图转述段落进所属页；失败降级不阻断 |
| V4 | find_qa | 命中问答对返回附带图片 URL |
| V5 | 后台 | 文档页图片预览 + Q&A 页图片渲染可用；越权 403 |
| V6 | 回归 | `python -m pytest` 全量通过（当前 152 + 新增 ≈ 185）；`cd web && npm run build` 通过 |
| V7 | 拆分分页 | 侧边栏「部门管理」「用户管理」两个独立页面；每页 15 条可选 10/15/20；部门下拉等旧调用不受影响（不传分页参数仍全量）；dept_admin 收窄正确 |
| V8 | 安全带 | read 超限 → 1000 行 + truncated + note + total_lines + next_offset；显式大 limit 同样截断；search 超限 → 50 条 + total + note；体积兜底生效；既有 152 用例零影响 |
| V9 | 用户编辑 | 部门新增/删除后用户可编辑重新指派；删部门 409 带数量；无孤儿关联；编辑超管部门控件只读 |
| V10 | 批量 | 单文件上传可用；勾选批量删除；清空仅当前部门 + 强确认；dept_admin 越权 403 |
| V11 | 解析策略 | 大批量上传不自动转述；行内/多选解析 → processing → ready 轮询可见；幂等；无资产文档跳过提示 |
| V12 | 回归 | pytest 全量通过（约 152 + T1–T11 ≈ 215）+ 前端构建通过 |

## 完成后

- README「待优化项」删除第 2 条（多模态回答已完成），「M8 冒烟验证记录」补一段：多模态通道冒烟（URL 签名/工具/转述/后台预览）
- README M9 记录补一句：部门与用户拆分为两个独立页面（部门管理/用户管理），分页 10/15/20 默认 15
- README 管理后台说明补一句：用户可编辑（改名/改角色/重新指派部门）；文档管理支持单文件上传、多选删除、一键清空、手动 VLM 解析（阈值自动 + 手动批量）
- memory `pending-optimizations.md` 第 2 条标记完成

## 坑位记录（实施时验证）

- `/assets/` 放行面只限该前缀（防中间件绕过面扩大）
- 内嵌图转述在 ingest 同步链路内：单图失败 try/except 包裹，不阻断文本页写入
- 上传耗时：内嵌图全量转述为分钟级（顺序执行），接受；并发留后续
- 测试 mock VLM：monkeypatch `vision.transcribe_image`（或 httpx）返回固定转述文本
- 视觉未配置时全链路降级行为必须在测试覆盖（CI 无 API key）
- dept_admin 用户列表收窄是内存过滤：分页切片必须在过滤后（先过滤再分页），避免分页越过可见性边界
- `next_offset` 仅在 truncated 时返回（完整读取时省略）；offset/limit 组合下由服务端计算（start + 实际返回行数），不依赖 agent 心算
- 手动解析线程：每线程独立 session（session_scope）；测试环境 sqlite 并发写锁 → 测试直接同步调用底层转述函数，不测线程本身
- 转述重写视图是「后补段落」场景：段落拼入所属页末尾（对齐多模态方案 D7），视图行号架构不动
- 批量删除循环单条失败不阻断整体（deleted/failed 分开返回）；清空确认文案带部门名 + 数量防误删

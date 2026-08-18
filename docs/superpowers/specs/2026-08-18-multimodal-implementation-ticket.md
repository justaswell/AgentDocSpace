# 多模态通道与图片 VLM 化实施执行单（reasonix）

> 日期：2026-08-18 ｜ 依据：`2026-08-18-multimodal-channel-design.md`（决策 D1–D10）
> 范围：① URL 通道 + ② MCP 工具化 + ③ 上传即转述（图片文档 + 内嵌图全量）+ D9 find_qa 增强 + ④ 管理后台展示 + 改动 8 部门/用户拆分分页（用户口头需求 2026-08-18 确认）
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

## 改动 3：上传即转述（D3/D4/D5/D7/D8）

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

## 改动 8：部门管理 / 用户管理拆分 + 分页（用户口头需求，2026-08-18 确认）

- `web/src/router/index.js`：新增 `/departments` → Departments.vue（标题「部门管理」）；`/users` 标题改「用户管理」；侧边菜单自动挂载
- `web/src/views/Departments.vue`（新建）：从 Users.vue 拆出部门卡片——列表/新建/删除
- `web/src/views/Users.vue`：移除部门卡片，仅保留用户管理
- 两个页面分页统一为 Audit.vue 模式：`page-sizes=[10, 15, 20]` 默认 15，`layout="total, sizes, prev, pager, next"`，size/current 变化重新加载
- `src/docspace/admin.py`：`/departments`、`/users` 加可选 `page`/`page_size`（**不传 = 全量返回**，兼容旧调用——部门下拉/Docs/WIKI 不受影响）；传参返回 `{"total", "items"}`
- **dept_admin 收窄先于分页**：先内存过滤可见性再分页切片（不破坏 D9 权限）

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

## 完成后

- README「待优化项」删除第 2 条（多模态回答已完成），「M8 冒烟验证记录」补一段：多模态通道冒烟（URL 签名/工具/转述/后台预览）
- README M9 记录补一句：部门与用户拆分为两个独立页面（部门管理/用户管理），分页 10/15/20 默认 15
- memory `pending-optimizations.md` 第 2 条标记完成

## 坑位记录（实施时验证）

- `/assets/` 放行面只限该前缀（防中间件绕过面扩大）
- 内嵌图转述在 ingest 同步链路内：单图失败 try/except 包裹，不阻断文本页写入
- 上传耗时：内嵌图全量转述为分钟级（顺序执行），接受；并发留后续
- 测试 mock VLM：monkeypatch `vision.transcribe_image`（或 httpx）返回固定转述文本
- 视觉未配置时全链路降级行为必须在测试覆盖（CI 无 API key）
- dept_admin 用户列表收窄是内存过滤：分页切片必须在过滤后（先过滤再分页），避免分页越过可见性边界

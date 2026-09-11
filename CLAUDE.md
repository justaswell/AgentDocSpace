---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: 'c521ce36-3dc3-49b7-8671-7a3e545694e7'
  PropagateID: 'c521ce36-3dc3-49b7-8671-7a3e545694e7'
  ReservedCode1: '17af8d01-7ebd-477e-83c2-e5c2de93d49a'
  ReservedCode2: '17af8d01-7ebd-477e-83c2-e5c2de93d49a'
---

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

面向 agent 的云端文档空间：多租户文档仓库 + MCP 服务（10 个工具）+ 管理后台。后端 Python（FastAPI + SQLAlchemy + MySQL + MinIO），前端 `web/`（Vite + Vue3 + Element Plus）。**项目语言为中文**：README、注释、报错文案均保持中文。

## 常用命令

```bash
# 基础设施（MySQL + MinIO；本机无 Docker 时也可用已有 MySQL/MinIO，见 .env）
docker compose up -d

# 建表 + 演示数据（打印 API key，明文只显示一次）
python -m scripts.init_db

# 启动 MCP 服务（包未安装，需 PYTHONPATH=src；scripts/* 内部已自行加 src 到 sys.path）
PYTHONPATH=src uvicorn docspace.main:app --port 54930

# 上传演示文档
python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md

# 备份 / 恢复 / 升级（升级幂等：建新表/补列/schema_versions 记录版本）
python -m scripts.backup
python -m scripts.restore --backup <备份目录> --apply   # 默认只打印命令不执行
python -m scripts.upgrade

# 测试（无需 MySQL/MinIO：conftest 强制本地存储，各测试模块自行 sqlite init_engine）
python -m pytest
python -m pytest tests/test_mcp_tools.py -k search   # 单个测试
```

前端：`cd web && npm run dev`（54931 端口，`/api` 代理到后端 54930）；`npm run build` 产物 `web/dist` 由交付镜像 nginx 托管。端口标准 54930 段：本机开发后端 54930 / 前端 54931，Docker 对外默认 `DOCSPACE_PORT=54930`（只暴露 MCP + /assets），管理后台拆到 `DOCSPACE_ADMIN_PORT`（默认 `127.0.0.1:54932` → 容器 8081，nginx 双 server，勿把 /api 放回 MCP 端口）。统一启动用 `bash scripts/dev_start.sh`。

系统依赖（M2/M3 引入，需 apt 安装）：`ripgrep`（search 用）、`poppler-utils`（pdftoppm 渲染 PDF 页给 describe）、LibreOffice（老格式 doc/ppt/xls 转换）。

## 稳定版本与回滚（勿删）

**当前稳定基线：tag `stable-2026-09-11` = commit `5cfede5`（2026-09-11，schema `m18`）。** 后续开发若改崩，按 `docs/稳定版本记录.md` 还原：

```bash
python -m scripts.backup                  # 先备份数据库/MinIO/.env（回滚不可逆）
git reset --hard stable-2026-09-11        # 代码回到稳定版（不动 .env/.views/等被忽略文件）
```

注意：`scripts/upgrade.py` 只有上行迁移（无回退），库升级后无法随代码一起回退，只能靠备份恢复——动手前先备份。每确认一版稳定后打新 tag `stable-YYYY-MM-DD` 并同步更新 `docs/稳定版本记录.md` 与本小节。

## 架构

### 请求链路与中间件顺序（main.py）
FastAPI 根应用挂两路：`/api/admin/*`（管理后台 JWT 认证）与 MCP 子应用 `app.mount("/", ...)`（收到完整 `/mcp` 路径）。中间件顺序**不可调换**：

```python
mcp_app = AuthMiddleware(AuditMiddleware(_raw_mcp_app))
```

Auth 在外：校验 `Authorization: Bearer <API key>`，把 UserContext 写入 `current_user` ContextVar，`/api/` 路径直接放行（走独立 JWT）。Audit 在内：审计代码读取 `current_user`——若 Audit 在外层，Auth 处理完已 reset，审计拿不到用户。lifespan 需手动进入 MCP 子应用的 `router.lifespan_context`（session manager 依赖 run() 初始化）；测试用 httpx ASGITransport 不自动跑 lifespan，同样要手动进入。

### 多租户与权限（models.py / auth.py / services.py）
- `Tenant → Department(is_shared) → Document`；`User`（role: vendor|admin|dept_admin|user）+ `UserDepartment` 多对多。
- vendor 的 `tenant_id` 为 NULL = 跨租户；**权限由 `settings.vendor_full_access`（env `DOCSPACE_VENDOR_FULL_ACCESS`，默认 false）控制**：false=受限代管（仅 `/vendor/tenants` 开通企业+初始超管、`/vendor/tenants/{id}/departments|docs` 只读目录元数据；`/vendor/enter` 403；`resolve_api_key` 对 vendor 返回 None——**厂商不提供 MCP key**）；true=旧全权行为（可 enter 签发 vendor_admin token 全权代管、厂商 MCP key 可用）。admin = 本租户全部部门（超管，不依赖 UserDepartment）；dept_admin = UserDepartment 指定部门 + 共享区；user = 所属部门 + 共享区（is_shared 部门）。
- M9 逻辑删除：`users.is_deleted`（与 status 停用正交）；已删账号 = 释放用户名（`{username}__deleted_{id}`）+ 吊销 key + 登录/`resolve_api_key`/列表全部过滤。**`resolve_api_key` 检查 status==active 且未删除**（停用/删除统一断 MCP）。
- 管理后台登录仅限 admin / dept_admin / vendor（普通 user 403）；后台可见部门按角色收窄（admin/vendor_admin 全量，dept_admin 指定部门 + 共享区——docs 列表/上传/部门下拉/用户列表全链路）。
- 所有 MCP 工具经 services 层 `_resolve_doc`/`_visible_departments` 做 路径 → 部门 → 可见性 校验，越权抛 PermissionError。**业务逻辑集中在 services.py**，mcp_server.py 的工具函数只是薄封装 + session_scope。

### 存储双轨（storage.py / services.py）
- 原始文件 → 对象存储：每租户独立 bucket `docspace-t{n}`（MinIO；`use_local_storage` 时落到本地目录）。
- 可读视图 → 实例本地卷文本文件 `{views_dir}/doc-{doc_id}.md`，页面行范围登记在 ReadableView 表。read 按 page（行范围）或 offset/limit（行）读取；search 直接 rg 扫这些文件。
- 视图文件行号 == 内容行号（0-based，页间连续写入）；rg 行号 1-based，反查须转 0-based。

### 归一化管线（pipeline/）
`extract(fmt, data)` 按格式分发：txt/md 原生直通；pdf/docx/pptx/xlsx 直接解析；doc/ppt/xls 经 LibreOffice 无头转换（必须显式 `-env:UserInstallation=<可写目录>`，否则 HOME 只读时失败）后走同源解析器。产出 Page 列表 → 写入视图文件 + ReadableView（source_type: native_text|extracted，confidence）。解析失败 → 文档保持 pending/failed，原文件保留。

### 图片提取与资质归集（services.py extract_images / collect_qualifications，M8）
- `extract_images(session, user, path)`：原图提取（非 OCR）。图片文档直取原文件；PDF 用 `pdfimages -j -png`（JPEG 字节无损，`-list` 关联页码）；docx/pptx/xlsx 用 `zipfile` 解包 media（自然排序）；doc/ppt/xls 经 LibreOffice 转换后同源解包。提取物存对象存储 `assets/{doc_id}/{index:04d}.{ext}`，元数据登记 `document_assets` 表（upgrade 版本 m8，幂等建表）。单文档上限 100 张 / 50MB，超限截断标注；重复调用重建（文档更新后资产自动同步）；`url` 字段为多模态回答预留（阶段 B，返回 None）。
- `collect_qualifications(...)`：可见部门文档 → 提取图片 → 逐张视觉判断（vision.judge_qualification，固定 prompt 复用 VisionCache）→ 结构化资质清单；同名称+机构跨文档合并去重（sources 记全部来源）；视觉未配置/判断失败跳过并 note。**清单关键信息来自视觉提炼非原文，须回读原文核实（P5 谨慎规则），清单标注来源文档路径供复核**。

### MCP 服务（mcp_server.py）
FastMCP 来自 `mcp>=1.2,<2`（**2.x 移除了 FastMCP，勿升级**），`json_response=True` + `stateless_http=True`（无状态模式：每次请求独立 transport，不追踪 session ID，服务端重启后客户端无需重新 initialize）。10 个工具：list/stat/read/search/describe/find_qa/record_qa/write_doc/get_images/collect_qualifications，全部同步函数。write_doc 是知识库写回专用通道（仅允许 `_wiki/` 前缀路径，原始 md/txt 不可覆盖；新建/覆盖同 path 时 doc_id 不变，服务层带 ok/denied/failed 审计）。describe 走云端视觉 API（OpenAI 兼容端点，`qwen-vl-max`，配置为空则降级提示），PDF 页用 pdftoppm 渲染，结果按 (租户, 文档, 页, prompt hash) 缓存 VisionCache；search 结果有内存缓存 search_cache（按租户/query/regex/可见部门）。

### 管理后台（admin.py / admin_auth.py / audit.py）
- 独立 JWT（HS256，12h，`DOCSPACE_ADMIN_SECRET` 签名）+ argon2 密码哈希（users.password_hash）。API key 仅存哈希（security.hash_api_key），生成时明文只返回一次。
- vendor 需先「进入客户实例」才可访问客户 API，否则 403（**仅全权模式 vendor_full_access=true**；默认受限代管下 enter 403，厂商走 `/vendor/tenants` 开通企业与 `/vendor/tenants/{id}/departments|docs` 只读目录，且不可访问 `/settings*`）。
- AuditMiddleware 解析 JSON-RPC body 记录 tools/call 到 audit_logs，内存计数（约 30s 粒度）flush 到 usage_samples。

### 配置与数据库（config.py / db.py）
- 全部 `DOCSPACE_` 前缀环境变量（.env），默认值对应 docker compose 的 MySQL/MinIO。
- db.py 模块级单例 engine/sessionmaker；测试用 `init_engine(f"sqlite:///...")` 覆盖。
- **`Base.metadata.create_all` 幂等但不会 ALTER 存量表**——建新表/补列一律走 `scripts/upgrade`（幂等，schema_versions 记版本），改完跑 `python -m pytest` 验证。

## 交付（deploy/）
`deploy/` 为 Docker 交付包：多阶段 Dockerfile（node 构建前端 → python 后端 + nginx）、compose（docspace 依赖 MySQL/MinIO 健康检查）、entrypoint（等 MySQL → scripts.upgrade → uvicorn + nginx）。生产 `.env.example` 强密码必填。`deploy/agent/` 为 agent 接入包（MCP 配置模板 + 使用指令模板）。

## 坑位记录（来自冒烟验证，勿踩）
- 备份只备 `docspace-t*` 租户桶（本机 ragflow 等其他 MinIO 桶不得误备）；备份默认携带 .env。
- mcp 1.29 streamable-HTTP session manager 每实例只能 run() 一次 → 测试须共享 lifespan；Host 头校验需带端口。已启用 `stateless_http=True`：每次请求独立 transport，不追踪 session ID，服务端重启后客户端无需重新 initialize（解决了旧 session ID 导致 404 "Session not found" 的问题）。
- rg 单文件输出无文件名前缀，须 `--with-filename`；rg 行号为 1-based。
- 视觉理解模型 ≠ 图像生成模型：describe 用 `qwen-vl-max` 系，不是 jarvis 的 `OPENAI_IMAGE_MODEL`。
- **models.py 改完必须立即跑 `python -m scripts.upgrade` 同步数据库 schema**，否则 ORM 查询新列直接 500。此错误已反复发生（至少 3 次），务必作为改完模型后的自动下一步，不可遗漏。

> AI生成
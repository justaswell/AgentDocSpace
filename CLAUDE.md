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

# 建表 + 演示数据（打印已加密保存的 API key，可在管理后台再次查看）
python -m scripts.init_db

# 启动 MCP 服务（包未安装，需 PYTHONPATH=src；scripts/* 内部已自行加 src 到 sys.path）
PYTHONPATH=src uvicorn docspace.main:app --port 54930

# 上传演示文档
python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md

# 备份 / 恢复 / 升级（升级幂等：建新表/补列/schema_versions 记录版本）
python -m scripts.backup
python -m scripts.restore --backup <备份目录> --apply   # 默认只打印命令不执行
python -m scripts.upgrade

# 测试：先读桌面环境配置，仅使用授权远端 MySQL/MinIO；默认 integration_tests
PYTHONPATH=src:. python -m pytest -q
python scripts/check_quality.py
python -m mypy
```

前端：`cd web && npm run dev`（54931 端口，`/api` 代理到后端 54930）；`npm run build` 产物 `web/dist` 由交付镜像 nginx 托管。端口标准 54930 段：本机开发后端 54930 / 前端 54931，Docker 对外默认 `DOCSPACE_PORT=54930`（只暴露 MCP + /assets），管理后台拆到 `DOCSPACE_ADMIN_PORT`（默认 `127.0.0.1:54932` → 容器 8081，nginx 双 server，勿把 /api 放回 MCP 端口）。统一启动用 `bash scripts/dev_start.sh`。

系统依赖（M2/M3 引入，需 apt 安装）：`ripgrep`（search 用）、`poppler-utils`（pdftoppm 渲染 PDF 页给 describe）、LibreOffice（老格式 doc/ppt/xls 转换 + emf/wmf 转位图）、`libcairo2`（可选：svg 原尺寸转 PNG 的 cairosvg 后端，缺失自动退回 LibreOffice）。

存量矢量资产迁移：`python -m scripts.rasterize_assets --dry-run`（先看清单）→ `python -m scripts.rasterize_assets`（执行）。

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
**格式清单唯一出处 `src/docspace/formats.py`**（历史上散在 6 处并已实际漂移：`.tif` 一处认一处不认 → 上传后永远 pending）。`extract(fmt, data)` 按格式分发：txt/md 原生直通（不进管线）；pdf/docx/pptx/xlsx 直接解析；doc/ppt/xls 经 LibreOffice 无头转换（必须显式 `-env:UserInstallation=<可写目录>`，否则 HOME 只读时失败）后走同源解析器；位图 + svg 走图片链路（`pipeline/image.py`，svg 先转位图再 OCR）。产出 Page 列表 → 写入视图文件 + ReadableView（source_type: native_text|extracted|ocr|vision，confidence）。解析失败 → 文档保持 pending/failed，原文件保留。

**上传校验**：`services.ingest_document` 入口按 `formats.UPLOADABLE` 白名单拒绝不支持的格式（抛 ValueError，**不落库、不写对象存储**，由上传接口转成该文件的 error 条目）；体积上限 `settings.max_upload_mb`（env `DOCSPACE_MAX_UPLOAD_MB`，默认 50MB，超限该文件返回 error）。

### 矢量图 → 位图（pipeline/vector.py，安全关键）
- 背景：svg 是文本式矢量图，浏览器会当**网页**执行其脚本；`/assets/` 前缀免登录（只靠 HMAC token），一旦被直接在浏览器打开即同源执行，可读走 `localStorage.docspace_token`（后台 JWT）→ 账号接管。
- 策略：**原始文档字节一个不改**（对象存储里原样保留、可下载），但"给浏览器看 / 给模型识别"的那一份统一转 PNG。收敛点是 `services._rasterize_asset`，被 `_register_assets` 与 `extract_images` 共用（7+ 个调用点自动覆盖）。
- 尺寸：按 SVG 声明尺寸（width/height，pt/mm/cm/in 换算）→ viewBox → 兜底 1024×1024；**不缩放**（保清晰度）。声明尺寸 ≤0 或单边 >10000px 视为坏图丢弃。
- 后端：svg 优先 cairosvg（可精确指定输出像素尺寸，需系统库 libcairo2），回落 LibreOffice；emf/wmf 只能 LibreOffice。**转换失败即丢弃**（内嵌图丢该张并记日志；上传的矢量文档判 failed，原文件仍可下载）。
- 输入净化：剥离 `<!DOCTYPE>`（Illustrator/Inkscape 导出普遍带 PUBLIC DTD，直接拒绝会误杀正常文件），含 `<!ENTITY` 直接判坏图（防实体炸弹）。
- 兜底：`/assets/` 只服务 `formats.SERVABLE`（位图）+ `X-Content-Type-Options: nosniff`；后台下载始终 `Content-Disposition: attachment`。存量矢量资产用 `python -m scripts.rasterize_assets [--dry-run]` 迁移。

### 图片提取与资质归集（services.py extract_images / collect_qualifications，M8）
- `extract_images(session, user, path)`：原图提取（非 OCR）。图片文档直取原文件；PDF 用 `pdfimages -j -png`（JPEG 字节无损，`-list` 关联页码）；docx/pptx/xlsx 用 `zipfile` 解包 media（自然排序）；doc/ppt/xls 经 LibreOffice 转换后同源解包。提取物存对象存储 `assets/{doc_id}/{index:04d}.{ext}`，元数据登记 `document_assets` 表（upgrade 版本 m8，幂等建表）。单文档上限 100 张 / 50MB，超限截断标注；重复调用重建（文档更新后资产自动同步）；`url` 字段为多模态回答预留（阶段 B，返回 None）。
- `collect_qualifications(...)`：可见部门文档 → 提取图片 → 逐张视觉判断（vision.judge_qualification，固定 prompt 复用 VisionCache）→ 结构化资质清单；同名称+机构跨文档合并去重（sources 记全部来源）；视觉未配置/判断失败跳过并 note。**清单关键信息来自视觉提炼非原文，须回读原文核实（P5 谨慎规则），清单标注来源文档路径供复核**。

### MCP 服务（mcp_server.py）
FastMCP 来自 `mcp>=1.2,<2`（**2.x 移除了 FastMCP，勿升级**），`json_response=True` + `stateless_http=True`（无状态模式：每次请求独立 transport，不追踪 session ID，服务端重启后客户端无需重新 initialize）。10 个工具：list/stat/read/search/describe/find_qa/record_qa/write_doc/get_images/collect_qualifications，全部同步函数。write_doc 是知识库写回专用通道（仅允许 `_wiki/` 前缀路径，原始 md/txt 不可覆盖；新建/覆盖同 path 时 doc_id 不变，服务层带 ok/denied/failed 审计）。describe 走云端视觉 API（OpenAI 兼容端点，`qwen-vl-max`，配置为空则降级提示），PDF 页用 pdftoppm 渲染，结果按 (租户, 文档, 页, prompt hash) 缓存 VisionCache；search 结果有内存缓存 search_cache（按租户/query/regex/可见部门）。

### 管理后台（admin.py / admin_auth.py / audit.py）
- 独立 JWT（HS256，12h，`DOCSPACE_ADMIN_SECRET` 签名）+ argon2 密码哈希（users.password_hash）。API key 通过 credentials 服务做 Fernet 认证加密保存，users.api_key_hash 保留为认证索引；主密钥由 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY 注入。普通用户独立端口应用 account_app 使用数据库会话，只提供注册/状态/个人 MCP JSON；超管审核入口 registration_admin，业务在 account_service。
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
- **云端部署保留单 worker**：`deploy/entrypoint.sh` 固定 `--workers 1`。将来多副本部署时只在一个副本设 `DOCSPACE_BACKGROUND_JOBS=true` 运行全局 QA 定时清理，其余 false；每进程的用量落库、配置重载与归集心跳不受此开关影响。归集互斥使用数据库行锁与心跳租约，不能仅靠进程数保证。
- **归集任务卡死（云端专有）**：归集跑在 web 进程的 daemon 线程里，服务退出会留下 running 行。`_recollect_worker_guarded` 每 15 秒独立更新 UTC 心跳（复用 `updated_at`）；`recover_stale_tasks()` 只将超过 5 分钟无心跳的手动任务置 failed，避免副本启动误伤其他副本。启动、进度轮询和再次占位都会回收过期任务；`_claim_recollect_task` 用租户行与任务行 FOR UPDATE 保证 MySQL 当前读互斥。`DOCSPACE_BACKGROUND_JOBS` 仅控制全局 QA 定时清理，用量落库、配置同步与归集心跳在所有进程运行。
- **容器时区**：`python:3.13-slim` 默认 UTC，会让资质 `valid_until` 判定（`admin.py` 的 `expired` 字段）与日志时间比本地少 8 小时（每天 00:00-08:00 到期的证书被判未过期）。Dockerfile 装 `tzdata` 并设 `TZ=Asia/Shanghai`，compose 可用 `TZ` 覆盖。

> AI生成

## m21 账户与开发规范

超管只直接创建部门管理员，普通用户统一申请审核；部门管理员可审核明确授权部门的申请，不能继承共享区阅读权限作为审核权。禁止任意切换账户类型，现有账户保留。管理员密码和普通用户密码属于独立登录业务，后台密码接口拒绝普通用户。后台密码修改递增登录版本，脚本同步密钥保持稳定并可解密查看。业务采用显式服务依赖，不使用全局 ORM 事件生成密钥。应用启动只读配置，配置文件更新仅在升级命令中执行。具体检查和验收要求见 `docs/development-standards.md`。

> AI生成

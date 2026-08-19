# AgentDocSpace 云端文档空间

面向 agent 工具的云端文档空间：文档在云端，agent 通过 MCP 用类 shell 方式（list/read/search）按需读取，管理后台（Vue3）负责人员、文档与审计。

**特性**：
- 多租户文档仓库：部门隔离 + 共享区；管理员 / 部门管理员 / 普通用户三级角色（用户可逻辑删除）
- 归一化管线：11 种格式（txt/md/pdf/docx/pptx/xlsx/doc/ppt/xls/图片）→ 统一可读视图
- MCP 服务：8 个工具（类 shell 读取 + 全文搜索 + 视觉理解 + 问答对 + 知识库写回）
- llmwiki 知识库：`write_doc` 写回通道 + 适配版 skill 包 + WIKI 弹窗向导
- 管理后台：文档树、用户/密钥、审计留痕、用量统计、备份恢复升级
- Docker Compose 一键私有化交付

---

## 一、使用指南

### 1.1 角色与权限

| 角色 | 权限 |
|---|---|
| admin（超管） | 租户内全部部门；可登录管理后台 |
| dept_admin（部门管理员） | 指定部门（可多个）+ 共享区；可登录管理后台，可见范围全链路收窄 |
| user（普通用户） | 所属唯一部门 + 共享区；**不可登录后台**（登录返回 403，走 MCP） |
| vendor（厂商） | 跨租户；需先「进入客户实例」才能访问客户 API |

- 共享区（is_shared 部门）对所有用户自动可见
- 停用/删除用户：立即吊销 API key、断开 MCP 通道；逻辑删除后用户名可重建

### 1.2 管理后台

地址：开发模式 `http://localhost:5173`，交付部署 `http://<服务器>:<DOCSPACE_PORT>`。

| 页面 | 功能 |
|---|---|
| 工作台 | 统计卡：文档/部门/用户/存储用量 |
| 文档 | 树形目录（部门 → 目录 → _wiki → 文档）、模糊搜索、上传（单文件/文件夹批量）、下载源文件、可导出标记、批量删除/一键清空部门/手动解析图片（R2） |
| 用户 | 新建/编辑/删除用户 + 密钥管理（API key 明文只显示一次）、角色三态部门控件 |
| Q&A | 问答对库与命中统计 |
| 审计 | MCP 调用与后台操作留痕，按操作筛选 |
| 用量 | 调用计数 + 带宽采样 + 按部门存储柱状 |
| 厂商 | 客户实例列表、进入实例切换 token |

### 1.3 agent 接入（MCP）

MCP 端点：`http://localhost:8000/mcp`（开发）或 `http://<服务器>:<DOCSPACE_PORT>/mcp`（交付）。agent 侧配置：

```json
{
  "mcpServers": {
    "docspace": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer <用户API-Key>" }
    }
  }
}
```

API key 在管理后台「用户」页生成（或 `scripts.init_db` 打印演示 key），明文只显示一次。

**8 个工具**：

| 工具 | 用途 |
|---|---|
| `list` | 列出目录/文档树（按当前用户可见范围过滤） |
| `stat` | 文档元信息（format/size/pages/source_type/confidence） |
| `read` | 按页（行范围）或 offset/limit 读取内容 |
| `search` | rg 全文搜索（关键词/正则，带页码） |
| `describe` | 视觉理解：PDF 页/图片，云端视觉 API（可配置，带缓存） |
| `find_qa` / `record_qa` | 问答对沉淀与词法命中（引用的文档须全部可见，权限继承） |
| `write_doc` | **知识库写回专用**：仅允许 `_wiki/` 前缀路径，部门原始文档物理不可覆盖 |

权限模型：所有工具经服务层做 路径 → 部门 → 可见性 校验，越权抛错；vendor 全租户可见，其余角色按部门收窄。

### 1.4 llmwiki 知识库（写回工作流）

1. 管理后台「文档」页 → 进入某部门 → 点《WIKI》弹窗
2. 填写主题、分类框架、提炼要求 → 生成提示词 → 复制或下载（附带适配版 skill 包 `docspace-llmwiki-skill.zip`）
3. 在本地 agent（Claude Code 等，已连接 docspace MCP）中运行该提示词
4. agent 检查现状：知识库不存在 → 初始化 `部门/_wiki/`（AGENTS.md + 10-知识点库/ + 20-知识索引/ + 30-维护记录/）；已存在 → **配置检查-征询**——分类框架/提炼要求与现有 AGENTS.md 不一致时停下，由管理员选择「沿用现有配置」或「采用本次配置」（后者会更新 AGENTS.md 元信息头 + 登记变更 + 增量重写存量页，重归类走「移动」约定：新路径写完整内容 + 旧路径改跳转说明）
5. 之后任意 agent 问答/写作先查知识库（Query 工作流：find_qa → 索引 → 知识点页 → 原文核实）

一部门一库：知识库 = `部门/_wiki/` 根，主题仅为 AGENTS.md 描述字段。

---

## 2.0 环境组件版本表

### 调试环境（开发机直跑）

| 组件 | 版本 | 说明 |
|---|---|---|
| OS | Ubuntu 24.04 (WSL2) | Windows Subsystem for Linux |
| Python | 3.13 | 后端运行时 |
| MySQL | 8.0 | 数据库（`root/root@127.0.0.1:3306`） |
| MinIO | latest | 对象存储（`root/root@1234@127.0.0.1:9000`） |
| Node.js | 20+ | 前端构建 |
| npm | 10+ | 包管理 |
| Vite | 5.4+ | 前端构建工具 |
| Vue | 3.5+ | 前端框架 |
| Element Plus | 2.8+ | UI 组件库 |
| ECharts | 5.5+ | 图表库 |
| FastAPI | 0.115+ | 后端 Web 框架 |
| uvicorn | 0.30+ | ASGI 服务器 |
| MCP SDK | 1.2~1.x | MCP 协议（2.x 移除了 FastMCP，锁定 1.x） |
| SQLAlchemy | 2.0+ | ORM |
| ripgrep | latest | 全文搜索（系统依赖） |
| poppler-utils | latest | PDF 页渲染（系统依赖） |
| LibreOffice | latest | doc/ppt/xls 老格式转换（系统依赖） |
| RapidOCR (ONNX Runtime) | 1.2+ | 本地 OCR（模型随 wheel 分发，约 100MB） |

> 调试模式下后端运行在端口 54930，前端 Vite 运行在端口 5173（`/api` 代理到后端）。用户自行启动前后端服务。

### 正式部署环境（Docker 交付）

| 组件 | 版本 | 说明 |
|---|---|---|
| OS | Ubuntu 22.04 / 24.04 | 云服务器，≥2C4G（推荐 4G，LibreOffice 转换吃内存） |
| Docker Engine | latest | 容器运行时 |
| docker compose | latest | 编排 mysql / minio / docspace 三服务 |
| 镜像内 Python | 3.13 | 多阶段镜像内置 |
| 镜像内 MySQL | 8.0 | compose 服务 |
| 镜像内 MinIO | latest | compose 服务 |
| 镜像内 nginx | latest | 托管前端静态文件 + 反代 `/api/` 和 `/mcp` |
| 镜像内 ripgrep | latest | 内置 |
| 镜像内 poppler-utils | latest | 内置 |
| 镜像内 LibreOffice | latest | 内置 |
| 镜像内 libgomp1 | latest | ONNX Runtime 运行库（R3 OCR 需要） |

> 正式部署对外端口 8080（nginx），MySQL/MinIO 仅容器内网不对外暴露。镜像升级后重启容器即自动完成数据库升级（`scripts.upgrade` 幂等执行）。


## 二、部署

### 2.1 开发机直跑

**系统依赖**（M2/M3 引入）：`ripgrep`（search）、`poppler-utils`（PDF 页渲染）、LibreOffice（doc/ppt/xls 老格式转换）：

```bash
sudo apt install ripgrep poppler-utils libreoffice-writer libreoffice-calc libreoffice-impress
```

**基础设施 + 初始化 + 启动**：

```bash
docker compose up -d                       # 启动 MySQL + MinIO（无 Docker 时也可用已有实例，见 .env）

pip install -r requirements.txt
PYTHONPATH=src python -m scripts.init_db    # 建表 + 演示数据（打印 API key 与初始账号，明文只显示一次）
PYTHONPATH=src python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md

PYTHONPATH=src uvicorn docspace.main:app --port 8000   # 启动后端（MCP + 后台 API）
cd web && npm run dev                       # 启动前端（5173，/api 代理到后端）
```

> `PYTHONPATH=src` 仅为未安装包时能导入 `src/` 下的 `docspace`；scripts 脚本内部已自行加入 `src` 到 `sys.path`。

### 2.2 Docker 交付包（私有化部署）

```bash
cd deploy
cp .env.example .env        # 修改所有 CHANGE_ME_STRONG 强密码（必填，缺项 compose 直接报错）
docker compose up -d --build
```

- 管理后台：`http://<服务器>:8080`（端口可用 `DOCSPACE_PORT` 修改）
- MCP 端点：`http://<服务器>:8080/mcp`（Bearer API key）
- MinIO 控制台：`http://<服务器>:9001`

首次初始化（容器内）：

```bash
docker compose exec docspace python -m scripts.init_db   # 建表 + 演示数据（打印 API key 与初始账号）
```

> 生产建议自行建库与账号，演示数据仅用于验证。

**内部结构**（了解即可）：多阶段镜像（node 构建前端 → python 后端 + nginx）；nginx 同时托管前端静态文件并反代 `/api/`（不限请求体大小，支持文件夹批量上传）与 `/mcp`（长连接）。启动时 entrypoint 自动等 MySQL 就绪 → 执行 `scripts.upgrade`（幂等建表/补列）→ 起 uvicorn + nginx，**镜像升级后重启容器即完成数据库升级**。数据落在三个命名卷（mysql_data / minio_data / views_data），重装容器不丢数据。


### 2.3 云服务器已有部署的增量更新

当云服务器已通过 Docker Compose 部署过旧版本，需要更新到新版本时，按以下步骤操作：

```bash
# 1. 进入项目目录
cd ~/AgentDocSpace            # 或实际克隆路径
cd deploy

# 2. 拉取最新代码
cd .. && git pull origin main && cd deploy

# 3.（可选）备份当前数据
docker compose exec -T docspace python -m scripts.backup --outdir /data/backups

# 4. 重新构建并启动镜像（自动跑 scripts.upgrade 完成数据库升级）
docker compose up -d --build

# 5. 验证服务状态
docker compose ps             # 三个服务都要 running/healthy
curl -I http://127.0.0.1:8080/ | head -1   # 期望 HTTP/1.1 200

# 6. 验证 MCP 端点
curl -s -X POST http://127.0.0.1:8080/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "Authorization: Bearer <你的API_KEY>" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"verify","version":"1"}}}'
```

**增量更新注意事项**：
- `docker compose up -d --build` 会自动重建镜像并启动；entrypoint 内的 `scripts.upgrade` 是幂等的，会自动补建新表/补列。
- 旧数据不会丢失（MySQL/MinIO/views 数据在三个命名卷中，重建容器不丢数据）。
- 如果 `.env` 有新增配置项（如 `DOCSPACE_LLM_MODEL`），需手动编辑 `deploy/.env` 追加（见下方配置项表）。
- 前端会随镜像重建自动更新（nginx 托管的静态文件在 `web/dist/` 中，构建时打包进镜像）。

**调试环境（非 Docker）的增量更新**：

```bash
cd ~/Projects/AgentDocSpace

# 1. 拉取最新代码
git pull origin main

# 2. 更新依赖
pip install -r requirements.txt

# 3. 数据库升级（幂等）
PYTHONPATH=src python -m scripts.upgrade

# 4. 重启后端（用户自行操作）
# uvicorn docspace.main:app --port 54930

# 5. 重建前端（用户自行操作）
cd web && npm run build  # 或 npm run dev 热更新
```


### 2.3 配置项（全部 `DOCSPACE_` 前缀，读 `.env`）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `DOCSPACE_DB_URL` | mysql+pymysql://docspace:docspace@localhost:3306/docspace | 数据库连接（交付模式由 compose 注入） |
| `DOCSPACE_MINIO_ENDPOINT` / `_ACCESS_KEY` / `_SECRET_KEY` / `_SECURE` | localhost:9000 / docspace / docspace123 / false | 对象存储 |
| `DOCSPACE_USE_LOCAL_STORAGE` | false | true 时原文件落本地目录（无 MinIO 环境/测试用） |
| `DOCSPACE_VIEWS_DIR` | .views | 可读视图文件目录 |
| `DOCSPACE_ADMIN_SECRET` | dev 默认值 | 管理后台 JWT 签名密钥，**生产必须覆盖** |
| `DOCSPACE_VISION_BASE_URL` / `_API_KEY` / `_MODEL` | 空 / 空 / qwen-vl-max | describe 视觉 API（OpenAI 兼容端点，不配置则 describe 返回降级提示） |
| `DOCSPACE_LLM_BASE_URL` | （空） | LLM 文本模型 API 端点；留空则复用 `DOCSPACE_VISION_BASE_URL` |
| `DOCSPACE_LLM_API_KEY` | （空） | LLM 文本模型 API Key；留空则复用 `DOCSPACE_VISION_API_KEY` |
| `DOCSPACE_LLM_MODEL` | qwen-plus | LLM 文本模型名（用于资质库归集文本判断） |
| `DOCSPACE_PUBLIC_BASE_URL` | http://127.0.0.1:8000 | 资源访问通道（`/assets/` 签名 URL）的对外基础地址 |
| `DOCSPACE_MAX_READ_LINES` | 1000 | MCP `read` 工具单次返回行数硬上限 |
| `DOCSPACE_MAX_SEARCH_RESULTS` | 50 | MCP `search` 工具单次返回命中数硬上限 |
| `DOCSPACE_MAX_RETURN_BYTES` | 524288 | MCP 工具返回体积兜底（超限截断最大字段，512KB） |
| `DOCSPACE_QUALIFICATION_RECHECK_MODE` | ocr | 资质归集多图页复核模式：`ocr`（默认，OCR 逐图识别）/ `vlm`（VLM 逐图判断）/ `off`（旧逻辑取最大图） |


---

## 三、备份 / 恢复 / 升级

```bash
# 开发模式
python -m scripts.backup                                    # 备份（MySQL dump + MinIO 租户桶 + 视图 + .env）
python -m scripts.restore --backup <备份目录> --apply       # 恢复（默认只打印命令不执行）
python -m scripts.upgrade                                   # 升级（幂等：建新表/补列/schema_versions 记录版本）

# 交付模式（容器内）
docker compose exec docspace python -m scripts.backup --outdir /data/backups
docker compose exec docspace python -m scripts.restore --backup /data/backups/<时间戳>
docker compose exec docspace python -m scripts.upgrade
```

- 备份只含 `docspace-t*` 租户桶，不误备同 MinIO 实例下其他业务桶
- 每次启动容器自动跑 `scripts.upgrade`，升级幂等可重复执行

---

## 四、系统依赖与能力边界

- `ripgrep`（search）、`poppler-utils`（PDF 渲染）、LibreOffice（老格式转换）为系统依赖：Docker 镜像已内置，开发机需自行安装
- OCR 未安装：扫描件/纯图片文档暂保持 pending，`read` 返回明确提示（视觉理解可用 `describe` 工具）
- 视觉理解模型 = `qwen-vl-max` 系（不是图像生成模型）
- P5 谨慎规则：`read`/`describe`/知识库页面均标注来源（native_text / extracted / 视觉模型解读），涉及金额/日期/条款等关键信息须回读原文核实

---

## 五、项目总览

| 里程碑 | 内容 | 状态 |
|---|---|---|
| M1 骨架 | FastAPI + MySQL + MinIO + MCP（list/stat/read）+ 租户权限 | ✅ |
| M2 归一化管线 | PDF/Word/PPT/Excel/LibreOffice → 可读视图（extracted） | ✅ |
| M3 搜索与复用层 | search（rg 双模式）+ describe（视觉+缓存）+ find_qa/record_qa | ✅ |
| M4 管理后台 | 双面板（客户/厂商）+ 密钥管理 + 审计 + 用量带宽（Vue3） | ✅ |
| M5 交付化 | 备份/恢复/升级 + Docker Compose + agent 接入包 | ✅ |
| M6 管理后台补全 | 部门管理（列表/新建/删除）+ 下载源文件（不门控，留审计） | ✅ |
| M7 llmwiki 知识库集成 | write_doc 写回工具 + 适配版 skill 包 + WIKI 弹窗 + 文档树形/搜索 | ✅ |
| M8 图片提取与资质归集 | 原图提取（PDF/OOXML/老格式）+ document_assets + 资质清单 | ✅ |
| M9 用户管理改造 | 角色细分（dept_admin）+ 后台权限收窄 + 用户逻辑删除 | ✅ |
| M10 多模态通道 | 图片文档上传即 VLM 转述 + 内嵌图段落融合 + 签名 URL 通道 + 图片 MCP 工具 + 后台展示 | ✅ |
| R3 OCR 文字层 | 上传全自动本地 OCR（RapidOCR 秒级免费）+ VLM 按需深度解析（describe/资质/手动） | ✅ |

**MCP 工具（10）**：`list` / `stat` / `read` / `search` / `describe` / `find_qa` / `record_qa` / `write_doc` / `get_images` / `collect_qualifications`


### 本轮新增功能与 Bug 修复（2026-08-19）

| 改动 | 类型 | 说明 |
|---|---|---|
| 资质归集复核模式 | 新功能 | `config.py` 新增 `qualification_recheck_mode` 配置项（ocr/vlm/off），控制多图页逐图复核方式；Settings.vue 新增复核模式卡片（radio 单选）；admin.py settings 接口读写。单图页不受影响 |
| 停止归集 API | 新功能 | `POST /qualifications/recollect/stop` 端点 + worker 循环检查 `_stop` 标志，支持中途取消正在进行的异步归集任务 |
| 异步归集进度跟踪 | 新功能 | `get_collect_status` / `recollect_async` / `stop_recollect` / `_recollect_worker` 函数实现；前端 3 秒轮询进度条显示 |
| VLM 缓存键修复 | Bug 修复 | `judge_qualification` 的 VisionCache 缓存键缺少 `asset_index` 维度——同页多张图共用缓存键导致白图误判为资质。已修复：prompt_hash 嵌入 asset_index 区分同页多图；已清理 1127 条污染缓存 |
| sync_qualifications update 修复 | Bug 修复 | update 路径未更新 `r.asset_index`，导致重新归集无法修正旧脏数据。已修复 |
| 异步归集 wiki 刷新 | Bug 修复 | `_recollect_worker` 完成后未调用 `refresh_wiki_category_pages`。已修复 |
| wiki 文档下载 404 修复 | Bug 修复 | wiki 文档（`_wiki/资质库/*.md`）只有 ReadableView 无源文件，下载 404。已修复：download 端点增加 fallback 从 ReadableView 拼接 |
| 前端图片预览 z-index 修复 | Bug 修复 | el-image 预览层被 el-table/el-card 层叠上下文覆盖。已修复：Qualifications.vue + Docs.vue 加 `preview-teleported` |
| LLM 模型切换 | 配置调整 | `.env` 中 `DOCSPACE_LLM_MODEL` 从 `qwen-plus` 改为 `deepseek-v4-flash` |
| get_collect_status 补充 | 缺失补全 | `admin.py` 引用了 `recollect_async` 和 `get_collect_status` 但 qualifications.py 未实现（上一轮遗漏）。已补充完整实现 |


## 待优化项

- （多模态回答已随 M10 完成：图片文档可读可问答、内嵌图提取工具化、问答附带图片 URL、后台全量展示；agent 侧渲染不做——要素可触达即可）

---

## 六、测试

```bash
python -m pytest            # 全量（当前 208 passed；conftest 强制本地存储，无需 MySQL/MinIO）
cd web && npm run build     # 前端构建（zip 进 dist）
```

---

## 附录：冒烟验证记录（M1–M10）

### M9 用户管理改造冒烟验证记录

- **验证日期**：2026-08-18
- **环境**：本机 WSL2（sqlite 内存测试 + 前端构建）
- **角色细分**：新增 `dept_admin`（部门管理员，UserDepartment 指定部门 + 共享区）；`admin` = 超管（租户全部部门，不依赖 UserDepartment，新建时不存部门关联）；`user` = 唯一部门 + 共享区（新建时单选必选，后端校验恰 1 个）
- **后台登录收窄（D5）**：仅 admin / dept_admin / vendor 可登录；普通 user 登录 → 403（提示走 MCP）
- **逻辑删除（D2/D3）**：`DELETE /users/{uid}` = 置 `is_deleted` + 吊销 key + 释放用户名（`{username}__deleted_{id}`，可重建同名）；登录 / `resolve_api_key` / 用户列表 / key 管理端点全部过滤已删账号
- **停用漏洞修复（D7）**：`resolve_api_key` 检查 `status == active` 且未删除——停用/删除统一断 MCP 通道（存量停用账号立即断 key）
- **后台全链路收窄（D9）**：dept_admin 的文档列表 / 上传 / 部门下拉 / 用户列表按可见部门过滤（admin、vendor_admin 全量）；前端部门下拉复用后端过滤结果（Docs.vue 零改动）
- **前端**：Users.vue 角色三态（超管/部门管理员/普通用户）+ 部门控件三态（超管只读全选 / 部门管理员多选必选 / 普通用户单选必选）+ 删除按钮 + 角色/部门名列；**共享区自动对所有用户可见，不作为「所属部门」列入选择**（前后端双校验，指定共享区 → 400）
- **测试**：`tests/test_user_management.py`（T1–T9，9 用例）+ 存量用例适配（user 创建须带 1 个部门）；`python -m pytest` 全量 141 passed 无回归
- **M10 补充**：部门与用户拆分为两个独立页面（部门管理 / 用户管理，侧边栏各一项），分页 10/15/20 默认 15（Audit.vue 模式，服务端分页）；`/departments` `/users` 分页参数可选——不传保持全量数组，部门下拉等旧调用不受影响；dept_admin 收窄先于分页切片（不可见用户不计入 total）

### M8 图片提取与资质归集冒烟验证记录

- **验证日期**：2026-08-18
- **环境**：本机 WSL2（sqlite 内存测试 + 本地存储）
- **原图提取（`services.extract_images`）**：图片文档（png/jpg/webp）直取原文件；PDF 经 `pdfimages -j -png`（JPEG 字节级无损，`-list` 关联真实页码）；docx/pptx/xlsx 经 `zipfile` 解包 `media/`（零新增依赖，自然排序）；doc/ppt/xls 经 LibreOffice 转换复用同源解包。提取物存对象存储 `assets/{doc_id}/{index:04d}.{ext}`，元数据登记 `document_assets` 表（`scripts/upgrade` 幂等建表，版本 m8）
- **边界与限制**：单文档 100 张 / 50MB，超限截断并标注（`truncated: true`）；提取失败不丢原文档（文档状态不变、无脏元数据）；重复提取重建（文档更新后资产自动同步）；扫描件 PDF 无内嵌图 → 空 + note 提示走 describe
- **资质归集（`services.collect_qualifications`）**：可见部门文档 → 提取图片 → 逐张视觉判断（固定 prompt，复用 VisionCache 缓存，结果标注来源文档供复核——P5 谨慎规则）→ 结构化清单；同名称+机构跨文档合并去重（sources 记录全部来源）；视觉 API 未配置时跳过并 note，不阻断
- **测试**：`tests/test_extract_images.py`（T1–T8，16 用例：md5 无损/数量/页码/顺序/权限/边界）+ `tests/test_collect_qualifications.py`（T9–T11 + 兜底，5 用例）；`python -m pytest` 全量 131 passed 无回归

### M10 多模态通道冒烟验证记录

- **验证日期**：2026-08-18
- **环境**：本机 WSL2（sqlite 内存测试 + 本地存储 + 前端构建）
- **资源访问通道（D1）**：`GET /assets/{tenant_id}/{doc_id}/{index}.{ext}?token=..&expires=..`——HMAC-SHA256（密钥 `DOCSPACE_ADMIN_SECRET`）签名，10 分钟时效；`AuthMiddleware` 对 `/assets/` 前缀显式放行（token 自带鉴权，无 Bearer 也可访问）；过期/篡改 → 403；不可见部门签发拒绝（`asset_url` 走 `_resolve_doc_by_id` 可见性校验）；对外基础地址 `DOCSPACE_PUBLIC_BASE_URL`（默认本机 8000）
- **MCP 工具 8→10（D2）**：`get_images(path, refresh)` 返回图片清单（index/page/format/size_bytes/mime/url）；`collect_qualifications` 每条资质附 `images`（签名 URL 列表，agent 可下载原图核对关键信息——P5 复核路径）；审计由 AuditMiddleware 通用 JSON-RPC 自动留痕（action=工具名）
- **上传即转述（D3/D4/D5/D7/D8）**：图片文档（png/jpg/jpeg/webp/gif/bmp/tiff）上传即 VLM 转述 → 视图 `source_type="vision"`；文档内嵌图（PDF/OOXML/老格式）提取后逐张转述，段落拼入所属页末尾（标注「视觉模型解读非原文 + 图片索引/格式」），同时登记资产（document_assets，一次提取两用）；单图转述失败/视觉未配置 → 段落标注跳过、文档文本仍可读；纯图文档视觉未配置 → 保持 pending（read 提示走 describe）；固定转述 prompt + VisionCache 命中，重复上传/重建不重复烧 API
- **find_qa 增强（D9）**：每个 match 附带 `images`（引用文档 document_assets → 签名 URL；无资产 → 空列表）——agent 一次调用拿「答案 + 图」
- **存量补转述（D6）**：`python -m scripts.transcribe_images [--tenant N]` 幂等扫描（pending 图片文档 + 含未转述内嵌图文档），只补未转述（缓存命中），打印进度与失败列表；视觉未配置时全部失败不自动烧 API（用户拍板：存量靠显式命令）
- **管理后台全量展示（D10）**：`/api/admin/docs/{id}/assets`（JWT + 可见部门过滤 + 签名 URL）+ `/api/admin/docs/{id}/view`（视图文本）；Docs.vue 文档树「预览」——图片文档显示原图 + 转述文本，普通文档显示内嵌图缩略图网格（el-image 点击放大）；Q&A 页问答对行内展示引用文档图片缩略图；`/api/admin/qa` 返回 `doc_ids` + `images`；签名 URL 10 分钟时效，后台预览每次打开重新拉取
- **测试**：`tests/test_asset_url.py`（T1）+ `tests/test_mcp_images.py`（T2）+ `tests/test_transcribe.py`（T3）+ `tests/test_transcribe_images.py`（T4）+ `tests/test_find_qa_images.py`（T5）+ `tests/test_admin_assets.py`（T6）+ `tests/test_admin_pagination.py`（T7）+ `tests/test_limits.py`（T8 安全带）共 33 新用例；`python -m pytest` 全量 187 passed 无回归；`cd web && npm run build` 通过

### R2 批量操作与用户编辑冒烟验证记录

- **验证日期**：2026-08-18
- **环境**：本机 WSL2（sqlite 内存测试 + 本地存储 + 前端构建）
- **上传转述阈值（改动 3 修订）**：`/api/admin/upload` 先本地预数图片总数（图片文档=1、PDF `pdfimages -list`、docx/pptx/xlsx zipfile 数 media、老格式按 1 估算），单次**文件数 ≤10 且图片总数 ≤20** 才自动 VLM 转述；超阈值跳过转述——图片文档保持 pending（可手动解析补）、普通文档文本照常 ready 且内嵌图照常登记资产但不拼转述段落；`count_images_in_doc` 预数失败按 1 估算不阻断上传
- **用户编辑（改动 10）**：`patch_user` 扩展 `username`/`department_ids`——改名重名 409；部门校验复用 create_user 规则（`_validate_user_departments`：dept_admin 不可指定不可见部门 403、普通用户恰 1 个部门 400、共享区不可指定 400、超管不存储关联），UserDepartment 先删后插；改角色仍仅超管/厂商（dept_admin 前端禁用角色控件）；`delete_department` 新增用户占用检查 409「部门下还有 N 个用户，请先重新指派或删除用户」+ 文档数文案——与编辑功能同批上线（避免「删不掉也移不走」）；Users.vue 操作列「编辑」复用新建弹窗，打开时重拉 `/departments`
- **文档批量操作（改动 11）**：Docs.vue 单文件多选上传（path=文件名，与文件夹共用流程，零后端改动）；el-tree `show-checkbox` + `check-strictly` + 目录节点 disabled（仅叶子可勾选）→「批量删除（N）」`POST /docs/batch-delete`（越权校验先于删除——任一越权 403 整批拒绝一条不删；单条失败不阻断，返回 deleted/failed）；「清空部门」`POST /departments/{dep_id}/docs/clear`（ElMessageBox 带部门名+文档数强确认，空部门 deleted=0）；删除/清空逐条复用 `_delete_doc_full` 全生命周期（对象存储 + 视图文件 + ReadableView + DocumentAsset + VisionCache）+ 审计留痕
- **手动解析（改动 11）**：行内「解析」按钮（status=pending 且图片格式或 has_assets）+ 多选「解析图片（N）」→ `POST /docs/transcribe`——可转述判定 `_can_transcribe`（图片文档未 ready / 内嵌图格式有资产且视图无转述段落），无资产文档跳过返回提示；其余置 `processing` 后后台线程逐文档转述（独立 session、单文档失败置 failed 不阻断），复用 `services.transcribe_document`（与 `scripts/transcribe_images` 同一核心）；`Document.status` 新值 processing（String(20) 无枚举约束，免 upgrade）；前端检测 processing 行 3s 轮询、全部非 processing 停止；幂等（VisionCache + 只转未转述，ready 图片文档再提交 → skipped）
- **测试**：`tests/test_user_edit.py`（T9，9 用例）+ `tests/test_doc_batch.py`（T10，5 用例）+ `tests/test_transcribe_threshold.py`（T11，7 用例）共 21 新用例；`python -m pytest` 全量 208 passed 无回归；`cd web && npm run build` 通过

### R3 OCR 与 VLM 分层冒烟验证记录

- **验证日期**：2026-08-18
- **依据**：`2026-08-18-ocr-vlm-hybrid-design.md`（D1–D8）+ `2026-08-18-ocr-vlm-hybrid-ticket.md`
- **RapidOCR 接入（改动 1）**：`src/docspace/ocr.py` 模块级单例（首次加载 ~100MB 模型 1.4s，之后进程内复用）；`ocr_text` 失败抛异常 → 文档 pending + 提示（与视觉未配置同构降级）；`requirements` 加 `rapidocr_onnxruntime`、`deploy/Dockerfile` 加 `libgomp1`（ONNX Runtime 运行库）；真实冒烟：生成文字图 → 识别 `CERT-2026-0001` 准确
- **上传链路 OCR 化（改动 2，修订 R2 阈值）**：移除 `TRANSCRIBE_MAX_FILES/IMAGES` + `count_images_in_doc`（无其他引用）；图片文档（pipeline image handler）→ 原图 `ocr_text` → `Extraction(source_type="ocr")`；扫描 PDF → 复用 `_extract_pdf_images` 逐页 OCR 按页行范围拼入；内嵌图 → OCR 段落拼入所属页末尾（标注「OCR 提取——非原文，关键信息请核对原图」+ index/format，单图失败标注「OCR 失败，可用 describe 查看原图」不阻断）；**视觉 API 未配置不影响 OCR**；本地秒级免费——标书类大图文档不再逐张烧 VLM
- **深度解析语义（改动 3/4）**：`POST /docs/transcribe` 保留为手动 VLM 深度解析（processing + 后台线程 + 轮询 + 幂等 + skipped）；`transcribe_document` = OCR 文字层 + VLM 语义层段落并存（深度解析重建视图时两层都写）；Docs.vue 按钮文案「解析」→「深度解析」；`ReadableView.source_type` 新值 `"ocr"`；修复 M10 存量 bug：OOXML 内嵌图页号（media 序号）超出文档页数时段落丢失 → 新页追加在末尾（视图行号架构不变）
- **存量补 OCR（改动 5）**：`python -m scripts.ocr_images [--tenant N]` 幂等扫描（非 ready 图片文档 + 视图无 OCR 段落的内嵌图文档），本地秒级；`transcribe_images` 保留为深度解析批量（VLM）
- **测试**：`tests/test_ocr.py`（T12，5 用例）+ `tests/test_deep_parse.py`（T13，3 用例）+ `tests/test_ocr_images_script.py`（T14，2 用例）+ `tests/test_transcribe_threshold.py` 改写（T15：阈值用例移除 → 上传即 OCR + 深度解析）；存量 T3/T4/T6/T9 等适配 OCR 语义（conftest 默认 mock OCR 不可用——CI 无 libgomp/模型，需要 OCR 的用例显式 mock）；`python -m pytest` 全量 214 passed 无回归；`cd web && npm run build` 通过
- **服务端上下文安全带（改动 9）**：read 单次硬上限 1000 行（显式大 limit 同样截断；超限返回 truncated/note/total_lines/next_offset，续读免心算）；search 命中硬上限 50 条（超限按路径排序保留前 50 + total + note）；返回体积兜底 `max_return_bytes=512KB`（mcp_server 返回前统一检查，递归截断最大字段）；`DOCSPACE_MAX_READ_LINES / MAX_SEARCH_RESULTS / MAX_RETURN_BYTES` 可配；list 不限制（单层目录天然安全）
- **坑位实录**：mcp 1.29 `StreamableHTTPSessionManager` 每实例只能 run() 一次且是 FastMCP 实例级缓存 → `main.py` 改为 `create_app()` 工厂 + `mcp_server.reset_session_manager()` 测试辅助，多测试模块各自进 lifespan；conftest 强制清空视觉配置（本机 .env 有真实 key，测试必须可复现，需视觉的用例自行 mock）；`scripts/transcribe_images` 新增 `--doc <id>` 按文档过滤，且存量文档（无资产）也纳入处理（不看 document_assets，按「视图无转述段落」判断）

### M7 llmwiki 知识库集成冒烟验证记录

- **验证日期**：2026-08-18
- **环境**：本机 WSL2（sqlite 内存测试 + 前端构建）
- **write_doc 工具（第 8 个）**：新建 `_wiki/` 下 md → list/stat/read/search 全链路可见（source_type=native_text，confidence=1.0）；覆盖同 path → doc_id 不变、视图重建、updated_at 刷新；权限：不可见部门 denied；校验：非 md/txt 后缀 / `..` / 空 content / 非 `_wiki/` 前缀（原始文档不可触碰）全部拒绝；审计 action=write_doc 留痕（ok/denied）
- **适配版 skill 包**：`web/public/docspace-llmwiki-skill.zip`（SKILL.md + AGENTS-template.md + README + references 官方 5 模板原样），构建进 dist 由 nginx 托管，WIKI 弹窗内可直接下载
- **WIKI 弹窗**：部门/主题/分类框架/提炼要求 + 恢复默认 + 生成提示词（槽位替换 10 项断言全过）+ 复制 + 下载；提示词第二步为**配置检查-征询**（D11 多管理防乱：配置不一致停下征询——沿用现有 / 采用本次并登记变更，AGENTS.md 带元信息头：主题/最后配置更新时间/维护人/配置变更记录，重归类走「移动」约定：新路径写完整内容 + 旧路径改跳转说明）
- **文档页改造**：el-tree 树形（部门 → 目录 → _wiki 嵌套 → 叶子文档）+ 文件名模糊搜索（全量加载，不分页——2026-08-18 用户实测后取消分页，树形一次渲染完整目录）；`/api/admin/docs` 保留 page/page_size/keyword 可选参数（不传 page 返回全量，兼容旧调用）

### M6 管理后台补全冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（真实 MySQL + MinIO，后端 54930 端口）
- **验证链路**：
  - 部门列表 `GET /api/admin/departments` → ✅ 3 条（法务部 0 文档 / 技术部 15 / 共享区 1，共享区 `is_shared=true`，含 `doc_count`）
  - 新建部门 → ✅ 200；重名 → 409；删除空部门 → 200；部门下还有文档删除 → 409（前端 el-popconfirm 提示）
  - 下载源文件 `GET /api/admin/docs/1/download` → ✅ 200，字节与源文件一致（35B `# 冒烟测试文档…`），`Content-Disposition: attachment; filename*=UTF-8''smoke.md`（UTF-8 中文文件名安全）
  - **不门控**：文档 `is_exportable` 默认 False 仍可下载（该开关是 agent 侧导出语义，管理后台下载不检查）
  - 审计留痕 → ✅ `audit?action=download` 返回 1 条 `('download', 'document', 1, '冒烟/测试.md', 'ok')`；Audit.vue 动作筛选表含 download
  - 越权/异常：未认证 → 401；文档不存在 → 404（与"文档不存在"同口径，不泄露跨租户存在性）
- **坑位记录**：
  - 下载端点在 `session_scope` 外读取 `doc.original_name`（已加载列属性，无懒加载问题）
  - `original_name` 加入 `/docs` 列表响应，前端下载按钮用它做文件名兜底 `row.path.split('/').pop()`

### M6 补充：文件夹批量上传冒烟验证

- **验证日期**：2026-08-17；**环境**：本机 WSL2（真实 MySQL + MinIO，后端 54930 端口）
- **链路**：
  - 文件夹上传（multipart 文件名即 `webkitRelativePath`，含顶层文件夹/子目录）→ ✅ `方案包/子目录/a.md`、`方案包/b.md` 路径完整保留、均 `ready`
  - 同批重复路径 `方案包/子目录/a.md` + 新文件 → ✅ 重复条返回 `{path, error}`（唯一约束隔离，不中断整批），新文件正常 `ready`
  - 单文件旧调用（`file` 单字段 + `path`）→ ✅ 兼容，返回数组 `[0]`，`path=旧调用/old.md` 生效
  - 审计 → ✅ `audit?action=upload` 4 条 `result=ok`（detail 为带目录的完整相对路径）
  - 前端：`webkitdirectory` 选文件夹 → 白名单过滤（txt/md/pdf/docx/pptx/xlsx/doc/ppt/xls 9 种）→ 跳过提示 → 无数量限制（`npm run build` 通过）
- **坑位记录**：
  - `webkitRelativePath` 经 multipart 文件名字段承载 path（`FormData.append('file', raw, webkitRelativePath)`），后端 `path` 缺省取 `f.filename`，**零新增逻辑**；`path` 参数保留以兼容旧单文件调用
  - 图片格式被前端白名单过滤（PaddleOCR 未装，不属"能解析"）；后端 `list[UploadFile]` 天然无数量限制
  - nginx 默认 `client_max_body_size 1m` 会拒绝文件夹批量请求，交付配置 `/api/` 块已加 `client_max_body_size 0`（`deploy/nginx.conf` + `test_deploy.py` 静态校验）
  - python-multipart 对文件名含 `/` 按原始字节解析，`test_upload_filename_with_subdir` 为该路径的回归锚点

### M5 交付化冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（真实 MySQL + MinIO；本机无 Docker，Compose/镜像做静态校验）
- **备份冒烟**（`python -m scripts.backup`）：产物含 `mysql/dump.sql`（16KB 有效 dump）+ `minio/docspace-t1/`（15 对象，仅租户桶，过滤 ragflow）+ `views/`（11 视图文件）+ `config.env` + `manifest.json`
- **恢复冒烟**：`restore_view_files` 还原 11 个视图文件 ✓；`restore_config` 还原 .env ✓；MySQL/MinIO 恢复提供 `--apply` 开关（默认打印命令）
- **升级冒烟**（真实 MySQL）：`python -m scripts.upgrade` 补列 + `schema_versions` 记录 `m4`；重复执行幂等（版本仅 1 条）
- **Docker 交付包**（静态校验通过）：多阶段镜像（node 构建前端 → python 后端 + nginx 托管/反代）、compose 三服务健康检查依赖链、entrypoint（等 MySQL → upgrade → uvicorn + nginx）、生产 `.env.example` 强密码必填
- **agent 接入包**：`deploy/agent/`（MCP 配置模板 + 使用指令模板含 P5 来源谨慎使用指令 + 安装说明）
- **坑位记录**：
  - 备份只应含 `docspace-t*` 租户桶（本机 ragflow 桶被误备后已过滤）
  - 备份默认携带 `.env`（配置还原依赖）；无 `.env` 时跳过不报错

### M4 管理后台冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（MySQL + MinIO；管理后台前端 Vue3 + Element Plus 于 `web/`，`npm run build` 通过）
- **管理 API 全链路**（真实 MySQL，演示账号 `admin/admin123`、厂商 `vendor_ops/vendor123`）：

| 链路 | 结果 |
|---|---|
| 登录 | ✅ admin 登录拿 JWT；错误密码 401 |
| 工作台 | ✅ 统计卡（14 文档/3 部门/4 用户/1.3MB 存储） |
| 文档 | ✅ 列表、可导出标记开关、multipart 上传（status=ready） |
| 用户与密钥 | ✅ 新建用户+生成 key（明文只返回一次）、吊销后 key 失效 |
| 审计 | ✅ MCP `read` 调用留痕 `('read', 'ok')`，按操作筛选 |
| 用量 | ✅ MCP 调用计数 + 带宽采样（入/出字节）+ 按部门存储柱状 |
| 厂商 | ✅ 实例列表（多租户）、进入实例换 token、未进实例访问客户 API → 403 |

- **前端**：8 页面构建通过（登录/工作台/文档/用户/Q&A/审计/用量/设置 + 厂商面板，含密钥只显示一次、删除/清理二次确认、厂商橙色横幅）
- **坑位记录**：
  - 真实 MySQL 旧表需 ALTER 补列（`create_all` 只建新表）：`users.password_hash/status`、`users.api_key_hash` 改 NULL、`documents.is_exportable`
  - 审计中间件必须包在 Auth **内层**（外层读取 current_user 时已被 reset）
  - 主应用重构为 FastAPI：MCP 子应用 `mount("/")`（收到完整 `/mcp` 路径），lifespan 手动合并

### M3 搜索与复用层冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（MySQL + MinIO + LibreOffice；M3 新增系统依赖 `ripgrep`（rg，搜索）与 `poppler-utils`（pdftoppm，PDF 页渲染）；视觉 API 复用本机 jarvis 配置的阿里云百炼 OpenAI 兼容端点 + `qwen-vl-max`，key 仅存 `.env`（gitignore））
- **数据**：新增 `vision_cache` / `qa_pairs` 两表（`Base.metadata.create_all` 幂等补建）
- **MCP 工具集（7 个）**：`list` / `stat` / `read` / `search` / `describe` / `find_qa` / `record_qa`
- **验证结果**：

| 链路 | 操作 | 结果 |
|---|---|---|
| search 关键词 | `search("MySQL")` | ✅ 2 命中（md native_text + docx extracted，带页码） |
| search 正则 | `search("超时\|集群", regex=true)` | ✅ 2 命中 |
| describe 视觉 | 上传手绘 PNG → `describe(prompt="描述这张图")` | ✅ qwen-vl-max 真实调用，正确描述"黑色矩形条、浅色背景"；返回标注"视觉模型解读，非原文" |
| 视觉缓存 | 同 (页, prompt) 再调 | ✅ `cached=true`（VisionCache 命中，省一次 API 调用） |
| QA 沉淀 | `record_qa("MySQL 连接池配置多少", doc_ids=[12], answer_summary="连接池 100")` | ✅ 写入 |
| QA 命中 | `find_qa(同问题)` | ✅ 词法匹配命中，hit_count 递增 |
| 越权 search | legal1 搜 "MySQL" | ✅ 0 命中（技术部不可见） |
| 越权 find_qa | legal1 查同一问答对 | ✅ 0 命中（引用的技术部文档不可见，权限继承） |

- **坑位记录**：
  - rg 单文件时不输出文件名前缀（须 `--with-filename`）；rg 行号为 1-based，反查视图文件页码/上下文须转 0-based；context 起始行 clamp 到 0
  - describe 的视觉模型 ≠ 图像生成模型：jarvis 的 `OPENAI_IMAGE_MODEL`（qwen-image-2.0）是生成模型，视觉理解须用 `qwen-vl-max` 系
  - 新表补建用 `Base.metadata.create_all(get_engine())`（幂等，不重复 seed）

### M2 归一化管线冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（MySQL `root/root@127.0.0.1:3306` + MinIO `root/root@1234@127.0.0.1:9000` + LibreOffice `apt install libreoffice-writer/calc/impress`，阿里云 apt 源）
- **全格式验证**（上传 → `read` 均返回可读文本 + `source_type=extracted` + `confidence=1.0`）：

| 格式 | 提取方式 | read 内容 | 结果 |
|---|---|---|---|
| pdf | pdfplumber 按物理页 | `M2 Smoke PDF Content` | ✅ ready |
| docx | mammoth → markdown | 段落文本 | ✅ ready |
| pptx | python-pptx 按幻灯片 | 标题+正文（2 页） | ✅ ready |
| xlsx | openpyxl 按工作表 | markdown 表格 | ✅ ready |
| doc | LibreOffice 无头→docx→mammoth | 同 docx 内容 | ✅ ready |
| ppt | LibreOffice 无头→pptx→python-pptx | 同 pptx 内容 | ✅ ready |
| xls | LibreOffice 无头→xlsx→openpyxl | markdown 表格 | ✅ ready |

- **P5 来源标记**：7 种格式 `stat`/`read` 均返回 `source_type="extracted"`、`confidence=1.0`；老格式转换链路完整（LibreOffice 转换后走同源解析器）
- **坑位记录**：
  - LibreOffice 无头转换必须显式 `-env:UserInstallation=file://<可写目录>`（首次运行写用户配置，HOME 只读/无 HOME 时缺省会失败）
  - 视图文件行号 == 内容行号（页间连续写入）：txt/md 保持 M1 原生路径（`line_count`=split 元素数），pipeline 路径 `line_count`=文件真实行数，两者各自自洽
  - PaddleOCR 未装（用户确认后置）：扫描件/图片暂保持 pending，read 返回明确提示

### M1 冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（无 Docker，用本机既有 MySQL 8 `root/root@127.0.0.1:3306` + MinIO `root/root@1234@127.0.0.1:9000`，等价于私有化交付形态；`docker compose` 的 MySQL/MinIO 为交付标准配置）
- **数据库**：`CREATE DATABASE docspace`，`python -m scripts.init_db` 建表 + 演示数据（1 租户 / 3 部门 / 4 用户）
- **上传**：`python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 冒烟/测试.md --file smoke.md` → `doc_id=1, status=ready`；原始文件落 MinIO `docspace-t1/docs/1`（35B），可读视图落 `.views/doc-1.md`
- **curl 闸门**：
  - 无 key `POST /mcp`（tools/list）→ `401`
  - 带 `Authorization: Bearer <tech_key>` → `initialize` 200 + `Mcp-Session-Id`；`tools/list` → 200，工具 `list` / `stat` / `read`
- **官方 MCP SDK 客户端全链路**（等价于真实 agent 连接）：
  - `list("")` → `{"directories": ["共享区", "技术部"]}`（tech1 看不到法务部）
  - `list("技术部")` → 子目录 `冒烟`
  - `read("技术部/冒烟/测试.md")` → 内容 + `source_type=native_text`、`confidence=1.0`
  - `stat(...)` → format/size/status/pages/source_type/confidence 齐全
  - 越权 `legal1` 读技术部文档 → `isError`，`无权访问该目录: 技术部`
- **坑位记录**（供后续维护参考）：
  - mcp SDK 固定 `>=1.2,<2`：2.0 移除了 `FastMCP`；1.29 的 `streamable_http_app` 的 session manager 每实例只能 `run()` 一次（测试需共享 lifespan）、有状态会话要求先 `initialize`、DNS-rebinding 校验 Host 头（请求须带端口）
  - `FastMCP(..., json_response=True)`：JSON 响应模式，对 Claude Code 等真实客户端兼容

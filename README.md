---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: '88e4f558-5d0a-47b8-96fe-e58d92e64f86'
  PropagateID: '88e4f558-5d0a-47b8-96fe-e58d92e64f86'
  ReservedCode1: '357e31cc-11ad-4fe4-8d2d-873091a78306'
  ReservedCode2: '357e31cc-11ad-4fe4-8d2d-873091a78306'
---

# AgentDocSpace 云端文档空间

面向 agent 工具的云端文档空间：文档在云端，agent 通过 MCP 用类 shell 方式（list/read/search）按需读取，管理后台（Vue3）负责人员、文档与审计。

**特性**：
- 多租户文档仓库：部门隔离 + 共享区；管理员 / 部门管理员 / 普通用户三级角色（用户可逻辑删除）
- 归一化管线：17 种格式（txt/md/pdf/docx/pptx/xlsx/doc/ppt/xls + 位图 png/jpg/jpeg/webp/gif/bmp/tiff/tif + 矢量 svg）→ 统一可读视图；**格式清单唯一出处 `src/docspace/formats.py`**
- 上传校验：格式白名单（不支持的格式直接拒绝并提示支持清单）+ 单文件体积上限（`DOCSPACE_MAX_UPLOAD_MB`，默认 50MB）
- 图片资产安全：矢量图（svg/emf/wmf）入库前统一按**原尺寸**转 PNG，资产库只落位图，`/assets/` 只服务位图（矢量图可携带脚本，直出即同源 XSS）
- MCP 服务：10 个工具（类 shell 读取 + 全文搜索 + 视觉理解 + 图片提取 + 资质归集 + 问答对 + 知识库写回）
- llmwiki 知识库：`write_doc` 写回通道 + 适配版 skill 包 + WIKI 弹窗向导
- 管理后台：文档树、用户/密钥、审计留痕、用量统计、备份恢复升级
- 外部知识库同步：管理员个人同步密钥鉴权的 HTTP 列表/清空/批量上传接口，支持部门权限过滤及统一雪花 ID，详见 [接口说明](docs/knowledge-base-sync-api.md)
- Docker Compose 一键私有化交付

---

## 一、使用指南

### 1.1 角色与权限

| 角色 | 权限 |
|---|---|
| admin（超管） | 租户内全部部门；可登录管理后台 |
| dept_admin（部门管理员） | 指定部门（可多个）+ 共享区；可登录管理后台，可见范围全链路收窄 |
| user（普通用户） | 所属部门 + 共享区；不可登录管理后台；自助注册获批后可登录独立用户站点，只查看 MCP JSON |
| vendor（厂商） | 跨租户；权限由 `DOCSPACE_VENDOR_FULL_ACCESS` 控制——默认**受限代管**（仅开通企业 + 查看文档目录，不提供 MCP key，不可进入实例）；设为 `true` 恢复旧行为（进入客户实例全权代管） |

- 共享区（is_shared 部门）对所有用户自动可见
- 停用/删除用户：立即吊销 API key、断开 MCP 通道；逻辑删除后用户名可重建

### 1.2 管理后台

地址：开发模式 `http://localhost:54931`，交付部署 `http://127.0.0.1:54932`（默认仅回环，远程使用 SSH 隧道）。

| 页面 | 功能 |
|---|---|
| 工作台 | 统计卡：文档/部门/用户/存储用量 |
| 文档 | 树形目录（部门 → 目录 → _wiki → 文档）、模糊搜索、上传（单文件/文件夹批量）、下载源文件、可导出标记、批量删除/一键清空部门/手动解析图片（R2） |
| 用户 | 新建/编辑/删除用户、超管注册审核、密钥生成/再次查看/吊销、角色与部门管理 |
| Q&A | 问答对库与命中统计 |
| 审计 | MCP 调用与后台操作留痕，按操作筛选 |
| 用量 | 调用计数 + 带宽采样 + 按部门存储柱状 |
| 厂商 | 客户实例列表；受限模式下新建企业并开通初始超管 + 查看企业文档目录（只读元数据），全权模式下进入实例切换 token |

### 1.3 agent 接入（MCP）

MCP 端点：`http://localhost:54930/mcp`（开发，调试环境固定 54930）或 `http://<服务器>:<DOCSPACE_PORT>/mcp`（交付）。agent 侧配置：

```json
{
  "mcpServers": {
    "docspace": {
      "url": "http://localhost:54930/mcp",
      "headers": { "Authorization": "Bearer <用户API-Key>" }
    }
  }
}
```

API key 在管理后台「用户」页生成（或 `scripts.init_db` 打印演示 key），使用 `.env` 的独立主密钥认证加密保存，授权管理员可再次查看；重新生成后旧密钥立即失效。

**10 个工具**：

| 工具 | 用途 |
|---|---|
| `list` | 列出目录/文档树（按当前用户可见范围过滤） |
| `stat` | 文档元信息（format/size/pages/source_type/confidence） |
| `read` | 按页（行范围）或 offset/limit 读取内容 |
| `search` | rg 全文搜索（关键词/正则，带页码） |
| `describe` | 视觉理解：PDF 页/图片，云端视觉 API（可配置，带缓存） |
| `find_qa` / `record_qa` | 问答对沉淀与词法命中（引用的文档须全部可见，权限继承） |
| `write_doc` | **知识库写回专用**：仅允许 `_wiki/` 前缀路径，部门原始文档物理不可覆盖 |
| `get_images` | 获取文档原始图片资源清单（图片文档直取原文件，PDF/OOXML 提取内嵌图），每张图带短时效访问 URL |
| `collect_qualifications` | 可见部门文档图片逐张视觉判断，归集结构化资质清单（同名称+机构跨文档去重） |

权限模型：所有工具经服务层做 路径 → 部门 → 可见性 校验，越权抛错；vendor 跨租户全量可见**仅在 `DOCSPACE_VENDOR_FULL_ACCESS=true` 时生效**（默认受限代管下厂商不提供 MCP key），其余角色按部门收窄。

### 普通用户注册与 MCP 配置

普通用户站点独立于管理后台：本机 `http://127.0.0.1:54933/register`。填写邮箱、手机号、密码并选择一个部门，超管或所属部门管理员在「用户管理 → 注册审核」批准后，用户可登录查看并复制自己的 MCP JSON。用户端没有文档或管理接口；MCP 继续按实际部门和共享区授权。首期不发送邮件/短信、不做联系方式验证，忘记密码或申请被拒绝时联系管理员。

后台直接开户仅限超管创建部门管理员；普通用户统一通过申请审核，账户类型不提供任意切换。管理员密码用于后台登录，普通用户密码用于个人 MCP 配置站点，后台密码接口拒绝修改普通用户密码。

部署配置见 [注册与密钥升级说明](docs/account-registration.md)。旧版 API Key 在 m19 升级时统一重新生成一次，需更新原客户端；停用账号不启用、无密钥或已删除账号不自动发钥。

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
| RapidOCR (ONNX Runtime) | 1.2.3 | 本地 OCR（模型随 wheel 分发，约 100MB） |
| onnxruntime | 1.29.0 | RapidOCR 推理运行时（与 RapidOCR 版本锁定，保证本地/云端一致） |

> 调试模式下后端运行在端口 54930，前端 Vite 运行在端口 54931（`/api` 代理到后端）。用户自行启动前后端服务。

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

> 正式部署对外端口 54930（nginx，可用 `DOCSPACE_PORT` 修改），MySQL/MinIO 仅容器内网不对外暴露。镜像升级后重启容器即自动完成数据库升级（`scripts.upgrade` 幂等执行）。


## 二、部署

### 2.1 开发机直跑

**系统依赖**（M2/M3 引入）：`ripgrep`（search）、`poppler-utils`（提供 `pdfimages` 提取 PDF 内嵌图片和 `pdftoppm` 渲染 PDF 页）、LibreOffice（doc/ppt/xls 老格式转换 + emf/wmf 矢量图转位图）、`libcairo2`（可选，svg 原尺寸转 PNG 的 cairosvg 后端；缺失时自动退回 LibreOffice）：

```bash
sudo apt install ripgrep poppler-utils libreoffice-writer libreoffice-calc libreoffice-impress libcairo2
```

macOS 的 PDF 工具使用 `brew install poppler` 安装；用 `pdfimages -v` 检查是否可用。
生产镜像已在 `deploy/Dockerfile` 中安装 `poppler-utils`，无需额外手动安装。

手动归集任务每 15 秒更新心跳，超过 5 分钟无心跳才被标记失败。启动、查询进度和
再次发起归集都会回收过期任务，其他副本运行中的任务会保留。多副本部署时只在
一个副本上设置 `DOCSPACE_BACKGROUND_JOBS=true` 运行 QA 定时清理；各副本的用量
落库、配置同步和归集心跳始终运行。

**基础设施 + 初始化 + 启动**：

```bash
docker compose up -d                       # 启动 MySQL + MinIO（无 Docker 时也可用已有实例，见 .env）
```

**统一启动（推荐）**：端口固定 54930 段（后端 54930 / 前端 54931），一套流程：

```bash
bash scripts/dev_start.sh start      # 一键启动前后端（依赖检查 → 健康检查 → 输出访问地址）
bash scripts/dev_start.sh restart    # 完整重启（先停后启，端口不变）
bash scripts/dev_start.sh stop       # 停止
bash scripts/dev_start.sh status     # 查看状态
```

手动启动（等价于脚本内部步骤）：

```bash
pip install -r requirements.txt
PYTHONPATH=src python -m scripts.init_db    # 建表 + 演示数据（打印 API key 与初始超管用户名；密码见 .env，不回显）
PYTHONPATH=src python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md

PYTHONPATH=src uvicorn docspace.main:app --port 54930  # 启动后端（MCP + 后台 API；调试环境固定 54930，见 2.0 版本表）
cd web && npm run dev                       # 启动前端（54931，/api 代理到后端 54930；端口已写进 vite.config.js）
```

> `PYTHONPATH=src` 仅为未安装包时能导入 `src/` 下的 `docspace`；scripts 脚本内部已自行加入 `src` 到 `sys.path`。

### 2.2 Docker 交付包（私有化部署）

```bash
cd deploy
cp .env.example .env        # 修改所有 CHANGE_ME_STRONG 强密码（必填，缺项 compose 直接报错）
docker compose up -d --build
```

- **MCP 端点**：`http://<服务器>:54930/mcp`（Bearer API key；54930 对外只暴露 MCP + `/assets`）
- **管理后台**：`http://127.0.0.1:54932`（默认仅绑宿主机回环；远程用 `ssh -L 54932:127.0.0.1:54932 <服务器>` 后访问 `http://localhost:54932`；确需公网直连改 `DOCSPACE_ADMIN_PORT=0.0.0.0:54932` 并配 nginx IP 白名单）
- MinIO 控制台：`http://<服务器>:9001`

> **安全说明（弱口令治理）**：管理后台与 MCP 已拆到不同端口——后台不再与 MCP 同端口暴露公网。
> **重要**：部署后务必在 `deploy/.env` 中将 `DOCSPACE_PUBLIC_BASE_URL` 设置为服务器对外可访问的地址（如 `http://your-server-ip:54930`）。
> 图片签名 URL 从该地址生成，默认 `127.0.0.1` 会导致客户端获取不到图片。

首次初始化（容器内）：

```bash
docker compose exec docspace python -m scripts.init_db   # 建表 + 演示数据（打印 API key 与初始超管用户名）
```

> 生产建议自行建库与账号，演示数据仅用于验证。
> 初始账号配置驱动：超管 `DOCSPACE_SEED_ADMIN_USERNAME/PASSWORD`（默认 `ry19`），厂商 `DOCSPACE_SEED_VENDOR_USERNAME/PASSWORD`（默认 `tzdx`，明文存配置便于找回）；数据库只存 argon2 哈希。
> 存量库若仍是旧版弱口令账号（`admin` / `vendor_ops`），执行 `python -m scripts.reset_admin` / `python -m scripts.reset_vendor` 改名 + 重置密码（幂等）。
> 后台登录账号可在右上角自助「修改密码」。

**内部结构**（了解即可）：多阶段镜像（node 构建前端 → python 后端 + nginx）；容器内 nginx 双 server——公网 80 只代理 `/mcp`（长连接）与 `/assets/`，管理后台 SPA + `/api/`（不限请求体大小，支持文件夹批量上传）在 8081，由 compose 映射到宿主机回环 54932。启动时 entrypoint 自动等 MySQL 就绪 → 执行 `scripts.upgrade`（幂等建表/补列）→ 起 uvicorn + nginx，**镜像升级后重启容器即完成数据库升级**。数据落在三个命名卷（mysql_data / minio_data / views_data），重装容器不丢数据。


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
curl -I http://127.0.0.1:54930/ | head -1   # 期望 HTTP/1.1 200

# 6. 验证 MCP 端点
curl -s -X POST http://127.0.0.1:54930/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "Authorization: Bearer <你的API_KEY>" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"verify","version":"1"}}}'
```

**增量更新注意事项**：
- `docker compose up -d --build` 会自动重建镜像并启动；entrypoint 内的 `scripts.upgrade` 是幂等的，会自动补建新表/补列。
- 旧数据不会丢失（MySQL/MinIO/views 数据在三个命名卷中，重建容器不丢数据）。
- 如果 `.env` 有新增配置项（如 `DOCSPACE_LLM_MODEL`），需手动编辑 `deploy/.env` 追加（见下方配置项表）。
- 前端会随镜像重建自动更新（nginx 托管的静态文件在 `web/dist/` 中，构建时打包进镜像）。
- **`DOCSPACE_PUBLIC_BASE_URL` 务必改为服务器对外地址**：Cloud 部署后图片签名 URL 从该地址生成，默认 `http://127.0.0.1:8000` 会导致客户端获取不到图片。正确示例：`DOCSPACE_PUBLIC_BASE_URL=http://your-server-ip:54930`

#### OCR 环境一致性核验

项目 OCR 用本地 RapidOCR（模型不联网下载、随 pip 包分发，已锁定版本 `rapidocr_onnxruntime==1.2.3` + `onnxruntime==1.29.0`）。本地 WSL 与云服务器 Docker 是否为同一套 OCR，按三层对比：

**1. 包版本**（最关键，模型随包走）
```bash
# 云服务器（容器内）
docker exec <容器名> pip show rapidocr_onnxruntime onnxruntime
# 本地 WSL
.venv/bin/pip show rapidocr_onnxruntime onnxruntime
```
两侧都应显示 `rapidocr_onnxruntime 1.2.3`、`onnxruntime 1.29.0`。

**2. 模型文件 md5**（排除同版本但文件损坏/被覆盖的极端情况）
```bash
# 云服务器
docker exec <容器名> sh -c 'md5sum /usr/local/lib/python3.13/site-packages/rapidocr_onnxruntime/models/*.onnx'
# 本地 WSL
md5sum .venv/lib/python3.13/site-packages/rapidocr_onnxruntime/models/*.onnx
```
三个模型文件（`ch_PP-OCRv3_det` / `ch_PP-OCRv3_rec` / `ch_ppocr_mobile_v2.0_cls`）两侧 md5 应完全一致。本地基准值：
- `ch_PP-OCRv3_det_infer.onnx` → `f3b6ff552124995842242f6dac1afde3`
- `ch_PP-OCRv3_rec_infer.onnx` → `ed1abe13869a3a7a036c0b3819c6f642`
- `ch_ppocr_mobile_v2.0_cls_infer.onnx` → `c99c6bfc2df6544427ad3c7c85feab36`

**3. 业务代码一致**：确认容器内 `src/docspace/ocr.py`、`src/docspace/vision.py` 与本地一致（涉及 OCR/归集逻辑的改动需 `docker compose up -d --build` 重新构建镜像才会包含）。

> 因 `requirements.txt` 已锁定版本，重建镜像后云服务器与本地默认装同一版本模型；若历史镜像构建于锁版本之前，按第 2 步 md5 比对可发现差异。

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
# PYTHONPATH=src uvicorn docspace.main:app --port 54930

# 5. 重建前端（用户自行操作）
cd web && npm run build  # 或 npm run dev 热更新
```


### 2.4 配置项（全部 `DOCSPACE_` 前缀，读 `.env`）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `DOCSPACE_DB_URL` | mysql+pymysql://docspace:docspace@localhost:3306/docspace | 数据库连接（交付模式由 compose 注入） |
| `DOCSPACE_MINIO_ENDPOINT` / `_ACCESS_KEY` / `_SECRET_KEY` / `_SECURE` | localhost:9000 / docspace / docspace123 / false | 对象存储 |
| `DOCSPACE_MINIO_BUCKET` / `_KEY_PREFIX` | 空 / 空 | 指定共享桶时按 `前缀/t{租户ID}/` 存储；留空沿用每租户独立桶，备份遵循相同范围 |
| `DOCSPACE_USE_LOCAL_STORAGE` | false | true 时原文件落本地目录（无 MinIO 环境/测试用） |
| `DOCSPACE_VIEWS_DIR` | .views | 可读视图文件目录 |
| `DOCSPACE_ADMIN_SECRET` | dev 默认值 | 管理后台 JWT 签名密钥，**生产必须覆盖** |
| `DOCSPACE_VISION_BASE_URL` / `_API_KEY` / `_MODEL` | 空 / 空 / qwen-vl-max | describe 视觉 API（OpenAI 兼容端点，不配置则 describe 返回降级提示） |
| `DOCSPACE_LLM_BASE_URL` | （空） | LLM 文本模型 API 端点；留空则复用 `DOCSPACE_VISION_BASE_URL` |
| `DOCSPACE_LLM_API_KEY` | （空） | LLM 文本模型 API Key；留空则复用 `DOCSPACE_VISION_API_KEY` |
| `DOCSPACE_LLM_MODEL` | qwen-plus | LLM 文本模型名（用于资质库归集文本判断） |
| `DOCSPACE_PUBLIC_BASE_URL` | http://127.0.0.1:54930 | 资源访问通道（`/assets/` 签名 URL）的对外基础地址（交付部署必须改为对外地址） |
| `DOCSPACE_LOCAL_STORAGE_DIR` | .local_storage | 本地存储目录（`USE_LOCAL_STORAGE=true` 时原文件落盘位置） |
| `DOCSPACE_TEXT_MODEL` | qwen-vl-max | 资质库归集文本判断模型（旧配置项，已由 `DOCSPACE_LLM_MODEL` 替代，保留向后兼容） |
| `DOCSPACE_MAX_READ_LINES` | 1000 | MCP `read` 工具单次返回行数硬上限 |
| `DOCSPACE_MAX_SEARCH_RESULTS` | 50 | MCP `search` 工具单次返回命中数硬上限 |
| `DOCSPACE_MAX_RETURN_BYTES` | 524288 | MCP 工具返回体积兜底（超限截断最大字段，512KB） |
| `DOCSPACE_QUALIFICATION_RECHECK_MODE` | ocr | 资质归集多图页复核模式：`ocr`（默认，OCR 逐图识别）/ `vlm`（VLM 逐图判断）/ `off`（旧逻辑取最大图） |
| `DOCSPACE_QUALIFICATION_VLM_FALLBACK` | false | 资质归集 VLM 兜底开关：false（默认，OCR/LLM 判断无结果直接跳过不调 VLM）/ true（兜底调 VLM，费钱） |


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
| get_collect_status 补充 | 缺失补全 | admin.py 引用了 recollect_async 和 get_collect_status 但 qualifications.py 未实现（上一轮遗漏）。已补充完整实现 |
| VLM 兜底禁用 | 新功能 | config.py 新增 qualification_vlm_fallback 配置项（默认 false），守卫资质归集全链路 4 处 VLM 调用（单图兜底/多图 OCR 兜底/多图 VLM 模式/手动上传兜底）；admin.py 接口读写 + Settings.vue 前端开关 |


## 待优化项

- （多模态回答已随 M10 完成：图片文档可读可问答、内嵌图提取工具化、问答附带图片 URL、后台全量展示；agent 侧渲染不做——要素可触达即可）

---

## 六、测试

开发分层与质量门禁见 [开发与验收约定](docs/development-standards.md)。默认测试入口为真实远端集成测试，不运行历史 SQLite 测试。

```bash
.venv/bin/python scripts/check_quality.py
.venv/bin/python -m mypy
npm --prefix web run check:ui
PYTHONPATH=src:. .venv/bin/python -m pytest -q
```

```bash
python -m pytest            # 全量（当前 208 passed；conftest 强制本地存储，无需 MySQL/MinIO）
cd web && npm run build     # 前端构建（zip 进 dist）
```

---

> 各里程碑的详细冒烟验证记录已移至 [docs/冒烟验证记录.md](docs/冒烟验证记录.md)。

> AI生成

# 多模态通道与图片 VLM 化方案（图片全链路打通）

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 开发执行：待定
> 前置：M8 已交付图片提取（`extract_images`）与资质归集（`collect_qualifications`），图片字节在对象存储 `assets/{doc_id}/{index}.{ext}`，`url` 字段返回 None 预留
> 目标：打通 4 条图片需求（图片文档可读可问答 / 内嵌图提取 / 问答展示图片 / 写作插资质图）的全部缺口

## 1. 需求图景（2026-08-17 起累计）

| # | 需求 | 现状 | 本期 |
|---|---|---|---|
| 1 | 图片格式文档（png/jpg）上传后可读可问答 | pending，只提示走 describe | ✅ 上传即 VLM 转述 |
| 2 | 文档内嵌图片提取（证书/执照/图表） | ✅ M8 已完成（服务层） | ✅ 暴露为 MCP 工具 |
| 3 | 多模态回答：问答中展示图片 | ❌ url 返回 None | ✅ URL 访问通道 |
| 4 | 写作 skill 插资质图：agent 获取资质图片 | ⚠️ 清单已归集，agent 拿不到图 | ✅ URL 通道 + 工具化 |

用户拍板：**①②③④ 全做**（④ = 管理后台图片展示：文档预览 + Q&A 页渲染）；agent 侧渲染**不做**（2026-08-18 三轮澄清：agent 方渲染不用做、一切要素可触达即可，管理后台该做还是要做）；图片文档**上传时即转述**（不惰性）。

## 2. 决策记录

| # | 决策 | 理由 |
|---|---|---|
| D1 | 资源访问通道 = 后端签名 URL（HMAC token）端点，非 MinIO 直连/presigned | MinIO 不对外；浏览器 `<img>` 无法带 header，URL token 是唯一通用形态；presigned 依赖 MinIO 公网可达且租户桶隔离不可控 |
| D2 | 新增 2 个 MCP 工具：`get_images` / `collect_qualifications`（8 → 10） | M8 能力纯服务层，agent 不可达；薄封装 + 审计 |
| D3 | 图片文档**与文档内嵌图**均上传时即 VLM 转述（固定转述 prompt + VisionCache，顺序执行） | 用户拍板（图片文档、内嵌图全量）；read 永远有内容，search 可搜（**含图内文字**，如证书编号）；固定 prompt 缓存命中避免重复烧钱 |
| D4 | 转述文本来源标注新值 `source_type="vision"` | 诚实来源（P5）：视觉模型解读非原文，与 native_text/extracted 区分 |
| D5 | 转述失败/视觉未配置 → 文档保持 pending，不阻断上传 | 对齐「解析失败不丢原文件」既有原则 |
| D6 | 存量待转述（pending 图片文档 + 含未转述内嵌图文档）：`scripts/transcribe_images` 手动批量补转述（幂等，只补未转述） | 用户选上传即转述，存量不自动烧 API，提供显式命令 |
| D7 | 内嵌图转述段落**插入所属页末尾**（ReadableView 页行范围内），标注「视觉模型解读非原文 + 图片索引/格式」 | read(page) 页语义完整（页文本 + 该页图转述）；转述在 ingest 组装时拼入，**不后补改行号**（视图行号架构不动）；search 扫视图文件天然覆盖图内文字 |
| D8 | 单张图转述失败/视觉未配置 → 该图段落标注跳过（提示可用 describe/get_images 看原图），**不阻断上传**；纯图文档（png/jpg 单图）视觉未配置 → 保持 pending | 对齐「解析失败不丢原文件」；文档有文本则文本可读，不应整文档降级 |
| D9 | `find_qa` 返回附带引用文档的图片 URL 列表 | 问答展示图片的接口兼容（agent 一次调用拿「答案 + 图」，展示由 agent skill 完善）；改动极小（查 document_assets + 签发 URL） |
| D10 | **管理后台全做图片展示**（文档页预览 + Q&A 页图片渲染）；**agent 侧渲染不做**（要素可触达即可，展示由 agent skill 完善） | 用户澄清（2026-08-18 三轮定稿）：核心边界 = agent 方渲染不用做、一切要素 agent 可触达；管理后台该做还是要做 |

## 3. 技术设计

### 3.1 资源访问通道（D1）

```
GET /assets/{tenant_id}/{doc_id}/{index}.{ext}?token=<HMAC 签名>
```

- **签发**（`services.asset_url(session, user, doc_id, index)`）：`_resolve_doc` 校验可见性 + 资产存在 → `token = HMAC-SHA256(admin_secret, f"{path}:{expiry_ts}")`，有效期 **10 分钟**，URL 参数携带
- **校验**（`services.verify_asset_token`）：token 时效 → 路径匹配 → 资源存在 → 从对象存储读字节返回（Content-Type 按 mime）
- **挂载**：主应用根路由 `app.get("/assets/...")`；**AuthMiddleware 对 `/assets/` 显式放行**（token 自带鉴权，不走 MCP Bearer 也不走后台 JWT）
- 现有 `extract_images` / `collect_qualifications` 返回的 `url` 字段改为 `asset_url(...)` 签发的完整 URL

### 3.2 MCP 工具化（D2）

| 工具 | 参数 | 返回 | 备注 |
|---|---|---|---|
| `get_images` | `path`, `refresh=false` | `{"path", "images": [{index, page, format, size_bytes, mime, url}]}` | 薄封装 `extract_images`；`refresh=true` 重建（对齐既有重建语义）；URL 已按调用者可见性签发 |
| `collect_qualifications` | `refresh=false` | `{"qualifications": [{name, institution, categories, summary, sources, images: [url...]}]}` | 薄封装 `collect_qualifications`；每条资质附来源文档路径（P5 复核）+ 图片 URL 列表 |

- 走 services 层权限校验（`_resolve_doc` / `_visible_departments`），越权抛 PermissionError
- 审计由 AuditMiddleware 通用 JSON-RPC 记录（action=tools/call，自动留痕）

**find_qa 增强（D9）**：`find_qa` 返回的每个 match 附加 `images: [url...]`——命中问答对引用的文档（doc_ids，已过可见性校验）查 document_assets → 签发 URL 列表；无资产 → 空列表。接口兼容「问答展示图片」：agent 一次调用拿答案 + 图，展示由 skill 完善。

### 3.3 上传即 VLM 转述（D3/D4/D5/D7/D8）——图片文档 + 内嵌图全量

**图片文档**（`IMAGE_FORMATS`：png/jpg/jpeg/webp/gif/bmp/tiff）：

- **pipeline 新增 image handler**：原文件字节 → 调 VLM → `Extraction`（文本 = 转述内容）→ 写视图文件 + ReadableView（`source_type="vision"`，confidence 低值）

**文档内嵌图**（PDF/docx/pptx/xlsx/doc/ppt/xls，提取能力 M8 已实现）：

- **视图融合**：ingest 组装视图文件时——解析文本页（现有管线）→ 提取内嵌图（pdfimages / zipfile 解包，M8 逻辑复用）→ 逐张转述 → 按页拼装：每张图在第 N 页 → 该页文本末尾追加转述段落：

```markdown
（本页图片 {index} 转述——视觉模型解读，非原文，关键信息请查看原图）
转述内容…（固定转述 prompt 输出：全部文字 + 结构化描述 + 待核实标注）
```

- 转述失败（API 报错/图超限）→ 该图段落标注「转述失败，可用 describe/get_images 查看原图」，文档仍 ready；视觉 API 未配置 → 内嵌图段落标注跳过（文档文本可读），纯图文档保持 pending（D8）
- **顺序执行**（每图一次 VLM 调用）；100 张级文档上传耗时分钟级（可接受，用户拍板全量）；并发优化留后续
- 重复上传/重建幂等：固定转述 prompt + VisionCache 命中，重写视图不重复烧钱
- **转述 prompt**（固定常量，VisionCache key 的一部分）：

```
你是文档内容转述助手。这是文档《{path}》的图片内容。请输出：
1. 图中全部可见文字（逐行/逐段原样输出）
2. 图像内容结构化描述（对象/场景/图表/数据/表格）
3. 不确定的内容标注「待核实」，禁止编造
```

- **链路**：复用 `vision.py` API 调用骨架（httpx + OpenAI 兼容端点 + 配置降级）新增 `vision.transcribe_image(doc, data, mime)`；缓存用既有 VisionCache（租户/文档/页/prompt hash，图片文档固定 page=1）
- **降级**：视觉未配置 / API 失败 / 图超限 → 文档保持 pending（read 提示走 describe），原文件保留，上传不中断
- **大图**：沿用 describe 直传逻辑（当前无压缩层），API 拒绝 → 降级 pending + 提示；不新增 Pillow 依赖

### 3.4 存量补转述（D6）

`scripts/transcribe_images`（幂等）：扫描租户内 **pending 图片格式文档 + 含未转述内嵌图的文档**（document_assets 有记录但视图无转述段落）→ 逐文档转述（走同一链路 + 缓存）→ 重写视图文件 → 只处理未转述的；打印进度与失败列表。

### 3.5 职责边界（D10）：管理后台全做，agent 渲染归 agent

用户澄清（2026-08-18 三轮定稿）：**管理后台图片展示全做**（后台是产品一部分）；**agent 侧渲染不做**——确保一切要素（图片 URL、转述文本）agent 可触达即可，展示由 agent skill 完善。

**管理后台**：
- **后台 API**：`GET /api/admin/docs/{id}/assets`（JWT + 可见部门过滤）→ 资产清单含 `asset_url` 签发的 URL
- **文档管理页预览面板**：图片格式文档（png/jpg）选中 → 预览原图 + 转述文本视图；普通文档 → 预览内嵌图列表（缩略图网格，点击放大）
- **Q&A 页**：问答对行内展示引用的文档图片（doc_ids → assets → 缩略图）

**agent 侧（只触达，不渲染）**：URL 通道（3.1）+ MCP 工具返回 URL（3.2）+ `find_qa` 附带 URL（D9）——拿到 URL 自行下载/展示（curl / skill 完善）。

## 4. 测试计划

| 组 | 用例 | 覆盖 |
|---|---|---|
| T1 通道 | 4 | token 签发/访问 200；过期 403；篡改 403；不可见部门签发拒绝 |
| T2 工具 | 5 | get_images 清单含可用 url（GET 200）；collect_qualifications 含图片 url；越权 PermissionError；refresh 重建；审计留痕 |
| T3 转述 | 8 | 上传 png → read 返回转述文本（mock VLM）；source_type=vision + 标注；VisionCache 命中不重复调用；视觉未配置 → pending 降级；search 命中转述文本；**PDF 内嵌图 → read(该页) 含图转述段落 + search 命中图内文字（mock 返回证书编号）；单图转述失败 → 段落标注跳过且文档仍 ready；内嵌图文档视觉未配置 → 段落跳过但文本可读** |
| T4 存量 | 2 | transcribe_images 幂等（只补未转述）；失败列表打印 |
| T5 find_qa 增强 | 3 | 命中问答对（引用文档含资产）→ match 附带图片 url（GET 200）；引用文档无资产 → 空列表；越权（不可见文档的问答对不命中，沿用既有） |
| T6 后台展示 | 4 | `/api/admin/docs/{id}/assets` 权限（可见返回 200、越权 403）；前端构建通过；文档页预览渲染（原图 + 缩略图网格）；Q&A 页问答对图片渲染 |
| 回归 | 全量 | `python -m pytest`（当前 152 passed 无回归） |

## 5. 安全与边界

- URL token 短时效（10 分钟）+ HMAC（密钥 = `DOCSPACE_ADMIN_SECRET`，生产必改）；不暴露 MinIO 裸地址
- 转述文本属「模型解读」非原文：P5 标注 + 关键信息（金额/日期/条款/编号）回读原图核对——图片 URL 通道同时为「人工/agent 核对原图」提供路径
- 成本：每张图片文档上传 = 1 次 VLM 调用；VisionCache 命中避免重复；存量靠显式命令，不自动批量
- 文档内嵌图（PDF/docx 提取）**不做** VLM 转述——只提供 URL 展示（图片问答对它们走 describe，维持现状）

## 6. 坑位记录（预计，实施时验证）

- `/assets/` 必须在 AuthMiddleware 显式放行（否则被 MCP Bearer 校验拦截）；放行面只限 `/assets/` 前缀
- ReadableView.source_type 若存在枚举校验需 `scripts/upgrade` 放宽（新值 `vision`）
- 上传链路 ingest 内同步调 VLM：增加单图上传耗时（网络往返，可接受）；失败不阻断（try/except 包裹）
- `asset_url` 过期（10 分钟）：agent 侧 URL 过期后重新调用工具（get_images / collect_qualifications / find_qa）拿新 URL，接口幂等不额外开销；后台预览面板页面刷新时重新拉 `/api/admin/docs/{id}/assets` 拿新 URL，不做前端续签

## 7. 范围外（本期不做）

- ~~OCR（PaddleOCR）——VLM 转述替代，永不引入~~ → **R3 修订（2026-08-18）**：引入 RapidOCR（轻量 OCR，ONNX Runtime，与 VLM 分层——OCR 管文字层（上传全自动、本地秒级免费）、VLM 管语义层（describe/资质判断/手动深度解析按需）；PaddleOCR 本体不引入（镜像体积），详见 `2026-08-18-ocr-vlm-hybrid-design.md`
- 视频提取 / 音频转述（URL 通道仅覆盖图片资源）
- 图片直传 agent 文件系统——**已被 ① URL 通道覆盖**：agent GET 签名 URL → HTTP 下载到本地（curl 等）即可，服务端无「直传 agent」通道概念

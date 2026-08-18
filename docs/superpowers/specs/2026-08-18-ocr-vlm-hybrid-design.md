# OCR 文字层 + VLM 语义层方案（扫描件提速降本）

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 前置：R1/R2 已完成（208 passed）；本方案修订 R2 改动 3 修订（阈值逻辑）
> 背景：纯图扫描文档 VLM 转述慢（每图一次网络调用，分钟级）且贵（逐图计费）；用户决策：引入 RapidOCR 与 VLM 分层配合（2026-08-18 确认，引擎 RapidOCR + 模式「OCR 为主、VLM 按需」）

## 1. 需求图景

| 痛点 | 现状（R2） | 本期（R3） |
|---|---|---|
| 扫描件 VLM 转述慢 | 每图一次 VLM 调用，分钟级 | OCR 本地秒级 |
| 成本 | 逐图计费 | OCR 免费，VLM 仅按需触发 |
| 可读可搜 | 依赖 VLM 转述文本 | OCR 文字直接进视图，rg 天然可搜 |

## 2. 决策记录

| # | 决策 | 理由 |
|---|---|---|
| D1 | OCR 引擎 = RapidOCR（`rapidocr_onnxruntime`，PaddleOCR 同源模型 + ONNX 推理） | 用户拍板；中文效果接近 PaddleOCR、体积 ~100MB 不膨胀交付镜像；**PaddleOCR 本体仍不引入** |
| D2 | 配合模式 = OCR 为主、VLM 按需 | 用户拍板；上传成本 ≈ 0 |
| D3 | 上传全自动 OCR：图片文档 + 扫描 PDF + 内嵌图 | 免费快，阈值失去意义——**R2 阈值逻辑（`TRANSCRIBE_MAX_FILES/IMAGES` + 预数判定）移除** |
| D4 | VLM 保留三处：`describe`（按需）、`collect_qualifications`（资质判断）、手动「深度解析」 | 语义理解 VLM 不可替代；按需触发不烧钱 |
| D5 | `source_type` 新值 `"ocr"`，视图标注「OCR 提取，非原文」 | P5 诚实：OCR 也是机器提取，手写/模糊会错，关键信息核对原图 |
| D6 | 手动「深度解析」复用 `transcribe_image`（VLM 链路保留不删） | 复杂图/图表/需要结构化描述时用户主动触发 |
| D7 | 存量 pending 扫描件：`scripts/ocr_images` 补 OCR（幂等）；`transcribe_images` 保留为深度解析批量 | 对齐存量补处理惯例 |
| D8 | 测试 monkeypatch RapidOCR（CI 无模型/系统依赖） | 环境一致性；OCR 依赖缺失时文档保持 pending + 提示（降级与视觉未配置同构） |

## 3. 技术设计

### 3.1 依赖与部署

- `pip`：`rapidocr_onnxruntime`（CPU，ONNX Runtime）
- 系统：libgomp（ONNX Runtime 运行库）→ `deploy/Dockerfile` 加装；requirements 加包
- **单例初始化**：首次调用加载模型（~100MB），之后进程内复用（避免每文档重载）
- 视觉 API 未配置时：OCR 链路不受影响（本地能力，比 VLM 降级更硬）

### 3.2 上传链路（替换 R2 阈值判定）

- **图片文档**（`IMAGE_FORMATS`）：原图 → RapidOCR → `Extraction`（source_type="ocr"）→ 视图文件 + ReadableView
- **扫描 PDF**：pdfimages 抽页图（M8 逻辑复用）→ 逐页 OCR → 每页文字按页行范围拼入（**视图行号架构不变**）
- **内嵌图**（PDF/docx/pptx/xlsx）：OCR 文字段落拼入所属页末尾（对齐 D7 格式：标注「OCR 提取，非原文，关键信息核对原图」+ 图片 index/format）——证书编号等文字可搜
- doc/ppt/xls 老格式：LibreOffice 转换后同源处理
- 单图 OCR 失败 → 该图段落标注「OCR 失败，可用 describe 查看原图」，文档仍 ready（对齐 D8 降级）

### 3.3 VLM 语义层（保留）

| 入口 | 行为 | 变化 |
|---|---|---|
| `describe` | 按需视觉理解 | 无 |
| `collect_qualifications` | 资质归集（judge_qualification VLM） | 无 |
| 手动「深度解析」（`POST /api/admin/docs/transcribe`，R2 已实现） | 逐文档 VLM 转述（processing + 轮询 + 幂等） | **语义保留，按钮文案改「深度解析」**；skipped 逻辑（无资产无内嵌图跳过）沿用 |

### 3.4 来源标注

- `ReadableView.source_type` 新值 `"ocr"`：与 vision 同为「机器提取非原文」，但 OCR 是确定性文字提取（P5 标注力度可轻于 vision，仍要求核对关键信息）
- search 扫视图文件天然覆盖 OCR 文字

### 3.5 存量

- `scripts/ocr_images`（幂等）：扫描 pending 图片文档 + 含未 OCR 内嵌图的 ready 文档 → OCR → 重写视图；打印进度与失败列表
- `scripts/transcribe_images` 保留（语义 = 深度解析批量，VLM）

## 4. 测试计划

| 组 | 用例 | 覆盖 |
|---|---|---|
| T12 OCR | 5 | 图片文档上传 → ready + source_type=ocr + 文字可搜（mock RapidOCR 返回固定文本）；扫描 PDF 页范围正确（mock 每页不同文本）；内嵌图 OCR 段落入所属页 + search 命中编号；单图失败段落标注、文档 ready；视觉未配置不影响 OCR |
| T13 深度解析 | 3 | 手动深度解析 → VLM 段落追加（mock transcribe_image）；幂等（已有转述段落跳过）；无资产文档 skipped 提示 |
| T14 存量 | 2 | ocr_images 幂等（只补未 OCR）；失败列表打印 |
| T15 回归 | 全量 | 阈值逻辑移除后原阈值测试改写为 OCR 断言；208 用例全绿 + 前端构建 |

## 5. 验收标准

| # | 检查 | 通过标准 |
|---|---|---|
| V13 | OCR | 上传扫描件秒级就绪、可读可搜；来源标注 OCR；视觉 API 未配置时链路可用 |
| V14 | 深度解析 | 手动按钮 → VLM 段落追加；幂等；skipped 提示 |
| V15 | 回归 | pytest 全量（≈ 208 + T12–T14 ≈ 218）+ 前端构建通过 |

## 6. 边界（本期不做）

- PaddleOCR 本体 / GPU 加速——镜像体积，CPU 足够
- 手写体识别效果依赖 RapidOCR 模型，不做自训练
- 复杂版面（表格/多栏）OCR 顺序可能乱——深度解析（VLM）兜底，不自动升级
- 上传 OCR 并发——顺序执行维持

## 7. 坑位记录（实施时验证）

- RapidOCR 单例：模块级缓存模型实例，避免每文档重载（首次 ~数秒可接受）
- CI 无模型/系统依赖：测试 monkeypatch OCR 调用；OCR 依赖缺失时文档 pending + 提示（与视觉未配置同构的降级路径）
- 扫描 PDF 页图抽取复用 M8 `_extract_pdf_images` 逻辑（pdfimages -j -png + `-list` 关联页码）
- 阈值常量移除前确认无其他引用（`TRANSCRIBE_MAX_FILES/IMAGES`、`count_images_in_doc` 仅上传链路用，R2 已验证）；原 `test_transcribe_threshold.py` 阈值用例改写为 OCR 用例
- 视图行号架构不动：OCR 段落与转述段落同为「页末尾追加」，不后补改行号

## 8. 约束更新（完成后）

- 多模态方案 7.1「OCR（PaddleOCR）——永不引入」→ 修订为「引入 RapidOCR（轻量 OCR，与 VLM 分层：OCR 管文字、VLM 管语义）；PaddleOCR 本体不引入（镜像体积）」
- README 能力边界同步

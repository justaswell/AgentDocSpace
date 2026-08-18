# OCR 与 VLM 混合实施执行单 R3（reasonix）

> 日期：2026-08-18 ｜ 依据：`2026-08-18-ocr-vlm-hybrid-design.md`（决策 D1–D8）
> 范围：OCR 文字层接入（RapidOCR）+ 上传链路替换阈值判定 + 深度解析语义 + 存量补 OCR + 来源标注
> 前置：R1/R2 已完成（208 passed）；**本单修订 R2 改动 3 修订**（阈值逻辑移除，OCR 全自动）

## 改动 1：RapidOCR 接入

- `requirements` 加 `rapidocr_onnxruntime`（CPU）
- `deploy/Dockerfile` 加系统依赖 libgomp（ONNX Runtime 运行库）
- `src/docspace/ocr.py`（新建）：
  - 模块级单例：首次调用加载模型（~100MB），之后进程内复用
  - `ocr_text(image_bytes) -> str`：RapidOCR 识别返回文本（多行按行序拼接）
  - 依赖缺失/加载失败 → 抛异常，调用方走降级（文档 pending + 提示，与视觉未配置同构）

## 改动 2：上传链路替换阈值判定（修订 R2 改动 3）

- **移除** `TRANSCRIBE_MAX_FILES` / `TRANSCRIBE_MAX_IMAGES` / `count_images_in_doc` 及 admin.py 上传链路的 `auto_transcribe` 判定（确认无其他引用）
- **图片文档**（`IMAGE_FORMATS`）：pipeline image handler 改为原图 → `ocr_text` → `Extraction`（source_type="ocr"）→ 视图文件 + ReadableView
- **扫描 PDF**：复用 M8 `_extract_pdf_images`（pdfimages -j -png + `-list` 关联页码）→ 逐页 `ocr_text` → 每页文字按页行范围拼入（视图行号架构不动）
- **内嵌图**（PDF/docx/pptx/xlsx）：OCR 文字段落拼入所属页末尾（标注「OCR 提取，非原文，关键信息核对原图」+ 图片 index/format）
- 单图 OCR 失败 → 该图段落标注「OCR 失败，可用 describe 查看原图」，文档仍 ready
- 视觉 API 未配置：不影响 OCR 链路

## 改动 3：深度解析语义（VLM 保留）

- `POST /api/admin/docs/transcribe`（R2 实现）保留：processing + 后台线程 + 轮询 + 幂等 + skipped（无资产无内嵌图跳过）——语义 = 深度解析（VLM）
- `web/src/views/Docs.vue`：行内「解析」按钮文案改「深度解析」；多选按钮文案改「深度解析（N）」；显示条件不变（pending 且图片格式/含资产）
- `transcribe_image`（VLM）链路不删

## 改动 4：来源标注

- `ReadableView.source_type` 新值 `"ocr"`（确认无枚举约束，同 vision 处理）
- 视图段落标注 OCR 提取（非原文）；P5 标注力度对齐（关键信息核对原图）

## 改动 5：存量补 OCR

- `scripts/ocr_images.py`（新建，幂等）：扫描 pending 图片文档 + 含未 OCR 内嵌图的 ready 文档 → OCR → 重写视图；打印进度与失败列表
- `scripts/transcribe_images.py` 保留（语义 = 深度解析批量，VLM）

## 测试（新增 T12–T14 + 改写 T11）

| 文件 | 组 | 覆盖 |
|---|---|---|
| `tests/test_ocr.py` | T12 | 图片文档上传 → ready + source_type=ocr + 文字可搜（monkeypatch `ocr.ocr_text` 返回固定文本）；扫描 PDF 页范围正确（mock 每页不同文本）；内嵌图 OCR 段落入所属页 + search 命中编号；单图失败段落标注、文档 ready；视觉未配置不影响 OCR |
| `tests/test_deep_parse.py` | T13 | 深度解析 → VLM 段落追加（mock transcribe_image）；幂等（已有转述段落跳过）；无资产 skipped |
| `tests/test_ocr_images_script.py` | T14 | ocr_images 幂等（只补未 OCR）；失败列表打印 |
| `tests/test_transcribe_threshold.py` 改写 | T15 | 阈值用例移除 → OCR 用例（上传即 OCR 就绪）；确认阈值常量无引用 |

## 验收标准

| # | 检查 | 通过标准 |
|---|---|---|
| V13 | OCR | 上传扫描件秒级就绪、可读可搜；来源标注 OCR；视觉 API 未配置时链路可用 |
| V14 | 深度解析 | 手动按钮 → VLM 段落追加；幂等；skipped 提示 |
| V15 | 回归 | pytest 全量（≈ 208 + T12–T14 ≈ 218）+ `cd web && npm run build` 通过 |

## 完成后

- 与 R1/R2 产物一并提交（R1/R2 代码在工作区未提交）
- 多模态方案 7.1「OCR（PaddleOCR）永不引入」修订（→ RapidOCR + VLM 分层；PaddleOCR 本体不引入）
- README 能力边界同步（OCR 引入 + 深度解析语义）
- memory `pending-optimizations.md` 第 2 条标记完成（多模态已完成）

## 坑位记录（实施时验证）

- RapidOCR 单例模块级缓存，避免每文档重载（首次加载数秒可接受）
- CI 无模型/系统依赖：测试 monkeypatch `ocr.ocr_text`；依赖缺失时文档 pending + 提示（降级与视觉未配置同构）
- 扫描 PDF 页图抽取复用 M8 `_extract_pdf_images` 逻辑
- 阈值常量移除前确认无其他引用；原阈值测试改写为 OCR 断言
- 视图行号架构不动：OCR 段落与转述段落同为「页末尾追加」，不后补改行号

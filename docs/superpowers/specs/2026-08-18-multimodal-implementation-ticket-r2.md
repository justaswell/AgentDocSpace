# 多模态与后台补强执行单 R2（reasonix）

> 日期：2026-08-18 ｜ 依据：R1 执行单（改动 1–9 已完成，本会话验证）+ `2026-08-18-admin-batch-edit-design.md`（决策 D1–D11）
> 范围：改动 3 修订（阈值自动 + 手动批量）+ 改动 10（用户编辑 + 部门删除校验）+ 改动 11（文档批量操作）
> 前置：R1 已实施（改动 1–9，代码在工作区未提交）；本单在 R1 代码基础上做增量

## 改动 3 修订：上传 VLM 转述加阈值（修订 R1 改动 3）

- 自动阈值：单次上传**文件数 ≤10 且图片总数 ≤20** → 自动转述（现有链路不变）；超过 → 跳过 VLM 转述（文本提取照旧）
- 图片总数预数：图片文档 = 1 张/文件；PDF 用 `pdfimages -list` 计数；docx/pptx/xlsx 用 zipfile 数 media 条目（复用 M8 `_extract_pdf_images` / `_extract_ooxml_images` 逻辑，本地快操作）
- 超过阈值：图片文档保持 pending；普通文档文本照常 ready，内嵌图**不拼转述段落**（document_assets 提取照旧，转述跳过）
- 手动解析链路见改动 11；幂等沿用（VisionCache + 只转未转述）

## 改动 10：用户编辑 + 部门删除校验

- `src/docspace/admin.py`：
  - `delete_department`：新增 UserDepartment 检查 → 409「部门下还有 N 个用户，请先重新指派或删除用户」；文档检查文案带上数量（「部门下还有 N 篇文档」）
  - `patch_user` 扩展 `username` / `department_ids`：改名重名 409；部门校验复用 create_user（dept_admin 不可指定不可见部门 403、普通用户恰 1 个部门 400、共享区不可指定 400、超管不接收/不存储 UserDepartment）；`UserDepartment` 先删后插差异更新；role 权限沿用（仅超管/厂商可改角色）
- `web/src/views/Users.vue`：操作列加「编辑」按钮 → 弹窗复用新建（姓名 + 角色三态 + 部门三态），提交 PATCH；编辑超管部门控件只读「全部部门」；新建/编辑弹窗打开时重拉 `/departments`（新增部门后立刻可选）
- **依赖约束**：409 检查与编辑功能同批上线——只有 409 没有编辑时，部门下用户「删不掉也移不走」

## 改动 11：文档批量操作

- 单文件上传：Docs.vue 加普通 `<input type="file" multiple>` +「选择文件」按钮（与「选择文件夹」并排），走现有 pendingFiles/uploadBatch 流程（path = 文件名），零后端改动
- 多选删除：el-tree 加 `show-checkbox`（仅叶子勾选）→「批量删除（N）」按钮 + popconfirm → `POST /api/admin/docs/batch-delete` `{doc_ids}`：逐条复用单删全生命周期（对象存储 + 视图文件 + ReadableView + DocumentAsset + VisionCache + 审计），单条失败 try/except 不阻断，返回 `{"deleted": N, "failed": M}`
- 一键清空：「清空部门」按钮（当前筛选部门，未选部门时禁用）→ ElMessageBox 二次确认（部门名 + 文档数）→ `POST /api/admin/departments/{dep_id}/docs/clear`：可见性校验（`_visible_dept_ids`，越权 403）→ 批量删 → 返回 `{"deleted": N}`（空部门返回 deleted=0）
- 手动解析：行内「解析」按钮（status=pending 且为图片格式或含资产时显示）+ 多选「解析图片（N）」→ `POST /api/admin/docs/transcribe` `{doc_ids}`：可见性校验 → 无资产且无内嵌图文档跳过（返回提示，不报错）→ 其余置 `processing` → 后台线程逐文档转述（复用 scripts/transcribe_images 核心：转述 → 重写视图 → ready/failed）；幂等（VisionCache + 只转未转述）；`Document.status` 新值 `processing`（String(20) 无枚举约束，免 upgrade）
- 前端：检测到 processing 行时 3s 轮询 load()，全部非 processing 停止；processing 期间解析按钮禁用

## 测试（新增，沿用 R1 测试目录规范）

| 文件 | 组 | 覆盖 |
|---|---|---|
| `tests/test_user_edit.py` | T9 | patch_user 改名成功 / 重名 409；改部门（UserDepartment 差异更新）；dept_admin 指定不可见部门 403；普通用户 0/2 个部门 400；共享区指定 400；删部门有用户 409 / 无用户成功；删除后用户列表无孤儿 id |
| `tests/test_doc_batch.py` | T10 | batch-delete 多文档全生命周期清理；部分失败返回 deleted/failed；越权 403；clear 部门数量正确 / 空部门 deleted=0 / 越权 403；审计留痕 |
| `tests/test_transcribe_threshold.py` | T11 | 阈值内自动转述（mock VLM 调用计数 = 图片数）；超阈值降级（图片文档 pending、普通文档 ready 无转述段落、资产已提取）；手动解析 processing → ready；幂等不重复调用；无资产文档跳过提示；轮询数据正确 |

## 验收标准

| # | 检查 | 通过标准 |
|---|---|---|
| V9 | 用户编辑 | 部门新增/删除后用户可编辑重新指派；删部门 409 带数量；无孤儿关联；编辑超管部门控件只读 |
| V10 | 批量 | 单文件上传可用；勾选批量删除；清空仅当前部门 + 强确认；dept_admin 越权 403 |
| V11 | 解析策略 | 大批量上传不自动转述；行内/多选解析 → processing → ready 轮询可见；幂等；无资产文档跳过提示 |
| V12 | 回归 | pytest 全量通过（152 + T1–T11 ≈ 215）+ `cd web && npm run build` 通过 |

## 完成后

- 与 R1 产物一起提交（R1 代码在工作区未提交，一并验收后提交）
- README「待优化项」删除第 2 条（多模态回答已完成）；M9 记录补部门/用户拆分分页句；管理后台说明补用户编辑 + 批量能力句
- memory `pending-optimizations.md` 第 2 条标记完成

## 坑位记录（实施时验证）

- 手动解析线程：每线程独立 session（session_scope）；测试环境 sqlite 并发写锁 → 测试直接同步调用底层转述函数，不测线程本身
- 转述重写视图是「后补段落」场景：段落拼入所属页末尾（对齐多模态方案 D7），视图行号架构不动
- 批量删除循环单条失败不阻断整体（deleted/failed 分开返回）；清空确认文案带部门名 + 数量防误删
- 上传阈值判定在 ingest 内、VLM 转述环节之前：文本提取照旧，只跳转述

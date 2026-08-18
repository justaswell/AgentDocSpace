# llmwiki 知识库集成设计（A 方案：agent 编译 + 云端 _wiki 容器）

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 开发执行：reasonix

## 1. 背景与目标

**待优化项**：「引入 llmwiki 与「写文章」skill，让 agent 写作类任务可借助 llmwiki 知识库检索 + 写文章技能，产出高质量文档」。

**痛点**：docspace 通过 MCP 工具（list/stat/read/search/describe/find_qa/record_qa）暴露给客户 agent，问答效果依赖 agent 工具调用能力与 LLM 能力。引入 llmwiki 建立文档摘要、知识索引，加快检索速度。

**目标**：让客户能构建**部门级专题知识库**（llmwiki 形态：知识点页 + 索引 + 维护记录），agent 问答/写作时优先查知识库（免检索），原始文档只作水源。

**已排除方案**（决策记录）：服务端自动编译（B 方案）——效果不确定，不做没把握的事；知识库差异化不靠服务端预置模板——靠客户在弹窗显式配置 + 固化到 AGENTS.md。

## 2. 决策记录

| # | 决策 | 理由 |
|---|------|------|
| D1 | 知识库 = 云端 `部门/_wiki/` 文件夹，**部门级**（每个部门一个，互不可见） | 权限天然继承（同部门同权限），不需要跨部门过滤标记 |
| D2 | **agent 当编译器**（A 方案）：新增 `write_doc` 写回工具，客户 agent 配本地 llmwiki skill 构建知识库 | 服务端零智能改动，风险最低；LLM 成本算客户侧 |
| D3 | 管理后台《WIKI》按钮 → 弹窗填配置 → 生成**自包含提示词** → 管理员复制到本地 agent 执行 | 交付形态：提示词即最终产物，不依赖云端配置文件 |
| D4 | 配置流动：弹窗输入 → 填充提示词模板 → agent 执行时写入 `_wiki/AGENTS.md` 固化 | skill 原生机制（Ingest/Query 第一步都是读维护规则），一次配置长期生效 |
| D5 | 更新检测：agent 每次执行先对比（`list` 部门文档 path 集合 vs `_wiki` 更新日志），**增量摄取**；不区分"初始化/更新"提示词 | 实际使用中文档几乎不变（改 = 删+重传 → path 对比即可发现） |
| D6 | 差异化：分类框架 + 提炼内容 + 知识库主题，由管理员弹窗显式配置（默认值 = 官方 skill 模板），不设服务端多套模板 | 过度设计不做；默认备份 = 官方 skill 包可重新下载 |
| D7 | 读原文策略：信息足够不读；**关键信息（金额/日期/条款/编号）或不确定时回读原文核实**（并入现有 P5 来源谨慎规则） | 保留核实能力，防止提炼错误扩散 |
| D8 | 双轨交付：管理后台提供「下载适配版 skill」链接 + 未来客户端内置 | 防止客户不用官方客户端 |
| D9 | 管理后台文档页改造：树形目录 + 分页（10/页）+ 文件名模糊搜索 | 文档数增长后平铺不可用，与 llmwiki 正交，独立排期 |
| D10 | `write_doc` **仅允许写 `_wiki/` 前缀路径**（知识库写回专用通道） | 原始 md/txt 文档物理上不可被覆盖/注入；知识库全部文件（AGENTS.md/页面/索引/日志）本就在 `_wiki/` 下，零影响 |

## 3. 总体架构与用户旅程

```
┌─ 管理后台（云端）───────────────────────────────┐
│ 文档管理页《WIKI》按钮 → 弹窗：                   │
│   部门▾ / 主题 / 分类框架(默认官方) / 提炼要求(默认官方) │
│   → 生成自包含提示词 → 管理员复制                 │
│   → [下载适配版 llmwiki skill ⬇]                  │
└──────────────────────┬───────────────────────────┘
                       │ 提示词粘贴
┌──────────────────────▼───────────────────────────┐
│ 客户本地 agent（Claude Code 等，已配 docspace     │
│ MCP + 已装适配版 skill）                           │
│  ① list/read/search/describe 访问云端原始资料     │
│  ② 对比检查 → 增量摄取                            │
│  ③ 按配置 write_doc 写回 _wiki/（AGENTS.md、      │
│     知识点页、索引、更新日志）                    │
└──────────────────────┬───────────────────────────┘
                       │ 产出
┌──────────────────────▼───────────────────────────┐
│ 云端 部门/_wiki/（普通文档，权限与部门一致）        │
│  ├─ AGENTS.md          维护规则（配置固化）        │
│  ├─ 10-知识点库/<分类>/*.md                        │
│  ├─ 20-知识索引/（总索引/关键词索引）               │
│  └─ 30-维护记录/（知识库更新日志.md）              │
│ → 可被现有 list/read/search 索引，agent 免检索     │
└──────────────────────────────────────────────────┘
```

**用户旅程**：管理员上传文档 → 点《WIKI》→ 填主题/分类/提炼要求 → 复制提示词 → 在本地 agent 里运行 → agent 检查现状、建/更新 `_wiki/` → 之后任意 agent 问答/写作先查知识库。

## 4. 交付物 1：`write_doc` MCP 工具（第 8 个工具）

### 4.1 接口

```python
def write_doc(department: str, path: str, content: str) -> dict
```

| 参数 | 说明 |
|---|---|
| `department` | 部门名，须在调用者可见范围内（`_visible_departments`），否则 `PermissionError` |
| `path` | 部门内相对路径（如 `_wiki/10-知识点库/核心概念/护城河.md`） |
| `content` | md/txt 文本内容 |

**返回**：`{"ok": true, "path": "部门/相对路径", "document_id": N, "created": bool, "size_bytes": N}`

### 4.2 校验规则

- `path` 非空；不含 `..`；后缀（小写）∈ `{md, txt}`，否则 `ValueError`
- **`path` 必须以 `_wiki/` 前缀开头**（知识库写回专用通道，原始 md/txt 文档物理上不可触碰），否则 `ValueError`；知识库全部文件（AGENTS.md、知识点页、索引、更新日志）均位于 `_wiki/` 下，不受影响
- `path` 长度 ≤ 512（与 `Document.path` 列一致）
- `content` 非空字符串
- 部门不可见 → `PermissionError`（与 `_resolve_doc` 同款口径）

### 4.3 写入行为（新建 / 覆盖）

- **新建**（部门内同 path 文档不存在）：创建 `Document`（`format=md|txt`，`status=ready`，`original_name=path 末段`）→ 原文件字节入对象存储（复用现有 `ingest_document` 文本直通路径）→ 写视图文件 `{views_dir}/doc-{id}.md` → `ReadableView` 按 `PAGE_LINES=100` 分页登记（`source_type="native_text"`，`confidence=1.0`）
- **覆盖**（同 path 已存在）：命中 `(tenant, department, path)` 唯一约束 → 替换原文件 + 重建视图文件 + 删除重建 `ReadableView` + `updated_at` 自动刷新；**`doc_id` 不变**（引用稳定）
- 实现建议：抽取公共函数（如 `services._write_text_doc(session, tenant_id, department_id, path, text)`），`ingest_document` 的 txt/md 分支与 `write_doc` 共用，消除重复

### 4.4 权限与审计

- 权限模型：**可见即可写**（与读可见性一致；vendor 全量、admin 本租户全部部门、user 所属部门 + 共享区）；配合 4.2 的 `_wiki/` 前缀限制，写权限仅作用于知识库目录，原始文档不可写
- 审计：`AuditLog(action="write_doc", object_type="document", object_id=doc.id, detail=path, result="ok"|"denied"|"failed")`（与 `upload` 同款）
- 写回的文档与普通文档**完全同构**：可被 `list`/`read`/`search`/`stat` 检索，管理后台可见可删可下载；`is_exportable` 默认 False 不变

### 4.5 注册与文档同步

- `mcp_server.py` 注册第 8 个工具（同步函数，`json_response=True`）
- `deploy/agent/AGENT_USAGE.md` 工具表追加 `write_doc` 行（注明：**知识库写回专用，仅限 `_wiki/` 目录**）；README 的 MCP 工具数 7 → 8

## 5. 交付物 2：适配版 llmwiki skill 包

### 5.1 来源

基于客户提供的 `topic-knowledge-base-llm-wiki` skill（SKILL.md + references/ 模板集）适配。

### 5.2 适配点（原 skill → docspace 版）

| 原 skill | 适配后 |
|---|---|
| 原始资料存入本地 `00-原始资料/` 目录 | **不复制**——原始资料 = 云端部门文档，经 MCP `list`/`search`/`read`/`describe` 访问 |
| 知识点页/索引/日志写入本地目录 | 全部经 `write_doc` 写回云端 `部门/_wiki/` 下 |
| 目录结构根目录 = 知识库文件夹 | 固定为 `部门/_wiki/`（`10-知识点库/`、`20-知识索引/`、`30-维护记录/`、`AGENTS.md`） |
| Ingest 第一步"存入原始资料" | 改为"检查现状"：`list("部门")` 对比 `_wiki/30-维护记录/知识库更新日志.md` 记录的文档清单，**只摄取新增/变更**（path 集合对比），无变更直接结束 |
| Query 时综合本地页面 | 页面在云端，`read` 读取；关键信息（金额/日期/条款/编号）**回读原文核实**后才写入（P5 规则并入 AGENTS.md） |
| Obsidian 浏览 | 不需要——管理后台可见；提示词中删去 Obsidian 相关指引 |
| 双向链接 `[[知识点]]` | 保留（页面内链接），出处改为 `[[部门名/文档路径]]` |

### 5.3 包结构（构建为 zip：`docspace-llmwiki-skill.zip`）

```
docspace-llmwiki-skill/
├── SKILL.md                 # 适配版（工作流 = MCP 操作）
├── references/              # 官方模板原样：知识点页面模板/人物传记模板/
│                            # 组织档案模板/知识库总索引模板/更新日志模板
├── AGENTS-template.md       # 适配版维护规则模板
└── README.md                # 安装说明：配置 MCP + 复制弹窗提示词使用
```

### 5.4 交付位置

- 静态资源 `web/public/docspace-llmwiki-skill.zip`（构建进 dist，nginx 托管），弹窗内提供下载链接
- 未来 agent 客户端（客户侧）内置同源包；两路径共用同一提示词

## 6. 交付物 3：《WIKI》按钮 + 弹窗 + 提示词模板

### 6.1 入口

管理后台「文档管理」页新增《WIKI》按钮（Element Plus），点击弹窗。

### 6.2 弹窗 UI

```
┌─ 构建知识库（llmwiki）────────────────────────────┐
│  部门：         [部门下拉 ▾（来自 GET /api/admin/departments）] │
│  知识库主题：   [输入框，如：合同知识库            ]  │
│  分类框架：     [文本域，默认=官方分类模板，可编辑 ]  │
│  提炼内容要求： [文本域，默认=官方提炼指令，可编辑 ]  │
│  [恢复默认]              [生成提示词]               │
│  提示词（点击复制）：                               │
│  [只读文本域，展示生成的完整提示词]                  │
│  [复制提示词]      [下载适配版 llmwiki skill ⬇]     │
└────────────────────────────────────────────────────┘
```

- 默认值常量（前端）：
  - 分类框架：`核心概念 / 方法论 / 经典案例 / 人物传记 / 组织档案 / 行业分析`
  - 提炼要求：`每个知识点页须含：核心定义、要点、案例、方法、常见误区、相关链接、原文出处、更新日志`
- 「恢复默认」回填默认值；「生成提示词」= 模板字符串替换槽位（纯前端实现，无后端接口）

### 6.3 提示词模板（完整文本）

槽位：`${department}`、`${topic}`、`${categories}`、`${extraction}`

```markdown
【任务】你是 docspace 知识库构建助手。已连接 docspace MCP 服务。
为【${department}】部门构建/更新 llmwiki 专题知识库（主题：【${topic}】）。

【知识库位置】部门目录下的 _wiki/ 文件夹（云端）：
- 10-知识点库/  ← 知识点页面（一个知识点一个 md）
- 20-知识索引/  ← 知识库总索引.md、关键词索引.md
- 30-维护记录/  ← 知识库更新日志.md
- AGENTS.md     ← 维护规则（本知识库的宪法）
- 原始资料不复制：部门现有文档就是水源，通过 MCP 直接访问
- 写回通道：write_doc 仅允许写入 _wiki/ 目录（知识库专用），
  部门原始文档不可写

【第一步：检查现状，判断初始化还是更新】
1. list("${department}") 获取部门文档清单（path）
2. list("${department}/_wiki") 查看知识库是否已存在
3. 不存在 → 按本提示词配置初始化：创建 _wiki 目录结构与 AGENTS.md
4. 已存在 → 读 _wiki/AGENTS.md 和 30-维护记录/知识库更新日志.md，
   与部门文档清单对比（按 path 集合），只处理新增/变更文档
5. 无任何变更 → 回复「知识库已是最新」，结束任务

【第二步：先更新 AGENTS.md】
将下列配置经 write_doc 写入 _wiki/AGENTS.md（覆盖旧版，作为本次及今后所有
维护的依据）：
- 知识库主题：【${topic}】
- 分类框架：【${categories}】
- 提炼要求：【${extraction}】

【第三步：按 llmwiki skill 的 Ingest 工作流执行】
1. 读部门原始资料：search 定位 → read 按页精读（以原文为准）
2. 提炼知识点，创建或更新 10-知识点库/ 下的页面，严格遵守上面的分类框架
   与提炼要求
3. 每个知识点页必须：标注出处 [[${department}/文档路径]]、不少于 3 个相关
   知识点内部链接、有更新日志
4. 同步更新 20-知识索引/（总索引、关键词索引）
5. 全部页面经 write_doc 写回云端（write_doc 仅限 _wiki/ 目录，即
   本知识库所在处，不会触碰部门原始文档）

【质量规则（必须遵守）】
- 知识点页属于模型提炼（等同 vision 来源），非原文：
  涉及金额、日期、条款、编号等关键信息，必须 read 原文核实后才写入
- 不确定的信息标注「待核实」，禁止编造
- 不修改部门原始文档；已有知识点页不删除（信息冲突时在页面内显式标注）
- 图片/扫描类文档若 read 不可用，用 describe 视觉解读后标注来源

【收尾自检】
1. 知识库总索引的数量与实际页面数一致？
2. 新页面入链 ≥3、无孤立页？
3. 30-维护记录/知识库更新日志.md 已记录本次变更？
4. 输出总结：创建/更新了哪些页面；哪些文档未能编译（如解析失败），
   原因是什么
```

## 7. 交付物 4：管理后台文档树形 / 分页 / 搜索改造

### 7.1 现状

`GET /api/admin/docs` 返回租户全部文档平铺数组（无分页、无过滤）；前端单页平铺展示。

### 7.2 后端

`GET /api/admin/docs` 增加可选参数（不传时保持全量返回，兼容旧调用）：

| 参数 | 类型 | 说明 |
|---|---|---|
| `page` | int，≥1 | 页码；传 `page` 时启用分页 |
| `page_size` | int，默认 10 | 每页条数 |
| `keyword` | str | 对 `path`、`original_name` 模糊匹配（LIKE） |

分页模式返回：`{"items": [...], "total": N, "page": P, "page_size": S}`（items 字段与原数组元素一致）。

### 7.3 前端

- 文档管理页改为 **el-tree 树形渲染**：按 `dept` 为一级节点，`path` 的 `/` 分段展开子目录，叶子 = 文档（保留现有操作：下载/删除/导出标记）
- 分页：每页 10 条（el-pagination），页码/关键字变化重新请求
- 模糊搜索：搜索框，输入关键字请求 `keyword` 参数

## 8. 测试计划

### 8.1 write_doc 单测（tests/test_mcp_tools.py 风格，sqlite 内存库）

1. 新建 `_wiki/` 下 md → `list`/`stat` 可见、`read` 返回原文、`search` 命中、`ReadableView` 行范围正确（source_type=native_text）
2. 覆盖（`_wiki/` 内同 path）→ `doc_id` 不变、内容替换、`search` 命中新内容、`updated_at` 刷新
3. 权限：不可见部门 → `PermissionError`；user 写本部门成功、写他部门拒绝
4. 校验：非 md/txt 后缀拒绝；`path` 含 `..` 拒绝；空 content 拒绝；**非 `_wiki/` 前缀（如直接写部门根下文件）→ `ValueError`，部门原始文档不可被 write_doc 覆盖/新建**
5. 审计：`audit?action=write_doc` 留痕（ok/denied）
6. 回归：全量 `python -m pytest`

### 8.2 前端

- `cd web && npm run build`
- 冒烟：弹窗生成提示词（槽位替换正确）、复制、下载链接可达、恢复默认
- 冒烟：文档页树形渲染、分页切换、关键字搜索

## 9. 实施计划（reasonix 执行顺序）

| 阶段 | 内容 | 涉及文件 |
|---|---|---|
| P1 | `write_doc` 工具：公共函数抽取 + 工具注册 + 单测 + AGENT_USAGE.md 工具表更新 | `services.py`、`mcp_server.py`、`tests/`、`deploy/agent/AGENT_USAGE.md` |
| P2 | 适配版 skill 包：编写 SKILL.md/AGENTS-template.md/README + 打包 zip 放 `web/public/` | `web/public/docspace-llmwiki-skill.zip`（含源文件目录） |
| P3 | 《WIKI》弹窗：按钮 + 弹窗组件 + 模板常量 + 生成/复制/恢复默认/下载 | `web/src/`（文档管理页组件） |
| P4 | 文档树形/分页/搜索：后端参数 + 前端改造 | `admin.py`、`web/src/` |
| P5 | 冒烟验证 + 文档同步（README 待优化项更新、工具数 7→8） | `README.md` 等 |

每阶段完成后跑 `python -m pytest`；P3/P4 后跑 `cd web && npm run build`。

## 10. 不在范围内（YAGNI）

- 服务端自动编译（B 方案）——已决策排除
- 知识库概念级自动融合、成熟度分级自动化——agent 按 skill 自行维护
- 管理后台直接编辑 md 内容
- 向量检索/语义搜索——llmwiki 不引入向量，靠知识网络定位
- 备份恢复：`_wiki/` 是普通文档，现有备份机制天然覆盖，无需新增

## 11. 待办项（后续优化，用户提出 2026-08-18）

**文档中图片的提取与资质的归集功能**（待设计，不在本期实现范围内）：

- **图片提取 = 原图提取**：从文档（PDF/Word 等）中提取**原始图片资源**（图片文件本身，非 OCR 识别）。提取能力需先做**测试验证**，测试的主要目的有二：
  1. **支撑多模态回答**（对应待优化项「多模态回答：read/describe 返回图片、视频等资源链接」）——问答中能展示文档图片
  2. **支撑写作 skill**——写标书类文档时需要**插入资质文件**（证书、执照等原始图片），agent 需能获取并插入资质图片
- **资质归集**：将文档中的资质类信息（证书、执照等）归集汇总，形成统一的资质清单/视图（含图片）

**现状关联**：图片格式文档（png/jpg 等）因 PaddleOCR 未装保持 pending；`describe` 视觉理解可用（渲染/直读页面图像）。

**状态**：仅登记待办，方案未设计；推进时先做原图提取能力测试验证，再设计多模态回答与资质归集。

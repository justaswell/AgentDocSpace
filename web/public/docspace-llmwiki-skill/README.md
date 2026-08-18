# docspace-llmwiki-skill — 云端专题知识库构建 skill（适配版）

docspace 与 llmwiki 集成的适配版 skill 包。基于官方 `topic-knowledge-base-llm-wiki`
skill（Karpathy LLM Wiki 方法论），把"本地目录 + Obsidian"改为"docspace 云端
`部门/_wiki/` 目录 + MCP 工具"，让 agent 直接为云端部门文档构建/维护专题知识库。

## 包内容

```
docspace-llmwiki-skill/
├── SKILL.md                 # 适配版 skill（工作流 = docspace MCP 操作）
├── AGENTS-template.md       # 适配版维护规则模板（写入 _wiki/AGENTS.md）
├── references/              # 官方模板原样：知识点页面/人物传记/组织档案/
│                            #   知识库总索引/更新日志
└── README.md                # 本说明
```

## 与官方 skill 的差异

| 原版 | 适配版 |
|---|---|
| 原始资料存本地 `00-原始资料/` | **不复制**——原始资料 = 云端部门文档，经 MCP `list`/`search`/`read`/`describe` 访问 |
| 知识点页/索引/日志写本地目录 | 全部经 `write_doc` 写回云端 `部门/_wiki/` 下 |
| 目录根 = 知识库文件夹 | 固定为 `部门/_wiki/`（`10-知识点库/`、`20-知识索引/`、`30-维护记录/`、`AGENTS.md`） |
| Ingest 第一步"存入原始资料" | 改为"检查现状"：`list` 对比更新日志，**只摄取新增/变更**，无变更直接结束 |
| Query 综合本地页面 | 页面在云端 `read` 读取；关键信息（金额/日期/条款/编号）**回读原文核实**后才写入 |
| Obsidian 浏览 | 不需要——管理后台可见 |
| 双向链接 `[[知识点]]` | 保留；出处改为 `[[部门名/文档路径]]` |

## 安装步骤

### 1. 配置 docspace MCP（客户端侧）

确保 agent 客户端已配置 docspace MCP 服务（见 `deploy/agent/INSTALL.md` 与
`mcp-config.example.json`），可用工具包含 `write_doc`（第 8 个工具）。

### 2. 安装本 skill（客户端侧）

把 `SKILL.md` 放入客户端的 skills 目录（如 Claude Code 的 `~/.claude/skills/`），
`references/` 与 `AGENTS-template.md` 保持同级即可。

### 3. 使用（推荐流程）

1. 管理后台「文档管理」→ 部门行《WIKI》按钮
2. 填写：部门 / 知识库主题 / 分类框架（默认官方分类）/ 提炼要求（默认官方要求）
3. 点「生成提示词」→「复制提示词」
4. 把提示词粘贴给 agent（已配置 docspace MCP + 本 skill）执行
5. agent 检查现状 → 初始化或增量更新 `部门/_wiki/` 知识库

之后任意 agent 问答/写作任务先查 `部门/_wiki/` 知识库（免检索），
原始文档只作水源；重新执行 WIKI 提示词即可增量摄取新文档。

## 常见问题

- **write_doc 报错？** 确认 path 以 `_wiki/` 开头、md/txt 后缀、content 非空；
  write_doc 是知识库写回专用通道，部门原始文档不可写。
- **知识库在哪？** 云端 `部门/_wiki/`，是普通文档，管理后台可见可删可下载，
  现有备份机制天然覆盖。
- **知识库权限？** 与部门一致（可见即可写：vendor 全量 / admin 本租户全部部门 /
  user 所属部门 + 共享区）。

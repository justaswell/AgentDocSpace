# AgentDocSpace MCP 接入使用说明（局域网实例）

> 面向另一台机器上的 agent：按本文配置 MCP 服务后即可读取云端文档空间。配置完成后，把"## 使用方式"一节作为 system prompt 片段提供给 agent 效果最佳。

## 1. 服务信息

| 项 | 值 |
|---|---|
| MCP 端点 | `http://172.23.242.73:54930/mcp` |
| 协议 | MCP Streamable HTTP（需先 `initialize`，`Host` 头须带端口） |
| 认证 | HTTP Header `Authorization: Bearer <API-Key>` |
| API Key（admin，全量可见） | `<API-Key>`（部署后从管理后台生成，见文末说明） |

> 该 key 属于 admin 账号：可见**全部部门**（含共享区与所有部门空间）。明文只此一份，请妥善保存。

## 2. MCP 配置（复制到 agent 的 MCP 配置中）

```json
{
  "mcpServers": {
    "docspace": {
      "url": "http://172.23.242.73:54930/mcp",
      "headers": {
        "Authorization": "Bearer <API-Key>"
      }
    }
  }
}
```

- Claude Code：写入 `~/.claude.json` 的 `mcpServers` 或项目 `.mcp.json`
- Cursor：Settings → MCP → Add，选 HTTP/SSE 类型填 URL 与 Header
- 其他支持 MCP 的客户端：按各自方式注册同上 JSON

## 3. 工具清单（7 个）

| 工具 | 参数 | 说明 |
|---|---|---|
| `list` | `path: str` | 列目录/文档（`""` 列出部门，如 `新闻部`、`新闻部/期刊`） |
| `stat` | `path: str` | 文档元信息（format/size/status/pages/source_type/confidence） |
| `read` | `path: str`, `page?: int`, `offset?/limit?` | 按页或按行读内容 |
| `search` | `query: str`, `regex?: bool` | rg 全文检索，返回 `路径:行号` + 上下文 + 页码 |
| `describe` | `path: str`, `page: int`, `prompt: str` | 云端视觉模型解读该页图像（图表/扫描件/图片） |
| `find_qa` | `question: str` | 查已沉淀问答对 |
| `record_qa` | `question, doc_ids, answer_summary, snippet?` | 沉淀问答对（先查缓存再提问，省成本） |

## 4. 路径与内容约定

- 文档路径统一为 **`部门名/子目录/文件名`**，如 `新闻部/期刊/2025第4期《江苏金桥焊材》总162期.pdf`
- 多租户权限：admin key 可见全部；普通用户只能看本部门 + 共享区
- 来源元数据：`source_type` = `native_text`（原生文本）/ `extracted`（PDF/Word 提取）/ `vision`（视觉解读）；**`vision` 内容不是原文**，引用须标注"视觉解读"并提示不确定性；`confidence` 低的内容按"待核实"处理

## 5. 当前库内可用内容（示例）

- **新闻部/期刊/**：15 份《江苏金桥焊材》期刊（2023–2025，pdf 与 doc 混排），如：
  - `新闻部/期刊/2025第4期《江苏金桥焊材》总162期.pdf`
  - `新闻部/期刊/第4期《江苏金桥焊材》.doc`
- 另有 法务部 / 技术部 / 共享区 部门空间（可 `list` 浏览）

## 6. 使用方式（推荐工作流）

1. **先查缓存**：回答前 `find_qa(question)`——命中则直接获得答案线索，跳过搜索-阅读链路
2. **定位**：`list(path)` 浏览目录树；`search(query)` 全文检索
3. **精读原文**：命中后用 `read(path, page?)` 按页读，**以原文为准**，不凭片段拼凑
4. **视觉内容**：图表/扫描页用 `describe(path, page, prompt)` 让视觉模型解读
5. **沉淀**：产出后 `record_qa(question, doc_ids, answer_summary)` 沉淀，下次同问题直接命中

### 示例指令（对 agent 说人话即可）

- 「列出新闻部有哪些文档」→ `list("新闻部")`
- 「读 2025 第 4 期期刊第 1 页」→ `read(path="新闻部/期刊/2025第4期《江苏金桥焊材》总162期.pdf", page=1)`
- 「搜期刊里关于焊材配方的内容」→ `search("焊材配方")`；正则 `search("超时\\|集群", regex=true)`
- 「描述该页的图表」→ `describe(path="...", page=1, prompt="描述这页的表格和图表")`

## 7. 注意事项

- MCP 会话要求先 `initialize` 再调用工具（标准流式 HTTP 流程）
- `Host` 头必须带端口（`172.23.242.73:54930`），否则被服务端拒绝
- 越权访问（普通用户跨部门）会被拒绝，属正常保护；admin key 不受限

## 8. 如何获取 API Key（部署后）

- 管理后台登录 →「部门与用户」→ 选择用户 →「生成密钥」。
  **管理后台地址**：Docker 部署下与 MCP 分离——默认 `http://127.0.0.1:54932`
  （仅服务器本机，远程先 `ssh -L 54932:127.0.0.1:54932 <服务器>` 再访问 `http://localhost:54932`）。
  初始超管账号见 `.env` 的 `DOCSPACE_SEED_ADMIN_USERNAME` / `DOCSPACE_SEED_ADMIN_PASSWORD`
  （默认 `ry19`，密码不再写入文档，只存在配置文件中）
- 密钥以认证加密方式保存，可以在授权范围内再次查看；重新生成会使旧 key 立即失效
- 填入上文配置的 `Authorization` 头即可

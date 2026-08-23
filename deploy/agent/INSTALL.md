# agent 接入安装说明

客户侧接入 AgentDocSpace 的三个步骤。

## 1. 获取 API key

在管理后台「部门与用户」中：新建用户（或选择已有用户）→ 生成密钥。

> 密钥**只显示一次**，请立即保存；关闭后无法再次查看，需重新生成。

## 2. 配置 MCP 服务

将 `mcp-config.example.json` 复制为你的 agent 的 MCP 配置，填入真实地址与 key：

```json
{
  "mcpServers": {
    "docspace": {
      "url": "http://<服务器地址>:54930/mcp",
      "headers": {
        "Authorization": "Bearer <用户API-Key>"
      }
    }
  }
}
```

- **Claude Code**：`claude mcp add docspace --transport http http://<地址>:54930/mcp`（或写入 `.mcp.json`）
- **其他支持 MCP 的 agent**：按其配置格式填入上述 JSON
- 添加后应能看到 10 个工具：`list` / `stat` / `read` / `search` / `describe` / `find_qa` / `record_qa` / `write_doc` / `get_images` / `collect_qualifications`

## 3. 加载使用指令

将 `AGENT_USAGE.md` 的内容作为 agent 的 system prompt（或项目指令）加载——其中包含**来源谨慎使用指令**（P5），务必保留。

## 验证

```text
list("")            → 应看到你的部门空间与共享区
search("你好")      → 可搜索
read("部门/文档.md") → 返回正文与 source_type/confidence
```

## 说明

- 写作模板（可行性报告/合同/标书等格式）由客户自己提供，不在本交付包内。
- 视觉 API（describe 用）由客户自购（Qwen-VL / GLM-4V 等），key 由客户管理员在后台「系统设置」填写。

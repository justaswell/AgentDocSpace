# AgentDocSpace 云端文档空间

面向 agent 工具的云端文档空间：文档在云端，agent 通过 MCP 用类 shell 方式（list/read/search）按需读取。

## 快速开始（M1）

```bash
docker compose up -d                       # 启动 MySQL + MinIO
pip install -r requirements.txt
python -m scripts.init_db                  # 建表 + 演示数据（打印 API key）
python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md
uvicorn docspace.main:app --port 8000      # 启动 MCP 服务
```

agent 侧 MCP 配置：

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

测试：`python -m pytest`

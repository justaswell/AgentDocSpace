# AgentDocSpace 云端文档空间

面向 agent 工具的云端文档空间：文档在云端，agent 通过 MCP 用类 shell 方式（list/read/search）按需读取。

## 快速开始（M1）

```bash
docker compose up -d                       # 启动 MySQL + MinIO
pip install -r requirements.txt
PYTHONPATH=src python -m scripts.init_db    # 建表 + 演示数据（打印 API key）
PYTHONPATH=src python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md
PYTHONPATH=src uvicorn docspace.main:app --port 8000   # 启动 MCP 服务
```

> `PYTHONPATH=src` 是为未安装包时也能导入 `src/` 下的 `docspace`；scripts 脚本内部已自行加入 `src` 到 `sys.path`，此前缀仅 uvicorn 启动需要。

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

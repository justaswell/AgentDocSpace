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

## M1 冒烟验证记录

- **验证日期**：2026-08-17
- **环境**：本机 WSL2（无 Docker，用本机既有 MySQL 8 `root/root@127.0.0.1:3306` + MinIO `root/root@1234@127.0.0.1:9000`，等价于私有化交付形态；`docker compose` 的 MySQL/MinIO 为交付标准配置）
- **数据库**：`CREATE DATABASE docspace`，`python -m scripts.init_db` 建表 + 演示数据（1 租户 / 3 部门 / 4 用户）
- **上传**：`python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 冒烟/测试.md --file smoke.md` → `doc_id=1, status=ready`；原始文件落 MinIO `docspace-t1/docs/1`（35B），可读视图落 `.views/doc-1.md`
- **curl 闸门**：
  - 无 key `POST /mcp`（tools/list）→ `401`
  - 带 `Authorization: Bearer <tech_key>` → `initialize` 200 + `Mcp-Session-Id`；`tools/list` → 200，工具 `list` / `stat` / `read`
- **官方 MCP SDK 客户端全链路**（等价于真实 agent 连接）：
  - `list("")` → `{"directories": ["共享区", "技术部"]}`（tech1 看不到法务部）
  - `list("技术部")` → 子目录 `冒烟`
  - `read("技术部/冒烟/测试.md")` → 内容 + `source_type=native_text`、`confidence=1.0`
  - `stat(...)` → format/size/status/pages/source_type/confidence 齐全
  - 越权 `legal1` 读技术部文档 → `isError`，`无权访问该目录: 技术部`
- **坑位记录**（供后续维护参考）：
  - mcp SDK 固定 `>=1.2,<2`：2.0 移除了 `FastMCP`；1.29 的 `streamable_http_app` 的 session manager 每实例只能 `run()` 一次（测试需共享 lifespan）、有状态会话要求先 `initialize`、DNS-rebinding 校验 Host 头（请求须带端口）
  - `FastMCP(..., json_response=True)`：JSON 响应模式，对 Claude Code 等真实客户端兼容


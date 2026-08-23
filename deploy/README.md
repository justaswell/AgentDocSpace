# AgentDocSpace 私有化交付包

一键部署全套：MySQL + MinIO + docspace（后端 + 前端静态托管 + nginx 反代）。

## 快速开始

```bash
cd deploy
cp .env.example .env        # 修改所有 CHANGE_ME 强密码
docker compose up -d --build
```

- 管理后台：`http://<服务器>:54930`（登录见初始化）
- MCP 端点：`http://<服务器>:54930/mcp`（Bearer API key）
- MinIO 控制台：`http://<服务器>:9001`

## 初始化

```bash
docker compose exec docspace python -m scripts.init_db   # 建表 + 演示数据（打印 API key 与初始账号密码）
```

> 生产环境建议自行建库与账号，演示数据仅用于验证。

## 备份 / 恢复 / 升级

```bash
# 备份（MySQL dump + MinIO 对象 + 视图 + 配置）
docker compose exec docspace python -m scripts.backup --outdir /data/backups

# 恢复（先看命令，--apply 实际执行）
docker compose exec docspace python -m scripts.restore --backup /data/backups/<时间戳>

# 升级（幂等：新表/补列/版本记录）
docker compose exec docspace python -m scripts.upgrade
```

## 端口

| 端口 | 服务 |
|---|---|
| 54930（可改 `DOCSPACE_PORT`） | 管理后台 + MCP |
| 9001 | MinIO 控制台 |

## agent 接入

见 [`deploy/agent/`](agent/)（MCP 配置模板 + 使用指令模板）。

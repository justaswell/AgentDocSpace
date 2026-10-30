# AgentDocSpace 私有化交付包

一键部署全套：MySQL + MinIO + docspace（后端 + 前端静态托管 + nginx 反代）。

## 快速开始

```bash
cd deploy
cp .env.example .env        # 修改所有 CHANGE_ME 强密码
# .env 还需填写加密主密钥、当前实例 ID、用户站点及 MCP 对外地址
# 空库首次部署先初始化（已有数据不要执行 init_db）
docker compose build docspace
docker compose up -d mysql minio
docker compose run --rm --entrypoint python docspace -m scripts.init_db
docker compose up -d docspace
```

- **管理后台**：`http://127.0.0.1:54932`（默认仅绑宿主机回环；远程用 `ssh -L 54932:127.0.0.1:54932 <服务器>` 后开 `http://localhost:54932`）。初始账号见 `.env` 的 `DOCSPACE_SEED_ADMIN_USERNAME`，默认 `ry19`；密码只存配置文件，不回显
- **MCP 端点**：`http://<服务器>:54930/mcp`（Bearer API key；此端口仅提供 MCP + 资源通道，管理后台已拆到独立端口，不再同端口暴露）
- **普通用户站点**：`http://<服务器>:54933/register`，独立用户应用，无管理或文档接口；地址须与 `DOCSPACE_ACCOUNT_PUBLIC_URL` 一致。
- MinIO 控制台：`http://<服务器>:9001`（容器内网）

> 安全说明：54930 端口（`DOCSPACE_PORT`）只代理 `/mcp` 与 `/assets/`，不含管理后台 `/api`；
> 管理后台在 54932（`DOCSPACE_ADMIN_PORT`，默认 `127.0.0.1`）。确需公网直连后台时，
> 将 `DOCSPACE_ADMIN_PORT` 改为 `0.0.0.0:54932`，并到 `deploy/nginx.conf` 管理后台 server 配置 IP 白名单。

## 初始化

```bash
docker compose exec docspace python -m scripts.init_db   # 建表 + 演示数据（打印 API key 与初始超管用户名；密码见 .env，不回显）
```

> 生产环境建议自行建库与账号，演示数据仅用于验证。

## 弱口令治理（存量库迁移）

旧版初始账号 `admin` / `vendor_ops` 曾公开在文档中，已被外部撞库利用过；升级后存量库需执行：

```bash
docker compose exec docspace python -m scripts.reset_admin    # admin → ry19 + 重置密码（幂等）
docker compose exec docspace python -m scripts.reset_vendor   # vendor_ops → tzdx + 重置密码（幂等）
```

> 初始账号均为配置驱动：超管见 `DOCSPACE_SEED_ADMIN_*`（默认 `ry19`），厂商见
> `DOCSPACE_SEED_VENDOR_*`（默认 `tzdx`，明文存配置便于找回；DB 只存哈希）。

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

| 端口 | 服务 | 暴露面 |
|---|---|---|
| 54930（可改 `DOCSPACE_PORT`） | MCP 端点 + `/assets` 资源通道 | **公网**（agent 连接） |
| 54932（可改 `DOCSPACE_ADMIN_PORT`） | 管理后台（SPA + `/api`） | 默认仅宿主机回环 |
| 54933（可改 `DOCSPACE_ACCOUNT_PORT`） | 普通用户注册/登录/MCP JSON | 独立对外端口 |
| 9001 | MinIO 控制台 | 容器内网（未对外发布） |

## agent 接入

见 [`deploy/agent/`](agent/)（MCP 配置模板 + 使用指令模板）。

注册和 m19 密钥升级、备份主密钥的步骤见 [注册与密钥升级说明](../docs/account-registration.md)。已有库升级前必须备份，m19 会一次性重新生成仍持有密钥的未删除用户的旧 MCP 密钥；后续重启不再次轮换。

外部知识库同步使用 MySQL 中持久保存的管理员个人同步密钥，在后台「用户管理 → 我的同步密钥」查看。对外端口支持 `GET /api/sync/knowledge-bases`（含目录结构）、`POST /api/sync/knowledge-bases/{id}/clear`、`POST /api/sync/knowledge-bases/{id}/documents`；权限随所属管理员的角色和部门授权生效。部署前须停服备份并执行 m20 升级，迁移存量 ID，保留原加密主密钥；删除旧共享同步密钥配置。详见 [HTTP 接口及迁移说明](../docs/knowledge-base-sync-api.md)。

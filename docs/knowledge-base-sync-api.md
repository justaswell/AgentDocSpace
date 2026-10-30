# 外部知识库同步 HTTP 接口

外部程序自行完成邮件接收、附件下载和安全解压，再调用本文的 HTTP 接口。本项目不提供邮件脚本、不新增 MCP 工具。知识库对应一个部门文档空间，使用部门 ID 指定；清空范围包含该空间内的原始文档和 `_wiki/` 文档。

## 配置和鉴权

每个企业超管（`admin`）和部门管理员（`dept_admin`）各有一条个人同步密钥，保存在 MySQL 的 `admin_sync_credentials` 表。后台「用户管理 → 我的同步密钥」可查看、复制自己的密钥，也可用管理登录 JWT 调用 `GET /api/admin/sync-key` 取得；该查看接口拒绝厂商代管和普通用户，响应禁止缓存。

部署机上取同一把密钥（容器内执行，不经过浏览器）：

```bash
docker compose run --rm --no-deps --entrypoint python docspace -m scripts.sync_key --username <管理员用户名>
docker compose run --rm --no-deps --entrypoint python docspace -m scripts.sync_key --username <管理员用户名> --json
```

`--json` 输出 `{"username", "user_id", "sync_key"}`，供部署脚本解析后写入 `.env` 的 `DOCSPACE_SYNC_KEY`。

初始化规则：

```text
同步密钥 = SHA256(str(管理员ID) + ":" + 数据库现有 Argon2 密码哈希)
```

首次创建时计算一次，使用 `DOCSPACE_CREDENTIAL_ENCRYPTION_KEY` 加密保存，并额外保存同步密钥的 SHA256 作为认证索引。已有管理员由数据库升级补齐，修改密码、重启或重复升级均不改变密钥。新建部门管理员须由超管设置符合强度要求的登录密码，禁止任意切换账户类型；历史无密码管理员须先设置密码才能初始化。加密主密钥须妥善备份，不能随重启更换。

三个同步接口只接受个人同步密钥，不接受登录 JWT、MCP 密钥或 Cookie：

```http
Authorization: Bearer <个人同步密钥>
Content-Type: application/json
```

权限根据密钥所属账号的**当前**角色、状态、企业及部门授权过滤。超管可操作本企业全部知识库；部门管理员可操作授权部门、共享区及资质库，与后台现有规则一致。普通用户、厂商、停用/已删除管理员、非管理员账号一律拒绝；部门授权变化在下一次请求生效。请求不能指定操作人或企业。

`.env` 不再保存**共享**同步密钥或同步企业 ID，只控制上传额度和雪花节点号：

```dotenv
DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_FILES=100
DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_BATCH_MB=50
DOCSPACE_ID_NODE_ID=0
```

服务端不需要任何同步密钥环境变量。`DOCSPACE_SYNC_KEY` 只是给**运行同步脚本的机器**用的便利变量：一键部署会把超管的个人密钥写入部署机 `.env`（600），脚本读到即用；它不属于服务端配置，不参与鉴权判断。

密钥只放请求头，不放 URL、文档或 Git 仓库。外部程序使用 HTTPS 地址。

## 接口一：列出知识库和目录结构

```http
GET /api/sync/knowledge-bases
```

返回全部**有权访问**的知识库（包括空库），提供 `id`、`name`、`is_shared`、`is_qualification`、`document_count` 和 `children`。目录节点递归包含 `children`；文件节点提供 `id`、`path`、`original_name`、`format`、`size_bytes`、`status`。目录由文档路径推导，不单独存储 ID。示例：

```json
{
  "ok": true, "total": 1,
  "items": [{
    "id": 870000000000001, "name": "技术部",
    "is_shared": false, "is_qualification": false, "document_count": 1,
    "children": [{
      "type": "directory", "name": "产品", "path": "产品",
      "children": [{
        "type": "document", "id": 870000000000002,
        "name": "说明.md", "path": "产品/说明.md", "original_name": "说明.md",
        "format": "md", "size_bytes": 5, "status": "ready"
      }]
    }]
  }]
}
```

未授权知识库不会出现在列表、目录、统计中。清空和上传使用此处返回的知识库 `id`。

## 接口二：清空指定知识库

```http
POST /api/sync/knowledge-bases/{knowledge_base_id}/clear
```

请求体为空。成功示例：

```json
{
  "ok": true,
  "knowledge_base_id": 870000000000001,
  "knowledge_base_name": "目标知识库",
  "deleted": 20,
  "failed": 0,
  "remaining": 0,
  "invalidated_qa": 3,
  "errors": []
}
```

清理原始文件、图片资产、可读视图、视觉缓存、资质记录、文档关联任务，并使引用已删文档的问答失效。保留知识库本身、用户和部门权限；其他知识库及其独立问答保留。空库可重复清空。

仅在 `ok=true` 且 `remaining=0` 时继续上传。数据库和对象存储无法组成跨系统原子事务；失败时返回失败条目及剩余文档数，允许修复后重新清空，不会把部分删除报告为完成。

## 接口三：批量上传指定知识库的原始文档

```http
POST /api/sync/knowledge-bases/{knowledge_base_id}/documents
```

```json
{
  "documents": [
    {"path": "目录/说明.txt", "content_base64": "SGVsbG8="},
    {"path": "说明.md", "content_base64": "IyBUaXRsZQ=="}
  ],
  "validate_only": false
}
```

- `path` 是知识库内部相对路径，使用 `/` 保留目录；不能是绝对路径、盘符、含 `..` 的路径或服务器文件路径。
- `content_base64` 是原始文件字节的标准 Base64，不是下载地址。二进制 PDF、Word、Excel、PPT、图片与文本使用同一格式。
- `validate_only=true` 只检查知识库范围、格式、路径、Base64 和大小，不上传、不解析、不清空；可在清空之前预检全部批次。预检不保证实际解析成功，也不为后续操作预留锁。
- 支持格式与管理后台一致；不接受 zip 等压缩包，须由外部程序先解压。单文件上限沿用 `DOCSPACE_MAX_UPLOAD_MB`（默认 50MB），单批默认最多 100 文件、原文总共 50MB，更多文件分批调用。
- 完全相同的路径和原文件重复上传会跳过，便于超时后重试；同路径不同内容返回 409，不能绕过清空流程覆盖旧文档。

成功示例：

```json
{
  "ok": true,
  "knowledge_base_id": 870000000000001,
  "knowledge_base_name": "目标知识库",
  "uploaded": 2,
  "skipped": 0,
  "failed": 0,
  "pending": 0,
  "results": [
    {"path": "目录/说明.txt", "document_id": 870000000000002, "status": "ready", "skipped": false},
    {"path": "说明.md", "document_id": 870000000000003, "status": "ready", "skipped": false}
  ]
}
```

原始文件走现有对象存储和文档解析流程。解析失败或待处理时保留原始文件，返回相应状态；外部程序须判断 `ok`、`failed`、`pending`，不能只判断 HTTP 是否为 2xx。同库的清空和上传请求互斥，锁繁忙返回 409；两次接口调用之间不保持锁，外部程序应串行执行整轮替换，同步期间避免人工修改目标库。

## 外部调用顺序

1. 调用列表接口取得目标知识库 ID，下载并解压完成，确认文档清单和目录稳定。
2. 对全部批次调用上传接口，设置 `validate_only=true`，全部预检通过再继续。
3. 调用清空接口，检查 `ok=true`、`remaining=0`。
4. 分批调用上传接口，检查每批结果。保存本次原文件与返回的文档状态，便于失败重试。

这是先清空、再上传的全量替换，期间会存在内容为空或仅上传部分的时间窗口。运行中的资质归集任务会阻止同步，请等待完成或通过原管理流程停止后执行。

仓库自带脚本 `scripts/sync_folder.py`（纯标准库，无需安装依赖）已按上述顺序实现：

```bash
export DOCSPACE_SYNC_KEY='后台复制的 64 位同步密钥'
python3 scripts/sync_folder.py --server https://<域名或IP> --dept 共享区 --src /path/to/资料 --dest-prefix 2026方案/ --dry-run
python3 scripts/sync_folder.py --server https://<域名或IP> --dept 共享区 --src /path/to/资料 --dest-prefix 2026方案/
```

给 `--sync-key`（或环境变量 `DOCSPACE_SYNC_KEY`）即走本接口的「清空重传」，不保存本地状态、`--delete-remote` 等增量参数失效；不给密钥时回落到旧的账号模式（`/api/admin/*`，按路径逐条增删）。`--watch 60` 可常驻轮询。密钥模式的代价是每轮都会重建文档 ID，旧的 QA 与图片资产随旧文档失效。

## 错误与部署

| HTTP 状态 | 含义 |
| --- | --- |
| 200 | 本次操作全部完成或预检通过 |
| 207 | 部分清空/上传失败，或有文档仍 pending；`ok=false`，查看明细 |
| 400 | 文档路径、格式、Base64 或大小不合法 |
| 401 | 同步密钥缺失或错误；管理员 JWT、MCP Key 同样不能用于本接口 |
| 404 | 知识库不存在或无权访问 |
| 409 | 同库同步锁繁忙、存在同路径内容冲突或运行中的归集任务 |
| 413 | HTTP 请求体过大 |
| 422 | 请求结构或知识库 ID 不合法；不回显文档内容 |
| 503 | 数据库/对象存储/鉴权服务暂不可用 |

开发后端地址为 `http://127.0.0.1:54930`。Docker 部署已在现有对外端口专门代理 `/api/sync/`，管理接口仍使用原管理入口，普通用户站点不挂载同步接口。nginx 默认允许 72MB 请求体以容纳 50MB 原文件的 Base64 和 JSON；若提高批次上限，应同步调整反向代理限制及超时。

操作审计以 `knowledge_base` 标识资源，`user_id` 记录密钥所属管理员；只保存操作、知识库 ID、计数和结果，不记录同步密钥、Base64 或原始正文。

## m20 ID 与存量升级

所有业务实体 ID 统一使用 53 位雪花算法（2020-01-01 UTC 纪元，41 位毫秒 + 6 位节点 + 6 位序列），MySQL 主键/外键为 BIGINT，JSON 仍返回整数，最大值不超过 JavaScript `Number.MAX_SAFE_INTEGER`。多个进程通过 MySQL 预留序列块，同节点部署、时钟回拨、重启不会重用 ID；数据库不可用时不回退到其他算法。节点号可为 0–63。

1. 停止后台、用户站点及所有写入/归集进程，先备份数据库、MinIO、可读视图和配置。
2. 保留原加密主密钥，先删除 `.env` 中旧的 `DOCSPACE_KNOWLEDGE_BASE_SYNC_KEY` 和 `DOCSPACE_KNOWLEDGE_BASE_SYNC_TENANT_ID`，再执行 `PYTHONPATH=src:. python -m scripts.upgrade`。
3. 升级在 `backups/before-m20-*` 额外保存 SQL、视图和存在的 `.env`；持久保存 `id_migration_map`，复制原文、图片及视图，迁移主键/外键、问答与任务 JSON 引用、审计对象引用、MCP 密文中的用户 ID，恢复外键，最后初始化管理员同步密钥。阶段标记支持中断后重跑。
4. 旧 MinIO 对象/视图保留作回退，复制清单在备份目录，验收前不要删除。回退须停服并恢复升级前数据库、配置及视图。容器内自动备份目录须导出到持久存储。
5. 升级命令原子更新可写本地 `.env` 的 `DOCSPACE_ACCOUNT_TENANT_ID`；只读配置和容器环境变量在应用启动时仅按映射解析旧值，建议部署配置改成新租户 ID。删除旧共享 `DOCSPACE_KNOWLEDGE_BASE_SYNC_KEY` / `...SYNC_TENANT_ID` 配置。
6. 重启。业务 ID 已变更，管理后台需重新登录，外部程序重新获取知识库 ID；现有 MCP 密钥保持不变，普通用户会话引用同步迁移。旧页面链接/资源链接需刷新获取。

版本号、设置名、会话/限流摘要、雪花节点号及迁移映射的旧 ID 是内部标识，不是重新编号的业务实体主键。

真实远端集成验证（不运行旧 SQLite 测试）：

```bash
PYTHONPATH=src:. .venv/bin/python -m pytest integration_tests -q
```

本机使用桌面配置指定的真实 MySQL `docspacemac` 与 MinIO `test` 的独立前缀。Docker/nginx 尚未运行容器验证。

2026-10-14：真实远端集成回归 58 项通过，管理端与普通用户端生产构建通过。存量迁移验收覆盖外键、JSON 引用、MCP 密钥保留、账号会话、MinIO 原文/图片、可读视图及重复升级。

## m21 账户与同步凭据加固

后台只允许超管创建部门管理员，普通用户由申请审核开户。部门管理员可审核明确授权部门的申请，审核范围与知识库共享阅读范围分别计算。新增后台登录版本控制：管理员修改密码后旧 JWT 失效，个人同步密钥仍可解密取得原文且保持不变。同一管理员的首次初始化用用户行锁串行化，重复初始化取得已有凭据，不依赖全局 ORM 事件。

升级、质量门禁与验收说明见 [开发与验收约定](development-standards.md)。

2026-10-14 m21 加固后，真实远端集成回归共 67 项通过，包含个人密钥并发初始化、提交密码变更后的密钥稳定性、部门审核与只读配置解析。

> AI生成

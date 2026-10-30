# 普通用户注册、部门审核与后台账户（m21）

普通用户页面使用独立端口与独立应用 `docspace.account_app:app`。邮箱、手机号、密码和部门由后端验证，申请待审时没有 User、密钥或登录会话；当前实例超管可审核全部申请，部门管理员可审核明确授权部门的申请。列表、详情、待审统计、批准、拒绝和最终部门调整均校验权限，共享区/资质库的隐式可见权限不赋予注册审核权。批准事务锁定申请，创建固定为 `user` 的用户及部门关联、联系方式和加密密钥。并发审核只有一次成功。

用户登录后仅能获取本人 MCP JSON 与退出；普通用户应用不挂载管理、文档、MCP 路由。MCP URL 指向原 MCP 端口，现有部门与共享区权限继续生效。后台只允许超管直接创建部门管理员，普通用户须通过申请开户；不能创建其他超管或任意切换账户类型。现有账户和 MCP 权限保留，历史手工账户不自动补造申请。用户编辑、停用、密钥查看和吊销继续受权限控制。初始化流程保留初始超管和厂商账号，不再自动创建演示普通用户。

## 配置与启动

复制 `.env.example` 的新增配置到被忽略的本地 `.env`：

```dotenv
DOCSPACE_CREDENTIAL_ENCRYPTION_KEY=<Fernet 主密钥>
DOCSPACE_ACCOUNT_REGISTRATION_ENABLED=false
DOCSPACE_ACCOUNT_TENANT_ID=<当前实例的已有 tenant_id>
DOCSPACE_ACCOUNT_PORT=54933
DOCSPACE_ACCOUNT_PUBLIC_URL=http://127.0.0.1:54933
DOCSPACE_MCP_PUBLIC_URL=http://127.0.0.1:54930/mcp
```

生成主密钥：

```bash
.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

仅生成一次，放入 `.env` 并随数据库备份安全保存。主密钥不复用 JWT 签名密钥；不可随重启替换。API Key 以 Fernet 认证加密存入 `user_mcp_credentials`，加密负载绑定 user_id，原有 SHA-256 作为 MCP 认证索引保留；密码仍为 Argon2 哈希。主密钥缺失或错配会阻止服务启动。

已有库升级：先停止后端写入，备份当前库和 `.env`，再执行升级。

```bash
.venv/bin/python -m scripts.backup_database
PYTHONPATH=src .venv/bin/python -m scripts.upgrade
npm --prefix web run build:account
npm --prefix web run build
bash scripts/dev_start.sh restart
```

`backup_database` 只导出配置中明确指定的 MySQL 库（不依赖 mysqldump），输出文件权限为 0600。它不包含 MinIO/视图和 `.env`，完整备份仍使用原备份流程，并另存含主密钥的 `.env`。

本机：管理前端 54931、管理/MCP 后端 54930、普通用户 54933；用户端由后端直接托管 `web/dist-account`，前端改动后重新构建。可使用 `npm --prefix web run dev:account` 加独立后端 54934 进行前端热更新，此时停止原 54933 应用；用户站点配置仍为浏览器访问的 54933。

容器部署额外构建独立前端、启动普通用户应用 8001，由 nginx 的独立 8082 端口代理用户 API。空库须先初始化实例，再启动需要明确 tenant_id 的用户应用。配置对外地址时填真实可访问的完整 URL；生产使用 HTTPS，用户 Cookie 根据该地址设置 Secure。

验证通过后，将注册开关设为 `true` 并重启用户应用。关闭注册不影响已获批账户登录。单企业归属只来自服务端配置，客户端不能指定 tenant_id 或角色。

## 历史密钥迁移

m19 在 MySQL 命名锁保护下，在同一事务中轮换所有未删除且仍有旧密钥、尚无密文的用户，并写入 `m19_keys` 完成标记。旧密钥立即失效；更新客户端配置时，从管理员「查看密钥」取得新密钥。迁移不改变角色、部门或启停状态，不为无密钥、已吊销或已删除用户发钥。

重复升级或重启不再次换钥。重新生成、吊销、删除统一通过凭据服务同步密文与认证索引；吊销后用户配置页不会自动生成密钥。停用/删除使用户会话失效。后台管理员修改或重置密码、停用/重新启用时递增登录版本，旧后台 JWT 失效；同步密钥保持不变。后台密码接口拒绝普通用户，普通用户登录和申请状态验证保持独立流程。历史人工创建的普通用户不会自动获得自助登录资格。

## 会话与首期边界

用户端使用独立的随机令牌和 MySQL 会话表，数据库仅存令牌哈希，12 小时有效。Cookie 为 HttpOnly、SameSite=Strict、限定 `/api/account`；写接口验证 Origin。不同端口不等于 Cookie 隔离，因此管理 JWT 与用户数据库会话互不接受。配置响应禁止缓存，密钥不写日志或浏览器持久化存储。登录、状态查询和注册使用 MySQL 原子计数限流，多个进程共享。

首期不发送短信/邮件，也不验证联系方式。登录支持邮箱或手机号。待审、拒绝状态仅在正确密码校验后返回；错误凭据不暴露申请状态。拒绝后不能直接覆盖申请或重新注册，页面提示联系管理员。密码找回、拒绝申请重开和存量联系人绑定属于后续扩展。

## 验证

`integration_tests/test_accounts_remote.py` 使用桌面配置指定的真实 MySQL 和 MinIO，校验库名为已授权的 `docspacemac`，创建唯一测试记录并清理；不加载旧 SQLite fixture。

```bash
PYTHONPATH=src:. .venv/bin/python -m pytest integration_tests/test_accounts_remote.py -q
```

覆盖待审/拒绝登录、重复申请、字段与角色篡改、部门边界、并发审批、跨端口认证隔离、会话退出/停用/删除、密文篡改/错误主密钥、重复读取、重新生成/吊销、迁移幂等、历史手工账户兼容和真实 MinIO 上传下载。旧测试依赖 SQLite，不直接运行。

### 2026-10-10 本机验证结果

- 远端集成验证 24 项通过；测试复用现有管理员，不创建临时管理账号，仅创建并清理隔离的普通测试账户、部门和文档。
- 管理端和普通用户端生产构建通过，Python 编译、Shell 语法、Compose 结构和差异空白检查通过。
- 实际 54931/54933 页面验证待审登录、后台审核状态、获批登录、JSON 复制、退出；54930 MCP 实测所属部门读取成功、其他部门拒绝。
- 存量 4 个密钥已轮换并加密。额外验证原密钥失效、停用不启用、已删除及无密钥不发钥、重复迁移不再轮换。
- 三个服务重启后，会话与解密后的密钥保持可用且密钥不变；已开放本机注册，测试申请和临时普通用户已清理。
- 本机未安装 Docker/nginx，本轮未运行容器部署验证；仅完成部署配置的静态检查。

## m21 升级与开发验收

升级前停服并备份，执行 `PYTHONPATH=src:. python -m scripts.upgrade`，补充 `users.auth_version`，已有账户初始版本为 0。升级不重置现有密码或脚本密钥，不改变旧账户角色。应用启动仅解析配置映射，不写 `.env`；升级命令对可写配置做原子更新，只读配置保持原样。

具体业务分层、真实服务测试及质量检查命令见 [开发与验收约定](development-standards.md)。

2026-10-14 m21 验收：默认真实远端集成测试 67 项通过；Python 变更格式/静态检查、8 个契约与服务模块类型检查、应用导入、Vue 格式检查和两个前端生产构建通过。测试数据已清理，服务保持停止；GitHub CI 配置尚未上传执行。

> AI生成

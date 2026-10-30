# 开发与验收约定

## 业务边界

- 超管通过后台直接创建部门管理员；普通用户通过独立用户站点提交申请，审批通过后开户。HTTP 和页面均不得提供绕过审批直建普通用户或任意切换账户类型的通道。
- 超管审核本实例全部申请；部门管理员只审核明确授权部门的申请。列表、详情、统计、批准、拒绝和最终部门调整都在后端校验，不能继承共享知识库的隐式阅读范围作为审核权限。
- 管理员密码只登录后台，普通用户密码只登录个人 MCP 配置站点。后台密码设置接口拒绝普通用户；普通用户改密/找回密码未在本次开放。
- 个人脚本同步密钥保存在 MySQL，使用对称认证加密并支持查看原文；哈希仅作认证索引。修改登录密码、重启、重复初始化不会换钥。

## 分层和依赖

前端负责表单和展示，通过 HTTP 访问后端，不持有权限规则或数据库凭据。路由只做认证、输入/输出契约和错误转换；业务在服务对象内完成。

- `UserManagementService`：部门管理员开户、账户编辑、后台密码及登录版本。
- `RegistrationReviewService`：审核权限、申请查询和审批开户事务。
- `SyncCredentialService`：锁定用户行后显式初始化、加密读取及同步鉴权。
- `KnowledgeBaseSyncService`：知识库结构查询、同步互斥、原文生命周期和审计。
- `IdMigrationService`：升级协调、租户 ID 映射和升级命令的原子配置更新。

会话工厂、存储、密码学及配置依赖从组合根传入。纯校验保留函数形式，避免无状态函数被机械包装成类。凭据初始化不注册全局 ORM 事件，调用路径明确。用户、凭据和部门关联在调用方事务内提交；同步文档跨数据库/对象存储的部分失败须如实返回，不能伪装为原子操作成功。

运行时启动只读配置。升级命令独立负责数据库及配置更新；只读配置文件通过旧 ID 映射兼容，不能阻止启动。禁止日志输出密码、同步密钥、MCP 密钥或文件正文。

## 检查命令

```bash
# 格式、导入和静态错误检查：仅检查相对 HEAD 的变更 Python 文件
.venv/bin/python scripts/check_quality.py
# 接口契约、调用上下文和新增服务的类型检查（8 个模块）
.venv/bin/python -m mypy
# 路由/接口契约导入检查，不启动后台任务或连接替代数据库
PYTHONPATH=src:. .venv/bin/python -c 'from docspace.main import create_app; from docspace.account_app import create_app as account_app; create_app().openapi(); account_app()'
npm --prefix web run check:ui
npm --prefix web run build
npm --prefix web run build:account
# 默认 pytest 入口已指向真实服务 integration_tests
PYTHONPATH=src:. .venv/bin/python -m pytest -q --tb=short
```

本机测试前读取桌面环境配置，仅连接已授权 `docspacemac`、MinIO `test` 桶下的项目独立前缀。旧 `tests/` 中的 SQLite 测试属于历史测试，不直接运行。测试记录使用唯一前缀并依据本次创建的 ID 清理；不改已有账号的真实密码或权限。管理员密码持久变更和密钥生命周期在隔离部门管理员上验证。

CI 已配置 `.github/workflows/quality.yml`：提交和 PR 运行静态/类型/应用导入与前端构建检查；真实服务回归仅手动触发，需要显式启用 `DOCSPACE_REMOTE_TESTS_ENABLED`、配置受保护的 `remote-tests` 环境和对应 `DOCSPACE_TEST_*` Secrets。远端库须由部署者先升级至 m21，CI 不自动迁移共享数据库；CI 不使用 SQLite 或本地存储替代远端服务。当前改动尚未上传，GitHub 工作流尚未在线执行。

> AI生成

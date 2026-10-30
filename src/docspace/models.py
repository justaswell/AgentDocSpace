from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from docspace.ids import model_id


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    name: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(128))
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    # R4 资质库：标记部门为独立资质知识库（权限仍走 UserDepartment，零特例）
    is_qualification: Mapped[bool] = mapped_column(Boolean, default=False)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    # vendor 角色 tenant_id 为 NULL，表示跨租户全量可见
    tenant_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tenants.id"), nullable=True
    )
    username: Mapped[str] = mapped_column(String(128), unique=True)
    api_key_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    role: Mapped[str] = mapped_column(String(20))  # vendor | admin | user
    # M4 管理后台：密码登录（argon2 哈希）；仅 API key 用户可空
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | disabled
    # M9 逻辑删除：与 status（停用）正交；已删账号 = 释放用户名 + 吊销 key + 所有入口不可见
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UserDepartment(Base):
    __tablename__ = "user_departments"
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    department_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("departments.id"), primary_key=True
    )


class UserMcpCredential(Base):
    __tablename__ = "user_mcp_credentials"
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    key_version: Mapped[str] = mapped_column(String(20), default="v1")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class RegistrationRequest(Base):
    __tablename__ = "registration_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("tenant_id", "phone"),
    )
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(32))
    password_hash: Mapped[str] = mapped_column(Text)
    # 不使用部门外键：部门被删除后保留申请，审批时重新验证。
    department_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id"), unique=True, nullable=True
    )
    reviewed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=True
    )
    review_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SelfServiceAccount(Base):
    __tablename__ = "user_self_service_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("tenant_id", "phone"),
    )
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(32))


class AccountSession(Base):
    __tablename__ = "account_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class AccountRateLimit(Base):
    __tablename__ = "account_rate_limits"
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger)
    attempts: Mapped[int] = mapped_column(Integer)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("tenant_id", "department_id", "path"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    department_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("departments.id"))
    path: Mapped[str] = mapped_column(String(512))  # 部门空间内相对路径，如 "项目/方案.md"
    original_name: Mapped[str] = mapped_column(String(256))
    format: Mapped[str] = mapped_column(String(16))  # txt | md | pdf | ...
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ready | failed
    # M4：可导出标记（agent 可将原始内容用于生成文档，export_asset 前置条件）
    is_exportable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class ReadableView(Base):
    """可读视图元数据：正文存实例本地卷文本文件（P4），此处记录每页行范围与来源（P5）。
    文件路径规则: {views_dir}/doc-{document_id}.md，行号稳定可反查页码。"""

    __tablename__ = "readable_views"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("documents.id"))
    page: Mapped[int] = mapped_column(Integer)
    line_start: Mapped[int] = mapped_column(Integer)
    line_count: Mapped[int] = mapped_column(Integer)
    # native_text | extracted | ocr | vision
    source_type: Mapped[str] = mapped_column(String(20), default="native_text")
    confidence: Mapped[float | None] = mapped_column(nullable=True)


class DocumentAsset(Base):
    """文档图片资源（M8 原图提取）：提取的原始图片元数据。
    文件存对象存储 assets/{document_id}/{index:04d}.{ext}，跟随原文档生命周期
    （备份/恢复/删文档一并覆盖，延续 M5 备份模式）。
    page = 文档内出现位置（PDF 用真实页码，OOXML 按 media 顺序，图片文档恒为 1）。"""

    __tablename__ = "document_assets"
    __table_args__ = (UniqueConstraint("document_id", "index"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("documents.id"))
    page: Mapped[int] = mapped_column(Integer)
    index: Mapped[int] = mapped_column(Integer)  # 1-based 提取物序号（存储文件名同号）
    format: Mapped[str] = mapped_column(String(16))  # png | jpg | gif | emf | wmf | ...
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    mime: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class VisionCache(Base):
    """describe 视觉问答缓存：(tenant, doc, page, prompt_hash) 唯一（复用层①）。"""

    __tablename__ = "vision_cache"
    __table_args__ = (UniqueConstraint("tenant_id", "document_id", "page", "prompt_hash"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("documents.id"))
    page: Mapped[int] = mapped_column(Integer)
    prompt_hash: Mapped[str] = mapped_column(String(64))
    answer: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class QaPair(Base):
    """问答对库（复用层③）：question → doc_ids + 片段 + 回答摘要。"""

    __tablename__ = "qa_pairs"
    __table_args__ = (UniqueConstraint("tenant_id", "question"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    question: Mapped[str] = mapped_column(String(512))
    answer_summary: Mapped[str] = mapped_column(Text, default="")
    doc_ids: Mapped[str] = mapped_column(Text, default="[]")  # JSON 数组
    snippet: Mapped[str] = mapped_column(Text, default="")
    # M18: embedding 向量（JSON 序列化的 float 数组），用于语义检索替代 bigram
    # 为空表示尚未计算（存量数据懒加载：首次被检索到时补算）
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class AuditLog(Base):
    """审计日志（M4）：read/search/describe/export 等 MCP 调用与后台关键操作留痕。"""

    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), nullable=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(
        String(50)
    )  # read | search | describe | upload | delete | key_generate | ...
    object_type: Mapped[str] = mapped_column(String(30), default="")
    object_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(String(20), default="ok")  # ok | denied | failed
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UsageSample(Base):
    """用量采样（M4）：约 30s 粒度的 MCP 调用计数与出入字节。"""

    __tablename__ = "usage_samples"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    sampled_at: Mapped[datetime] = mapped_column(server_default=func.now())
    bytes_in: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_out: Mapped[int] = mapped_column(BigInteger, default=0)
    mcp_calls: Mapped[int] = mapped_column(Integer, default=0)


class AppSetting(Base):
    """后台配置持久化（M11）：键值对存储 VLM/LLM 等运行配置。
    value 存字符串；保存时按目标字段类型转换回写 settings 对象。
    updated_at 记录最近一次保存时间，便于排查配置来源。"""

    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Qualification(Base):
    """资质库记录：机器归集（source_type=collect）与手动上传（manual）统一挂资质库部门。
    M16: 唯一约束从 (document_id, page, seq) 改为 (document_id, name, category)，
    因为 LLM 归集返回的 page/seq 不稳定，旧约束导致同名资质被反复新建+停用。
    page/seq 降级为展示字段（记录最近一次归集的位置），不再参与唯一性判断。
    status: active | deleted（软删，重跑时 deleted 不复活）。"""

    __tablename__ = "qualifications"
    __table_args__ = (UniqueConstraint("document_id", "name", "category"),)
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    department_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("departments.id"))
    source_type: Mapped[str] = mapped_column(String(10), default="collect")
    document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("documents.id"))
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    asset_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(32))  # 营业执照 | 许可证 | 认证证书 | 其他
    domain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    org: Mapped[str | None] = mapped_column(String(128), nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # M14 资质关键信息完整留存：markdown 格式（软著：软件名称/版本号；执照：经营范围/
    # 经营场所/注册号/统一社会信用代码等），供详情展示与 LLM 检索，不可丢弃
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    # M13 人工编辑标记：JSON 数组字符串，记录被用户编辑过的字段名
    # （name/category/domain/org/valid_until/description），重跑归集时跳过这些字段
    edited_fields: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="active")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class CollectTask(Base):
    """资质归集任务（M15）：持久化归集队列 + 进度跟踪，替代进程内 _qual_queue + _collect_progress。

    两种用途：
    - auto: 文档上传后自动归集（enqueue 定位 status=pending）
    - recollect: 手动/MCP refresh 全量重跑（同一租户同时只允许一个 running）
    status: pending → running → done / failed / stopped
    """

    __tablename__ = "collect_tasks"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    document_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("documents.id"), nullable=True
    )
    # auto=上传后自动归集单文档；recollect=全量重跑（document_id=NULL，doc_ids 存 JSON）
    task_type: Mapped[str] = mapped_column(String(16), default="auto")
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # recollect 类型：JSON 数组，记录所有待处理 doc_id（auto 类型用 document_id 字段）
    doc_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    current: Mapped[str] = mapped_column(String(256), default="")
    total_images: Mapped[int] = mapped_column(Integer, default=0)
    done_images: Mapped[int] = mapped_column(Integer, default=0)
    stop: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class IdGeneratorState(Base):
    __tablename__ = "id_generator_state"
    node_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_tick: Mapped[int] = mapped_column(BigInteger)


class IdMigrationMap(Base):
    __tablename__ = "id_migration_map"
    entity: Mapped[str] = mapped_column(String(64), primary_key=True)
    old_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    new_id: Mapped[int] = mapped_column(BigInteger, unique=True)


class AdminSyncCredential(Base):
    __tablename__ = "admin_sync_credentials"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, default=model_id
    )
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), unique=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

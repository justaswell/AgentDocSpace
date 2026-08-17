from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(128))
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    # vendor 角色 tenant_id 为 NULL，表示跨租户全量可见
    tenant_id: Mapped[int | None] = mapped_column(ForeignKey("tenants.id"), nullable=True)
    username: Mapped[str] = mapped_column(String(128))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(20))  # vendor | admin | user
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UserDepartment(Base):
    __tablename__ = "user_departments"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"), primary_key=True)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("tenant_id", "department_id", "path"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    path: Mapped[str] = mapped_column(String(512))  # 部门空间内相对路径，如 "项目/方案.md"
    original_name: Mapped[str] = mapped_column(String(256))
    format: Mapped[str] = mapped_column(String(16))  # txt | md | pdf | ...
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ready | failed
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class ReadableView(Base):
    """可读视图元数据：正文存实例本地卷文本文件（P4），此处记录每页行范围与来源（P5）。
    文件路径规则: {views_dir}/doc-{document_id}.md，行号稳定可反查页码。"""
    __tablename__ = "readable_views"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    page: Mapped[int] = mapped_column(Integer)
    line_start: Mapped[int] = mapped_column(Integer)
    line_count: Mapped[int] = mapped_column(Integer)
    # native_text | extracted | ocr | vision
    source_type: Mapped[str] = mapped_column(String(20), default="native_text")
    confidence: Mapped[float | None] = mapped_column(nullable=True)


class VisionCache(Base):
    """describe 视觉问答缓存：(tenant, doc, page, prompt_hash) 唯一（复用层①）。"""
    __tablename__ = "vision_cache"
    __table_args__ = (UniqueConstraint("tenant_id", "document_id", "page", "prompt_hash"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    page: Mapped[int] = mapped_column(Integer)
    prompt_hash: Mapped[str] = mapped_column(String(64))
    answer: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class QaPair(Base):
    """问答对库（复用层③）：question → doc_ids + 片段 + 回答摘要。"""
    __tablename__ = "qa_pairs"
    __table_args__ = (UniqueConstraint("tenant_id", "question"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    question: Mapped[str] = mapped_column(String(512))
    answer_summary: Mapped[str] = mapped_column(Text, default="")
    doc_ids: Mapped[str] = mapped_column(Text, default="[]")  # JSON 数组
    snippet: Mapped[str] = mapped_column(Text, default="")
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

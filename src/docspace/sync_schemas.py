"""外部同步接口的请求、响应契约。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SyncDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    path: str = Field(min_length=1, max_length=512, description="知识库内相对路径，使用 / 分隔")
    content_base64: str = Field(repr=False, description="原始文件字节的标准 Base64")


class UploadDocuments(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    documents: list[SyncDocument] = Field(min_length=1, max_length=1000)
    validate_only: bool = False


class DocumentNode(BaseModel):
    type: Literal["document"]
    id: int
    name: str
    path: str
    original_name: str
    format: str
    size_bytes: int
    status: str


class DirectoryNode(BaseModel):
    type: Literal["directory"]
    name: str
    path: str
    children: list["DirectoryNode | DocumentNode"]


class KnowledgeBase(BaseModel):
    id: int
    name: str
    is_shared: bool
    is_qualification: bool
    document_count: int
    children: list[DirectoryNode | DocumentNode]


class KnowledgeBasesResult(BaseModel):
    ok: bool
    total: int
    items: list[KnowledgeBase]


class DocumentError(BaseModel):
    document_id: int
    error: str


class ClearResult(BaseModel):
    ok: bool
    knowledge_base_id: int
    knowledge_base_name: str
    deleted: int
    failed: int
    remaining: int
    invalidated_qa: int
    errors: list[DocumentError]


class UploadDocumentResult(BaseModel):
    path: str
    document_id: int | None = None
    status: str
    skipped: bool = False
    error: str | None = None


class UploadResult(BaseModel):
    ok: bool
    knowledge_base_id: int
    knowledge_base_name: str
    uploaded: int
    skipped: int
    failed: int
    pending: int
    results: list[UploadDocumentResult]


class ValidationResult(BaseModel):
    ok: bool
    knowledge_base_id: int
    validated: int
    size_bytes: int

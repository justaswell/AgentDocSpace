from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DOCSPACE_")

    # 运行环境：production | development（生产环境强制校验 admin_secret）
    env: str = "development"
    db_url: str = "mysql+pymysql://docspace:docspace@localhost:3306/docspace"
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "docspace"
    minio_secret_key: str = "docspace123"
    minio_secure: bool = False
    # 共享测试桶：配置后用前缀/t{tenant_id}/ 隔离；留空沿用每租户独立桶。
    minio_bucket: str = ""
    minio_key_prefix: str = ""
    use_local_storage: bool = False
    local_storage_dir: str = ".local_storage"
    views_dir: str = ".views"
    # 云端视觉理解（describe）：OpenAI 兼容端点，空则 describe 返回降级提示
    vision_base_url: str = ""
    vision_api_key: str = ""
    vision_model: str = "qwen-vl-max"
    # 资质判断文本模型：复用视觉端点（base_url/api_key），模型名可换纯文本模型（如 qwen-turbo）
    text_model: str = "qwen-vl-max"
    # LLM independent config (text-only model for qualification text judgment etc.)
    # If llm_base_url / llm_api_key are empty, fall back to vision_base_url / vision_api_key
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "qwen-plus"
    # Embedding config (QA semantic search): independent from vision/llm
    # If empty, find_qa / record_qa degrade to bigram Dice similarity
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-v3"
    # 管理后台 JWT 签名密钥（生产必须通过环境变量覆盖）
    admin_secret: str = "docspace-dev-secret-change-me"
    # Fernet 主密钥，仅由 .env / 部署密钥注入，不能丢失或随重启更换。
    credential_encryption_key: str = ""
    account_registration_enabled: bool = False
    account_tenant_id: int | None = None
    account_port: int = 54933
    account_public_url: str = "http://127.0.0.1:54933"
    mcp_public_url: str = "http://127.0.0.1:54930/mcp"
    # 初始超管账号（scripts/init_db 首次建库、scripts/reset_admin 存量库迁移时使用）。
    # 弱口令治理：默认口令已从公开文档中移除，统一收敛到本配置文件；
    # 生产部署务必在 .env 中覆盖为部署专属强密码（勿使用代码默认值）。
    seed_admin_username: str = "ry19"
    seed_admin_password: str = "Tzdx*%!2023"
    # 厂商（role=vendor）权限开关：
    #   true  = 全权代管（现状）：可进入任意客户实例全权操作，MCP key 可用；
    #   false = 受限代管模式（默认，更安全）：厂商只能新建企业并开通初始超管、
    #           查看各企业文档目录（元数据，无内容/下载/上传），不可进入实例，
    #           不提供 MCP（厂商 API key 一律失效）。
    vendor_full_access: bool = False
    # 初始厂商账号（scripts/init_db 建库 / scripts.reset_vendor 存量库迁移时使用）。
    # 运营要求明文保存在配置文件中（本文件默认值 + .env 可覆盖），数据库仍只存
    # argon2 哈希；请勿在公开渠道传播。
    seed_vendor_username: str = "tzdx"
    seed_vendor_password: str = "TzDx&**facai66"
    # 资源访问通道（/assets/ 签名 URL）的对外基础地址；部署时按实际访问地址覆盖
    public_base_url: str = "http://127.0.0.1:8000"
    # 改动 9 服务端上下文安全带：MCP 工具单次返回上限（默认即安全值，可配）
    max_read_lines: int = 1000  # read 单次硬上限（显式传大 limit 同样受约束）
    max_search_results: int = 50  # search 命中硬上限
    max_return_bytes: int = 524288  # 返回体积兜底（超长字段截断，防超长单行/异常大页）
    # 上传体积上限（MB）：文档本体此前无任何限制（全量读进内存），
    # 与图片资产的 100 张/50MB 上限不对称，云上易被大文件打爆内存。
    max_upload_mb: int = Field(default=50, gt=0)
    # 53 位雪花节点号；同号的多进程由 MySQL 协调，不会产生重复 ID。
    id_node_id: int = Field(default=0, ge=0, le=63)
    # 知识库同步：每批最多 100 个文件、解码后共 50MB；可分批上传。
    knowledge_base_sync_max_files: int = Field(default=100, ge=1, le=1000)
    knowledge_base_sync_max_batch_mb: int = Field(default=50, ge=1)
    # 全局定时任务开关（QA 定时清理）。用量落库、配置重载和归集心跳是
    # 每进程能力，始终运行，避免副本漏记用量或无法同步配置。
    # 单容器单进程（deploy/entrypoint.sh 使用 --workers 1）时保持 True；
    # 若将来横向扩容为多副本，务必只在一个副本上置 True，其余置 False——
    # 否则每个副本都会各跑一份定时任务（历史上 --workers 2 就会导致
    # QA 清理重复执行）。
    background_jobs: bool = True
    # Qualification recheck mode for multi-asset pages:
    #   ocr  - re-OCR each asset image individually, then LLM judge per image (default, cost-saving)
    #   vlm  - use VLM to judge each asset image directly (accurate but expensive)
    #   off  - legacy behavior, pick largest asset per page without per-image check
    qualification_recheck_mode: str = "ocr"
    # VLM fallback: when True, fall back to VLM for pages where OCR/LLM yielded
    # no result. Default False = skip (no VLM calls during qualification collect).
    # Also applies to manual upload pre-fill and single-asset page fallback.
    qualification_vlm_fallback: bool = False


settings = Settings()

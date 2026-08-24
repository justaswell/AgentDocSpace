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
    # 资源访问通道（/assets/ 签名 URL）的对外基础地址；部署时按实际访问地址覆盖
    public_base_url: str = "http://127.0.0.1:8000"
    # 改动 9 服务端上下文安全带：MCP 工具单次返回上限（默认即安全值，可配）
    max_read_lines: int = 1000       # read 单次硬上限（显式传大 limit 同样受约束）
    max_search_results: int = 50     # search 命中硬上限
    max_return_bytes: int = 524288   # 返回体积兜底（超长字段截断，防超长单行/异常大页）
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

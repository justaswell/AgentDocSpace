from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DOCSPACE_")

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
    # 管理后台 JWT 签名密钥（生产必须通过环境变量覆盖）
    admin_secret: str = "docspace-dev-secret-change-me"


settings = Settings()

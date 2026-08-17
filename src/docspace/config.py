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


settings = Settings()

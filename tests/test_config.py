from docspace.config import Settings


def test_settings_defaults():
    # 用新实例验证代码默认值：_env_file=None 避免读取项目根 .env（本地开发配置），
    # 全局 settings 单例也会被测试 fixture（autouse）改写，不可用
    s = Settings(_env_file=None)
    assert "mysql+pymysql" in s.db_url
    assert s.minio_endpoint == "localhost:9000"
    assert s.local_storage_dir == ".local_storage"
    assert s.views_dir == ".views"

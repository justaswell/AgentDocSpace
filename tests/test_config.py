from docspace.config import Settings


def test_settings_defaults():
    # 用新实例验证默认值：全局 settings 单例会被测试 fixture（autouse）改写
    s = Settings()
    assert "mysql+pymysql" in s.db_url
    assert s.minio_endpoint == "localhost:9000"
    assert s.local_storage_dir == ".local_storage"
    assert s.views_dir == ".views"

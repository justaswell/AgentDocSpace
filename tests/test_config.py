from docspace.config import settings


def test_settings_defaults():
    assert "mysql+pymysql" in settings.db_url
    assert settings.minio_endpoint == "localhost:9000"
    assert settings.local_storage_dir == ".local_storage"
    assert settings.views_dir == ".views"

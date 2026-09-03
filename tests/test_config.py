from docspace.config import Settings


def test_settings_defaults():
    # 用新实例验证代码默认值：_env_file=None 避免读取项目根 .env（本地开发配置），
    # 全局 settings 单例也会被测试 fixture（autouse）改写，不可用
    s = Settings(_env_file=None)
    assert "mysql+pymysql" in s.db_url
    assert s.minio_endpoint == "localhost:9000"
    assert s.local_storage_dir == ".local_storage"
    assert s.views_dir == ".views"
    # 初始超管账号：弱口令治理——默认值收敛到配置文件，勿再写回公开文档/代码散落
    assert s.seed_admin_username == "ry19"
    assert s.seed_admin_password == "Tzdx*%!2023"
    # 厂商权限：生产默认受限代管（非全权），防厂商 key/进入实例成为万能钥匙
    assert s.vendor_full_access is False
    # 初始厂商账号：明文存配置（运营要求），默认 tzdx
    assert s.seed_vendor_username == "tzdx"
    assert s.seed_vendor_password == "TzDx&**facai66"

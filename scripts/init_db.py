"""初始化数据库并创建演示数据。用法: python -m scripts.init_db"""
import sys
from pathlib import Path

# 使 `python -m scripts.xxx` 无需安装包也能导入 src/ 下的 docspace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base
from docspace.seed import seed_demo


def main() -> None:
    init_engine()
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    print("演示数据已创建，以下 API key 已加密保存，也可在管理后台再次查看：")
    for name, key in keys.items():
        print(f"  {name}: {key}")
    print(f"初始超管账号: {settings.seed_admin_username}（管理后台登录用）")
    print("其密码不在此回显，取自已配置的 DOCSPACE_SEED_ADMIN_PASSWORD"
          "（代码默认值见 src/docspace/config.py，勿外泄）")
    print(f"厂商账号: {settings.seed_vendor_username}（管理后台登录用）")
    print("其密码明文已保存在配置（.env 的 DOCSPACE_SEED_VENDOR_PASSWORD / config.py 默认值），"
          "如需找回直接查看配置文件；数据库只存哈希")


if __name__ == "__main__":
    sys.exit(main())

"""初始化数据库并创建演示数据。用法: python -m scripts.init_db"""
import sys
from pathlib import Path

# 使 `python -m scripts.xxx` 无需安装包也能导入 src/ 下的 docspace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base
from docspace.seed import seed_demo


def main() -> None:
    init_engine()
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    print("演示数据已创建，请妥善保存以下 API key（明文只显示一次）：")
    for name, key in keys.items():
        print(f"  {name}: {key}")


if __name__ == "__main__":
    sys.exit(main())

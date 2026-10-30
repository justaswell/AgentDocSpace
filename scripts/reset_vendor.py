"""重置/迁移初始厂商账号（弱口令治理 + 厂商账号收敛到配置）。

旧版 init_db 创建的是公开弱口令厂商账号（vendor_ops / vendor123），且账号
信息硬编码在 seed.py。本脚本把存量库的厂商账号迁移到配置文件指定的账号：

  DOCSPACE_SEED_VENDOR_USERNAME（默认 tzdx）
  DOCSPACE_SEED_VENDOR_PASSWORD（默认 TzDx&**facai66，明文存配置，DB 只存哈希）

行为（幂等，可重复执行）：
1. 找到旧厂商（role='vendor' 且 username='vendor_ops'，用户名全局唯一）：
   - 新用户名未被占用 → 改名 + 重置密码；
   - 新用户名已被占用 → 保留原名并告警，仅重置密码；
2. 没有旧厂商账号，但存在配置用户名下的 vendor → 仅重置密码。

用法: python -m scripts.reset_vendor
"""

import sys
from pathlib import Path

# 使 `python -m scripts.xxx` 无需安装包也能导入 src/ 下的 docspace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.admin_auth import password_strength_error
from docspace.config import settings
from docspace.db import init_engine, session_scope
from docspace.models import User

_LEGACY_VENDOR_NAME = "vendor_ops"  # 旧版 seed 公开的弱口令厂商用户名


def reset_vendor(session) -> int:
    """按配置迁移/重置厂商账号（session 由调用方提供，便于测试注入 sqlite）。"""
    username = settings.seed_vendor_username
    password = settings.seed_vendor_password
    if not username or not password:
        print("错误: DOCSPACE_SEED_VENDOR_USERNAME / DOCSPACE_SEED_VENDOR_PASSWORD 不得为空")
        return 1
    err = password_strength_error(password)
    if err:
        print(f"错误: 配置的厂商密码过弱（{err}），拒绝执行——请先在配置中改强")
        return 1
    from docspace.user_management import get_user_management_service

    service = get_user_management_service()

    legacy = (
        session.query(User)
        .filter(
            User.role == "vendor", User.username == _LEGACY_VENDOR_NAME, User.is_deleted.is_(False)
        )
        .first()
    )
    if legacy is not None:
        if legacy.username != username:
            clash = (
                session.query(User).filter(User.username == username, User.id != legacy.id).first()
            )
            if clash is not None:
                print(
                    f"警告: 用户名 {username!r} 已被其他账号占用（id={clash.id}），"
                    f"无法改名，厂商保留原名 {legacy.username!r}，仅重置密码。"
                    "处理占用后可重跑本脚本完成改名。"
                )
            else:
                legacy.username = username
                print(f"已改名: 旧厂商 {_LEGACY_VENDOR_NAME} → {username}（id={legacy.id}）")
        service.set_administrator_password(session, legacy, password)
        session.commit()
        print("已重置该厂商密码（argon2 哈希落库，不存明文）。")
        print(
            f"完成。请用账号 {username} + 配置中的密码登录管理后台；"
            "若曾泄露过该账号的 API key，请一并吊销。"
        )
        return 0

    target = (
        session.query(User)
        .filter(User.role == "vendor", User.username == username, User.is_deleted.is_(False))
        .first()
    )
    if target is not None:
        service.set_administrator_password(session, target, password)
        session.commit()
        print(f"已重置厂商 {username}（id={target.id}）的密码（幂等，无改名动作）。")
        return 0

    print("未找到可迁移的厂商账号：库中既无旧默认 vendor_ops，也无配置用户名下的 vendor。")
    print("若为全新库，请先执行 python -m scripts.init_db 初始化。")
    return 1


def main() -> int:
    init_engine()
    with session_scope() as session:
        return reset_vendor(session)


if __name__ == "__main__":
    sys.exit(main())

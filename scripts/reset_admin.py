"""重置/迁移初始超管账号（弱口令治理）。

背景：旧版 scripts.init_db 创建的是公开文档里的弱口令账号
（admin / admin123），存量库即使升级代码也不会自动变。本脚本把存量库的
初始超管迁移到配置文件指定的账号：

  DOCSPACE_SEED_ADMIN_USERNAME（默认 ry19）
  DOCSPACE_SEED_ADMIN_PASSWORD（默认 Tzdx*%!2023）

行为（幂等，可重复执行）：
1. 找到旧默认超管（role='admin' 且 username='admin'，用户名全局唯一，全库至多一个）：
   - 新用户名未被占用 → 改名 + 重置密码；
   - 新用户名已被占用 → 保留原名并告警，仅重置密码（人工处理占用后重跑）；
2. 没有旧默认账号，但存在配置用户名下的超管 → 仅重置密码（适用于已迁移过的库）。

密码只以 argon2 哈希落库，脚本不向终端回显明文。
用法: python -m scripts.reset_admin
"""

import sys
from pathlib import Path

# 使 `python -m scripts.xxx` 无需安装包也能导入 src/ 下的 docspace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.admin_auth import password_strength_error
from docspace.config import settings
from docspace.db import init_engine, session_scope
from docspace.models import User

_LEGACY_ADMIN_NAME = "admin"  # 旧版 seed 公开的弱口令默认用户名


def reset_admin(session) -> int:
    """按配置迁移/重置超管账号（session 由调用方提供，便于测试注入 sqlite）。

    返回 0 表示执行成功（可能仅重置未改名），1 表示无账号可迁移/配置非法。
    """
    username = settings.seed_admin_username
    password = settings.seed_admin_password
    if not username or not password:
        print("错误: DOCSPACE_SEED_ADMIN_USERNAME / DOCSPACE_SEED_ADMIN_PASSWORD 不得为空")
        return 1
    err = password_strength_error(password)
    if err:
        print(
            f"错误: 配置的超管密码过弱（{err}），拒绝执行——请先在配置中改强，"
            "勿用 admin123 等已知弱口令"
        )
        return 1
    from docspace.user_management import get_user_management_service

    service = get_user_management_service()

    legacy = (
        session.query(User)
        .filter(
            User.role == "admin", User.username == _LEGACY_ADMIN_NAME, User.is_deleted.is_(False)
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
                    f"无法改名，超管保留原名 {legacy.username!r}，仅重置密码。"
                    "处理占用后可重跑本脚本完成改名。"
                )
            else:
                legacy.username = username
                print(f"已改名: 旧默认超管 {_LEGACY_ADMIN_NAME} → {username}（id={legacy.id}）")
        service.set_administrator_password(session, legacy, password)
        session.commit()
        print("已重置该超管密码（argon2 哈希落库，不存明文）。")
        print(
            f"完成。请用账号 {username} + 配置中的密码登录管理后台，"
            "并尽快在「用户」页吊销旧泄露的 API key。"
        )
        return 0

    target = (
        session.query(User)
        .filter(User.role == "admin", User.username == username, User.is_deleted.is_(False))
        .first()
    )
    if target is not None:
        service.set_administrator_password(session, target, password)
        session.commit()
        print(f"已重置超管 {username}（id={target.id}）的密码（幂等，无改名动作）。")
        return 0

    print("未找到可迁移的超管账号：库中既无旧默认 admin，也无配置用户名下的超管。")
    print("若为全新库，请先执行 python -m scripts.init_db 初始化。")
    return 1


def main() -> int:
    init_engine()
    with session_scope() as session:
        return reset_admin(session)


if __name__ == "__main__":
    sys.exit(main())

"""读取管理员的同步密钥（运维用：密钥以密文存在库里，可解密查看）。

给脚本同步用；每个 admin/dept_admin 各有一把，改密码不影响，可在后台
「同步密钥」里查看，或由本命令读出后写进部署机的环境变量。

用法::

    python -m scripts.sync_key --username ry19
    python -m scripts.sync_key --username ry19 --json
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.db import init_engine, session_scope
from docspace.models import User
from docspace.sync_credentials import ensure_sync_key, read_sync_key


def main(argv=None):
    parser = argparse.ArgumentParser(description="读取管理员的同步密钥")
    parser.add_argument("--username", required=True, help="管理员用户名（admin / dept_admin）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（便于部署脚本解析）")
    args = parser.parse_args(argv)

    init_engine()
    with session_scope() as session:
        user = (
            session.query(User)
            .filter(User.username == args.username, User.is_deleted.is_(False))
            .first()
        )
        if user is None:
            sys.exit("用户不存在：%s" % args.username)
        if user.role not in ("admin", "dept_admin"):
            sys.exit("该用户不是管理员，没有同步密钥：%s（role=%s）" % (args.username, user.role))
        ensure_sync_key(session, user)
        try:
            key = read_sync_key(session, user)
        except RuntimeError as exc:
            sys.exit("读取同步密钥失败：%s（请检查 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY）" % exc)
        if not key:
            sys.exit("该用户尚未初始化同步密钥，请先执行数据库升级")
        payload = {"username": user.username, "user_id": user.id, "sync_key": key}

    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(key)
    return 0


if __name__ == "__main__":
    sys.exit(main())

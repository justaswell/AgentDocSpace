"""生产初始化：建表 + 必要基线数据（租户 / 初始超管 / 共享区 / 资质库）+ 签发 MCP 密钥。

与 `scripts.init_db` 的区别：**不创建演示租户和演示用户**（legal1/tech1 等），
只创建系统跑起来必需的数据，供生产首次部署使用。

幂等（可重复执行）：
- 已有同名租户 → 直接复用；已有租户但名字不一致 → 拒绝，需显式 --tenant-id
- 已有超管 → 保留（默认不改密码，--reset-password 才重置）
- 已有 MCP 密钥 → 原样解密读出并打印，不轮换（避免打断已接入的 agent）

用法::

    python -m scripts.bootstrap
    python -m scripts.bootstrap --tenant-name 泰州电信 --admin-username ry19
    python -m scripts.bootstrap --tenant-id 1 --reset-password --with-vendor
    python -m scripts.bootstrap --no-key
"""
import argparse
import json
import sys
from pathlib import Path

# 使 `python -m scripts.xxx` 无需安装包也能导入 src/ 下的 docspace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.admin_auth import hash_password, password_strength_error
from docspace.config import settings
from docspace.credentials import issue_user_key, read_user_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Department, Tenant, User
from docspace.qualifications import ensure_qualification_department
from scripts.upgrade import upgrade_engine

SHARED_DEPT_NAME = "共享区"


class BootstrapError(RuntimeError):
    pass


def _resolve_tenant(session, tenant_id: int | None, name: str) -> tuple[Tenant, bool]:
    """返回（租户, 是否本次新建）。"""
    if tenant_id is not None:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise BootstrapError(f"指定的租户不存在: id={tenant_id}")
        return tenant, False

    tenants = session.query(Tenant).order_by(Tenant.id).all()
    for tenant in tenants:
        if tenant.name == name:
            return tenant, False
    if tenants:
        existing = ", ".join(f"{t.id}:{t.name}" for t in tenants)
        raise BootstrapError(
            f"库中已有租户（{existing}），但名称与 {name!r} 不一致。"
            "为避免误建多租户，请用 --tenant-id 指定复用哪个租户，"
            "或把 --tenant-name 改成已有名称"
        )
    tenant = Tenant(name=name)
    session.add(tenant)
    session.flush()
    return tenant, True


def _ensure_admin(session, tenant: Tenant, username: str, password: str,
                  reset_password: bool) -> tuple[User, bool]:
    password = password or ""
    user = session.query(User).filter(User.username == username).first()
    if user is not None:
        if user.is_deleted:
            raise BootstrapError(f"用户名 {username!r} 已被已删除账号占用，请换名")
        if user.role != "admin" or user.tenant_id != tenant.id:
            raise BootstrapError(
                f"用户名 {username!r} 已存在，但不是本租户的超管"
                f"（role={user.role}, tenant_id={user.tenant_id}）"
            )
        if reset_password:
            err = password_strength_error(password)
            if err:
                raise BootstrapError(f"初始超管密码过弱（{err}），拒绝重置")
            user.password_hash = hash_password(password)
            session.flush()
        return user, False

    if not password:
        raise BootstrapError("初始超管密码为空：请配置 DOCSPACE_SEED_ADMIN_PASSWORD")
    err = password_strength_error(password)
    if err:
        raise BootstrapError(f"初始超管密码过弱（{err}），拒绝创建")

    user = User(tenant_id=tenant.id, username=username, role="admin",
                password_hash=hash_password(password), status="active")
    session.add(user)
    session.flush()
    return user, True


def _ensure_shared_department(session, tenant: Tenant) -> bool:
    """权限模型默认「共享区对所有人生效」，生产基线必须存在。"""
    dept = (session.query(Department)
            .filter(Department.tenant_id == tenant.id,
                    Department.name == SHARED_DEPT_NAME)
            .first())
    if dept is not None:
        if not dept.is_shared:
            dept.is_shared = True
            session.flush()
        return False
    session.add(Department(tenant_id=tenant.id, name=SHARED_DEPT_NAME, is_shared=True))
    session.flush()
    return True


def _ensure_vendor(session, username: str, password: str) -> tuple[User, bool]:
    user = session.query(User).filter(User.username == username).first()
    if user is not None:
        if user.role != "vendor":
            raise BootstrapError(f"用户名 {username!r} 已存在且不是厂商账号")
        return user, False
    err = password_strength_error(password or "")
    if err:
        raise BootstrapError(f"厂商密码过弱（{err}），拒绝创建")
    user = User(tenant_id=None, username=username, role="vendor",
                password_hash=hash_password(password), status="active")
    session.add(user)
    session.flush()
    return user, True


def bootstrap(tenant_id: int | None, tenant_name: str, admin_username: str,
              admin_password: str, reset_password: bool, with_key: bool,
              with_vendor: bool) -> dict:
    init_engine()
    version = upgrade_engine(get_engine())

    with session_scope() as session:
        tenant, tenant_created = _resolve_tenant(session, tenant_id, tenant_name)
        shared_created = _ensure_shared_department(session, tenant)
        qualification = ensure_qualification_department(session, tenant.id)
        admin, admin_created = _ensure_admin(
            session, tenant, admin_username, admin_password, reset_password)

        key = None
        key_state = "skipped"
        if with_key:
            if admin.api_key_hash:
                try:
                    key = read_user_key(session, admin)
                    key_state = "existing"
                except Exception as exc:  # 主密钥变更/迁移未完成：不擅自轮换
                    key_state = "unavailable"
                    print(f"警告: 已有 MCP 密钥但无法解密（{exc}）。"
                          "为避免打断已接入的客户端，本次不重新签发。",
                          file=sys.stderr)
            else:
                key = issue_user_key(session, admin)
                key_state = "issued"

        vendor = None
        vendor_created = False
        if with_vendor:
            vendor, vendor_created = _ensure_vendor(
                session, settings.seed_vendor_username, settings.seed_vendor_password)

        result = {
            "schema_version": version,
            "tenant_id": tenant.id,
            "tenant_name": tenant.name,
            "tenant_created": tenant_created,
            "shared_department_created": shared_created,
            "qualification_department_id": qualification.id,
            "admin_username": admin.username,
            "admin_user_id": admin.id,
            "admin_created": admin_created,
            "password_reset": bool(reset_password and not admin_created),
            "mcp_key_state": key_state,
            "mcp_key": key,
            "vendor_username": vendor.username if vendor else None,
            "vendor_created": vendor_created,
        }
        session.commit()

    print("生产基线数据已就绪（未创建演示数据）：")
    print(f"  租户: {result['tenant_name']} (id={result['tenant_id']})")
    print(f"  超管: {result['admin_username']}")
    print(f"  MCP 密钥: {result['mcp_key_state']}")
    print(json.dumps(result, ensure_ascii=False))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentDocSpace 生产初始化（只建必要数据）")
    parser.add_argument("--tenant-id", type=int, default=None,
                        help="复用已有租户 id（多租户库必须显式指定）")
    parser.add_argument("--tenant-name", default="默认企业",
                        help="租户名称（默认 默认企业）")
    parser.add_argument("--admin-username", default=settings.seed_admin_username,
                        help=f"初始超管用户名（默认 {settings.seed_admin_username}）")
    parser.add_argument("--admin-password", default=settings.seed_admin_password,
                        help="初始超管密码（默认取 DOCSPACE_SEED_ADMIN_PASSWORD）")
    parser.add_argument("--reset-password", action="store_true",
                        help="超管已存在时也重置密码（默认保留原密码）")
    parser.add_argument("--no-key", action="store_true",
                        help="不签发/读取超管 MCP 密钥")
    parser.add_argument("--with-vendor", action="store_true",
                        help="同时创建厂商账号（默认不创建）")
    args = parser.parse_args(argv)

    try:
        bootstrap(
            tenant_id=args.tenant_id,
            tenant_name=args.tenant_name,
            admin_username=args.admin_username,
            admin_password=args.admin_password,
            reset_password=args.reset_password,
            with_key=not args.no_key,
            with_vendor=args.with_vendor,
        )
    except BootstrapError as exc:
        print(f"初始化失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

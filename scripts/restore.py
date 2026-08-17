"""恢复：从备份目录还原视图文件/配置/MySQL/MinIO。"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy.engine import make_url

from docspace.config import settings


def _manifest(backup_dir: str) -> dict:
    p = Path(backup_dir) / "manifest.json"
    if not p.exists():
        raise FileNotFoundError(f"备份目录缺少 manifest.json: {backup_dir}")
    return json.loads(p.read_text(encoding="utf-8"))


def restore_view_files(backup_dir: str, views_dir: str | None = None) -> int:
    """把备份的 views 文件复制回视图目录（合并，覆盖同名）。"""
    src = Path(backup_dir) / "views"
    dst = Path(views_dir) if views_dir else Path(settings.views_dir)
    if not src.exists():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in src.iterdir():
        if f.is_file():
            shutil.copy2(f, dst / f.name)
            n += 1
    return n


def restore_config(backup_dir: str, config_path: str | None = None) -> None:
    src = Path(backup_dir) / "config.env"
    if src.exists():
        shutil.copy2(src, config_path or ".env")


def restore_mysql(backup_dir: str, apply: bool = False) -> None:
    """MySQL 恢复：--apply 时执行 mysql < dump.sql，否则打印命令。"""
    dump = Path(backup_dir) / "mysql" / "dump.sql"
    if not dump.exists():
        raise FileNotFoundError(f"备份缺少 MySQL dump: {dump}")
    u = make_url(settings.db_url)
    cmd = ["mysql", "-h", u.host, "-P", str(u.port or 3306), "-u", u.username or "root"]
    if u.password:
        cmd += [f"-p{u.password}"]
    cmd.append(u.database or "")
    if apply:
        with open(dump, "rb") as f:
            subprocess.run(cmd, check=True, stdin=f)
        print("MySQL 已恢复")
    else:
        print("恢复命令（确认后加 --apply 执行）：")
        print("  " + " ".join(cmd) + " < " + str(dump))


def restore_minio(backup_dir: str, apply: bool = False) -> None:
    """MinIO 恢复：上传备份对象；--apply 时执行。"""
    src = Path(backup_dir) / "minio"
    if not src.exists() or not any(src.iterdir()):
        return
    if not apply:
        print("MinIO 恢复：确认后加 --apply 执行（对象将上传到原 bucket）")
        return
    from minio import Minio

    client = Minio(settings.minio_endpoint, access_key=settings.minio_access_key,
                   secret_key=settings.minio_secret_key, secure=settings.minio_secure)
    for bucket_dir in src.iterdir():
        bucket = bucket_dir.name
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
        for f in bucket_dir.rglob("*"):
            if f.is_file():
                key = f.relative_to(bucket_dir).as_posix()
                client.fput_object(bucket, key, str(f))
    print("MinIO 已恢复")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="从备份恢复 docspace 数据")
    parser.add_argument("--backup", required=True, help="备份目录（含 manifest.json）")
    parser.add_argument("--apply", action="store_true", help="实际执行 MySQL/MinIO 恢复")
    args = parser.parse_args()
    _manifest(args.backup)  # 校验
    n = restore_view_files(args.backup)
    restore_config(args.backup)
    print(f"视图文件已恢复 {n} 个；config 已恢复")
    restore_mysql(args.backup, apply=args.apply)
    restore_minio(args.backup, apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())

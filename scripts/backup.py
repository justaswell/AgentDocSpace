"""备份：MySQL dump + MinIO 对象递归 + 视图文件 + 配置，产物带时间戳目录与 manifest。"""
import datetime
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy.engine import make_url

from docspace.config import settings


def _mysql_dump(url, dest: Path) -> None:
    """mysqldump 单事务导出（含存储过程）。"""
    u = make_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["mysqldump", "--single-transaction", "--routines", "-h", u.host,
           "-P", str(u.port or 3306), "-u", u.username or "root"]
    if u.password:
        cmd += [f"-p{u.password}"]
    cmd.append(u.database or "")
    with open(dest, "wb") as f:
        subprocess.run(cmd, check=True, stdout=f)


def _minio_dump(dest: Path) -> dict:
    """递归下载全部 bucket 对象；返回 {bucket: 对象数}。"""
    from minio import Minio

    client = Minio(settings.minio_endpoint, access_key=settings.minio_access_key,
                   secret_key=settings.minio_secret_key, secure=settings.minio_secure)
    counts: dict[str, int] = {}
    if settings.minio_bucket:
        buckets = [settings.minio_bucket]
        prefix = settings.minio_key_prefix.strip("/")
        prefix = f"{prefix}/" if prefix else "t"
    else:
        buckets = [b.name for b in client.list_buckets() if b.name.startswith("docspace-t")]
        prefix = ""
    for bucket in buckets:
        bdir = dest / bucket
        n = 0
        for obj in client.list_objects(bucket, prefix=prefix, recursive=True):
            target = bdir / obj.object_name
            target.parent.mkdir(parents=True, exist_ok=True)
            client.fget_object(bucket, obj.object_name, str(target))
            n += 1
        counts[bucket] = n
    return counts


def backup_to(outdir: str, views_dir: str | None = None, config_path: str | None = None,
              with_mysql: bool = True, with_minio: bool = True) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "mysql").mkdir(exist_ok=True)
    (out / "minio").mkdir(exist_ok=True)
    (out / "views").mkdir(exist_ok=True)

    manifest = {
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "app_version": "m5",
        "with_mysql": with_mysql,
        "with_minio": with_minio,
        "views_files": 0,
        "minio_objects": {},
    }
    if with_mysql:
        _mysql_dump(settings.db_url, out / "mysql" / "dump.sql")
        manifest["dump_bytes"] = (out / "mysql" / "dump.sql").stat().st_size
    if with_minio:
        manifest["minio_objects"] = _minio_dump(out / "minio")
    vdir = Path(views_dir) if views_dir else Path(settings.views_dir)
    if vdir.exists():
        for f in vdir.iterdir():
            if f.is_file():
                shutil.copy2(f, out / "views" / f.name)
                manifest["views_files"] += 1
    if config_path and Path(config_path).exists():
        shutil.copy2(config_path, out / "config.env")
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return manifest


def find_backup(backups_dir: str) -> Path:
    """找最新含 manifest.json 的备份目录。"""
    base = Path(backups_dir)
    cands = [p for p in base.iterdir()
             if p.is_dir() and (p / "manifest.json").exists()]
    if not cands:
        raise FileNotFoundError(f"未找到备份（{backups_dir}）")
    return max(cands, key=lambda p: p.name)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="备份 docspace 数据")
    parser.add_argument("--outdir", default="./backups",
                        help="备份根目录（默认 ./backups/<时间戳>/）")
    parser.add_argument("--no-mysql", action="store_true", help="跳过 MySQL dump")
    parser.add_argument("--no-minio", action="store_true", help="跳过 MinIO 对象")
    args = parser.parse_args()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = str(Path(args.outdir) / stamp)
    env_path = ".env" if Path(".env").exists() else None
    m = backup_to(outdir, config_path=env_path,
                  with_mysql=not args.no_mysql, with_minio=not args.no_minio)
    print(f"备份完成: {outdir}")
    print(json.dumps(m, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())

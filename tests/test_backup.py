import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from backup import backup_to, find_backup
from restore import restore_view_files, restore_config


@pytest.fixture()
def fake_env(tmp_path):
    """模拟环境：视图目录 + 配置文件 + 本地存储。"""
    views = tmp_path / "views"
    views.mkdir()
    (views / "doc-1.md").write_text("# 文档一", encoding="utf-8")
    cfg = tmp_path / ".env"
    cfg.write_text("DOCSPACE_VIEWS_DIR=.views\n", encoding="utf-8")
    return tmp_path, views, cfg


def test_backup_structure(fake_env, monkeypatch):
    tmp_path, views, cfg = fake_env
    outdir = tmp_path / "out"

    # 只备份视图与配置（不连 MySQL/MinIO）
    result = backup_to(str(outdir), views_dir=str(views), config_path=str(cfg),
                       with_mysql=False, with_minio=False)
    assert (outdir / "views" / "doc-1.md").exists()
    assert (outdir / "config.env").exists()
    manifest = json.loads((outdir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["views_files"] == 1
    assert manifest["with_mysql"] is False


def test_restore_view_files(fake_env):
    tmp_path, views, cfg = fake_env
    outdir = tmp_path / "out"
    backup_to(str(outdir), views_dir=str(views), config_path=str(cfg),
              with_mysql=False, with_minio=False)
    # 破坏后恢复
    views.joinpath("doc-1.md").unlink()
    restore_view_files(str(outdir), views_dir=str(views))
    assert (views / "doc-1.md").exists()
    assert (views / "doc-1.md").read_text(encoding="utf-8") == "# 文档一"


def test_find_backup(tmp_path):
    b = tmp_path / "backups" / "20260817-120000"
    b.mkdir(parents=True)
    (b / "manifest.json").write_text("{}", encoding="utf-8")
    found = find_backup(str(tmp_path / "backups"))
    assert found.name == "20260817-120000"

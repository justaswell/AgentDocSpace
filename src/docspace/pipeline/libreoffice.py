import shutil
import subprocess
import tempfile
from pathlib import Path

from docspace.pipeline import Extraction
from docspace.pipeline import excel, ppt, word

_TARGET = {
    "doc": ("docx", word),
    "ppt": ("pptx", ppt),
    "xls": ("xlsx", excel),
}


def soffice_available() -> bool:
    return shutil.which("soffice") is not None


def _convert(data: bytes, fmt: str) -> bytes:
    """LibreOffice 无头转换：老格式 → OOXML，返回转换后文件字节。"""
    if not soffice_available():
        raise EnvironmentError("未安装 LibreOffice（soffice），无法转换老格式文档")
    target_ext, _ = _TARGET[fmt]
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / f"input.{fmt}"
        src.write_bytes(data)
        # UserInstallation 指向临时目录：soffice 首次运行需写用户配置，
        # HOME 只读/无 HOME 环境下必须显式指定可写目录
        subprocess.run(
            ["soffice", f"-env:UserInstallation=file://{tmpdir}/lo_profile",
             "--headless", "--convert-to", target_ext,
             "--outdir", str(tmpdir), str(src)],
            check=True, capture_output=True, timeout=120,
        )
        out = tmpdir / f"input.{target_ext}"
        return out.read_bytes()


def extract(data: bytes, fmt: str) -> Extraction:
    target_ext, parser = _TARGET[fmt]
    converted = _convert(data, fmt)
    result = parser.extract(converted)
    result.note = f"原格式 {fmt} 经 LibreOffice 无头转换后解析"
    return result

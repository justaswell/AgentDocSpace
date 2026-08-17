from docspace.pipeline import extract
from docspace.pipeline.libreoffice import soffice_available


def test_soffice_detection():
    # 断言函数存在且返回 bool（本机可能装也可能没装，不强制）
    assert isinstance(soffice_available(), bool)


def test_doc_without_soffice_is_none(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert extract("doc", b"whatever") is None
    assert extract("ppt", b"whatever") is None
    assert extract("xls", b"whatever") is None

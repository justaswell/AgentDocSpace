import pytest

from docspace.admin_auth import create_token, decode_token, hash_password, verify_password


def test_password_roundtrip():
    h = hash_password("admin123")
    assert h != "admin123"
    assert verify_password("admin123", h) is True
    assert verify_password("wrong", h) is False


def test_token_roundtrip():
    t = create_token(1, 1, "admin", "secret")
    data = decode_token(t, "secret")
    assert data["user_id"] == 1 and data["role"] == "admin"
    with pytest.raises(Exception):
        decode_token(t, "wrong-secret")

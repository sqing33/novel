import base64
import os
import types

import pytest
from fastapi import HTTPException

from novel import local_keys

non_windows = pytest.mark.skipif(os.name == "nt", reason="仅非 Windows 生效")


@non_windows
def test_env_wins_over_stored_values(monkeypatch):
    monkeypatch.setenv("NOVEL_API_KEY", " env-text ")
    monkeypatch.setenv("NOVEL_IMAGE_API_KEY", "env-image")
    out = local_keys.unprotect(
        {"model": "m", "key": "stale", "key_sealed": "x", "image_key_sealed": "y"}
    )
    assert out == {"model": "m", "key": "env-text", "image_key": "env-image"}


@non_windows
def test_without_env_keeps_original_logic(monkeypatch):
    monkeypatch.setenv("NOVEL_API_KEY", "   ")
    assert local_keys.unprotect({"model": "m", "key_sealed": "x"}) == {"model": "m"}
    assert local_keys.from_env("key") == ""


@non_windows
def test_env_key_is_never_stored(monkeypatch):
    monkeypatch.setenv("NOVEL_API_KEY", "env-text")
    monkeypatch.setenv("NOVEL_IMAGE_API_KEY", "env-image")
    stored = local_keys.protect(
        {"model": "m", "key": "env-text", "image_key": "env-image", "image_url": ""}
    )
    assert stored == {"model": "m", "image_url": ""}


@non_windows
def test_key_typed_in_settings_is_refused(monkeypatch):
    monkeypatch.setenv("NOVEL_API_KEY", "env-text")
    with pytest.raises(HTTPException) as exc:
        local_keys.protect({"key": "typed-in-settings"})
    assert exc.value.status_code == 422 and "NOVEL_API_KEY" in exc.value.detail
    assert "typed-in-settings" not in str(exc.value.detail)


@non_windows
def test_without_env_settings_key_still_refused():
    with pytest.raises(HTTPException) as exc:
        local_keys.protect({"image_key": "typed-in-settings"})
    assert exc.value.status_code == 422


def test_windows_path_ignores_env(monkeypatch):
    monkeypatch.setenv("NOVEL_API_KEY", "env-text")
    monkeypatch.setenv("NOVEL_IMAGE_API_KEY", "env-image")
    monkeypatch.setattr(
        local_keys, "os", types.SimpleNamespace(name="nt", environ=os.environ)
    )
    monkeypatch.setattr(
        local_keys,
        "crypt",
        lambda raw, *, decrypt: raw[7:] if decrypt else b"sealed:" + raw,
    )
    stored = local_keys.protect(
        {"model": "m", "key": "win-text", "image_key": "win-image"}
    )
    assert stored == {
        "model": "m",
        "key_sealed": base64.b64encode(b"sealed:win-text").decode("ascii"),
        "image_key_sealed": base64.b64encode(b"sealed:win-image").decode("ascii"),
    }
    assert local_keys.unprotect(dict(stored)) == {
        "model": "m",
        "key": "win-text",
        "image_key": "win-image",
    }

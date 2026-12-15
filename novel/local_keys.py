"""Protect provider credentials with the current Windows user's DPAPI."""

import base64
import ctypes as ct
import os

from fastapi import HTTPException


class Blob(ct.Structure):
    _fields_ = [("length", ct.c_uint32), ("ptr", ct.c_void_p)]


def crypt(raw: bytes, *, decrypt: bool) -> bytes:
    buffer = ct.create_string_buffer(raw)
    source = Blob(len(raw), ct.cast(buffer, ct.c_void_p))
    target = Blob()
    dll = ct.windll.crypt32
    call = dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    if not call(ct.byref(source), None, None, None, None, 1, ct.byref(target)):
        raise HTTPException(500, "无法用当前 Windows 账户处理本地模型密钥")
    try:
        return ct.string_at(target.ptr, target.length)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(target.ptr))


def protect(config):
    stored = config.copy()
    for field in ("key", "image_key"):
        value = stored.pop(field, "")
        if not value:
            continue
        if os.name != "nt":
            raise HTTPException(422, "此版本仅支持在 Windows 安全保存密钥")
        stored[field + "_sealed"] = base64.b64encode(
            crypt(value.encode(), decrypt=False)
        ).decode("ascii")
    return stored


def unprotect(stored):
    for field in ("key", "image_key"):
        value = stored.pop(field + "_sealed", None)
        if value and os.name == "nt":
            try:
                stored[field] = crypt(base64.b64decode(value), decrypt=True).decode()
            except (ValueError, HTTPException):
                stored[field] = ""
    return stored

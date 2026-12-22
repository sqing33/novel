"""Protect provider credentials with the current Windows user's DPAPI.

其他系统不落盘：密钥只从环境变量读取，不写数据库、不写文件。
"""

import base64
import ctypes as ct
import os

from fastapi import HTTPException

_ENV = {"key": "NOVEL_API_KEY", "image_key": "NOVEL_IMAGE_API_KEY"}


class Blob(ct.Structure):
    _fields_ = [("length", ct.c_uint32), ("ptr", ct.c_void_p)]


def from_env(field):
    """非 Windows 下该字段的密钥，环境变量优先；Windows 恒为空串，保持原行为。"""
    if os.name == "nt":
        return ""
    return (os.environ.get(_ENV[field]) or "").strip()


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
            # 环境变量给出的密钥直接跳过，不写入任何存储；设置里新填的密钥仍拒绝。
            if value != from_env(field):
                raise HTTPException(
                    422,
                    "此版本仅支持在 Windows 安全保存密钥；当前系统请改用环境变量 "
                    + _ENV[field],
                )
            continue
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
        if env := from_env(field):
            stored[field] = env
    return stored

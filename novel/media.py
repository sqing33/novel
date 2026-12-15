"""Local image gallery, OpenAI-compatible illustrations and downloads."""

import base64
import ipaddress
import json
import re
import socket
import sqlite3
from io import BytesIO
from typing import Literal

import httpx
from fastapi import APIRouter, Form, HTTPException, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from .exports import export_book
from .store import book_data, db, home, insert, one, settings, uid, update


class MediaRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                field = exc.errors()[0]["loc"][-1]
                raise HTTPException(422, f"图片请求参数无效，请检查 {field}") from None
            except (sqlite3.Error, OSError):
                raise HTTPException(
                    500, "无法读写数据，请检查存储空间和目录权限"
                ) from None

        return handle


api = APIRouter(route_class=MediaRoute)
_LIMIT = 16 * 1024 * 1024


class Picture(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    kind: Literal["character", "scene"]
    name: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    prompt: str = Field(default="", max_length=16000)
    chapter_id: str | None = None
    paragraph: int = Field(default=1, ge=1, le=2147483647, strict=True)
    reference_id: str | None = None


class Selection(BaseModel):
    selected: StrictBool
    paragraph: int | None = Field(default=None, ge=1, le=2147483647, strict=True)


def _path(key):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise HTTPException(404, "图片不存在")
    root = home() / "images"
    path = root / f"{key}.png"
    if root.is_symlink() or root.is_junction() or path.is_symlink():
        raise HTTPException(409, "图片路径异常")
    return path


def _read_png(key):
    try:
        with _path(key).open("rb") as source:
            raw = source.read(_LIMIT + 1)
    except OSError:
        raise HTTPException(404, "本地图片缺失或不可读，请重新上传或取消选用") from None
    if len(raw) > _LIMIT or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(409, "本地图片异常，请重新上传或取消选用")
    return raw


_PIXELS = 16_000_000


def _normalize(raw, upstream):
    bad = 502 if upstream else 422
    if len(raw) > _LIMIT:
        raise HTTPException(502 if upstream else 413, "图片不能超过 16 MiB")
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
            oversized = image.width * image.height > _PIXELS
            if (oversized and not upstream) or getattr(image, "is_animated", False):
                raise HTTPException(bad, "只支持不超过 1600 万像素的静态图片")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            image.info.clear()
            if oversized:
                # 上游模型（如 MiniMax-H3-Image）可能返回更高分辨率，入库前缩到上限内。
                scale = (_PIXELS / (image.width * image.height)) ** 0.5
                image = image.resize(
                    (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                    Image.Resampling.LANCZOS,
                )
            result = BytesIO()
            image.save(result, format="PNG")
            while upstream and result.tell() > _LIMIT and min(image.size) > 64:
                image = image.resize(
                    (int(image.width * 0.8), int(image.height * 0.8)),
                    Image.Resampling.LANCZOS,
                )
                result = BytesIO()
                image.save(result, format="PNG")
    except (
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
        OverflowError,
    ):
        raise HTTPException(
            bad, "无法解码图片，请使用有效的 PNG、JPEG 或 WebP"
        ) from None
    if result.tell() > _LIMIT:
        raise HTTPException(502 if upstream else 413, "转为 PNG 后图片超过 16 MiB")
    return result.getvalue()


def _check(c, book_id, spec):
    one(c, "books", book_id)
    if (
        spec.chapter_id
        and not c.execute(
            "SELECT 1 FROM chapters WHERE id=? AND book_id=?",
            (spec.chapter_id, book_id),
        ).fetchone()
    ):
        raise HTTPException(404, "本书中找不到此章节")
    if spec.reference_id:
        ref = one(c, "assets", spec.reference_id)
        if ref["book_id"] != book_id:
            raise HTTPException(404, "本书中找不到此参考图")
        return ref


def _save(book_id, spec, raw, cost=0.0, *, upstream=False):
    png = _normalize(raw, upstream)
    key = uid()
    path = _path(key)
    created = False
    try:
        with db() as c:
            _check(c, book_id, spec)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            with path.open("xb") as target:
                created = True
                target.write(png)
            asset = insert(
                c,
                "assets",
                {
                    "id": key,
                    "book_id": book_id,
                    "name": spec.name,
                    "kind": spec.kind,
                    "prompt": spec.prompt,
                    "url": f"/api/images/{key}",
                    "selected": False,
                    "chapter_id": spec.chapter_id or "",
                    "paragraph": spec.paragraph,
                    "cost": cost,
                },
            )
        asset["selected"] = False
        return asset
    except Exception:
        if created:
            path.unlink(missing_ok=True)
        raise


def _request(client, method, url, limit, **kwargs):
    with client.stream(method, url, **kwargs) as response:
        if not response.is_success:
            raise HTTPException(
                502, f"图片服务返回 HTTP {response.status_code}，请检查配置与额度"
            )
        output = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if len(output) + len(chunk) > limit:
                raise HTTPException(502, "图片服务响应过大")
            output.extend(chunk)
        return output


_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")


def _public(address):
    ip = ipaddress.ip_address(address)
    # 本机 TUN 代理（Clash/mihomo）把域名映射到 RFC 2544 基准测试段；该段不可直连公网，
    # 也不同于内网地址，只在本机代理按原域名出站时可达。
    return ip.is_global or ip in _FAKE_IP


def _download(url, base):
    # Local compatibility servers may return their own URLs. Other origins must be public HTTPS.
    target = httpx.URL(url)
    if target.userinfo or not target.host:
        raise ValueError
    if (target.scheme, target.host, target.port) != (base.scheme, base.host, base.port):
        if target.scheme != "https":
            raise ValueError
        addresses = socket.getaddrinfo(
            target.host, target.port or 443, type=socket.SOCK_STREAM
        )
        if not addresses or any(not _public(a[4][0]) for a in addresses):
            raise ValueError
    # Use a fresh client so neither authorization nor provider cookies are sent to storage.
    with httpx.Client(timeout=60) as client:
        return _request(client, "GET", target, _LIMIT)


def _generate(spec, ref, config):
    if not config["image_url"] or not config["image_model"]:
        raise HTTPException(400, "请先配置图片服务地址和模型")
    direction = (
        "角色定妆，单人正面，背景简洁，清晰呈现面容、发型与服饰。"
        if spec.kind == "character"
        else "小说场景插图，突出人物动作、环境与光影。"
    )
    if ref:
        direction += f"保持参考图「{ref['name']}」中的人物特征与画风一致。"
    payload = {
        "model": config["image_model"],
        "prompt": f"{direction}\n{spec.name}\n{spec.prompt}",
    }
    headers = (
        {"Authorization": f"Bearer {config['image_key']}"}
        if config["image_key"]
        else {}
    )
    if ref:
        endpoint = "edits"
        params = {
            "data": payload,
            "files": {"image": ("reference.png", _read_png(ref["id"]), "image/png")},
        }
    else:
        endpoint = "generations"
        params = {"json": payload}
    try:
        base = httpx.URL(config["image_url"].rstrip("/"))
        if (
            base.scheme not in ("http", "https")
            or not base.host
            or base.userinfo
            or base.query
            or base.fragment
        ):
            raise HTTPException(400, "图片服务地址无效")
        with httpx.Client(timeout=httpx.Timeout(300, connect=15)) as client:
            raw = _request(
                client,
                "POST",
                f"{base}/images/{endpoint}",
                2 * _LIMIT,
                headers=headers,
                **params,
            )
        item = json.loads(raw)["data"][0]
        encoded = item.get("b64_json")
        if isinstance(encoded, str) and encoded.strip():
            return base64.b64decode(encoded, validate=True)
        if isinstance(item.get("url"), str) and item["url"].strip():
            return _download(item["url"], base)
        raise ValueError
    except httpx.TimeoutException:
        raise HTTPException(504, "图片服务超时，请核对服务端记录后再重试") from None
    except (httpx.HTTPError, OSError):
        raise HTTPException(
            502, "图片服务连接或下载失败，请检查服务地址与网络"
        ) from None
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        RecursionError,
        httpx.InvalidURL,
    ):
        raise HTTPException(
            502, "图片服务未返回有效的 b64_json 或可下载的图片地址"
        ) from None


@api.post("/books/{id}/images")
def generate_image(id: str, spec: Picture):
    if not spec.prompt:
        raise HTTPException(422, "请输入图片描述")
    with db(False) as c:
        ref = _check(c, id, spec)
    config = settings()
    raw = _generate(spec, ref, config)
    return _save(id, spec, raw, config["image_price"], upstream=True)


@api.post("/books/{id}/upload")
def upload_image(
    id: str,
    file: UploadFile,
    kind: str = Form(),
    name: str = Form(),
    prompt: str = Form(""),
    chapter_id: str = Form(""),
    paragraph: int = Form(1),
    reference_id: str = Form(""),
):
    try:
        spec = Picture(
            kind=kind,
            name=name,
            prompt=prompt,
            chapter_id=chapter_id,
            paragraph=paragraph,
            reference_id=reference_id,
        )
    except ValidationError:
        raise HTTPException(422, "请检查图片类型、名称、描述和段落序号") from None
    return _save(id, spec, file.file.read(_LIMIT + 1))


@api.get("/images/{id}")
def image(id: str):
    with db(False) as c:
        one(c, "assets", id)
    return Response(
        _read_png(id),
        media_type="image/png",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@api.patch("/images/{id}")
def select_image(id: str, selection: Selection):
    with db() as c:
        changes = selection.model_dump(exclude_none=True)
        asset = update(c, "assets", id, changes)
        asset["selected"] = bool(asset["selected"])
        return asset


@api.get("/books/{id}/export/{fmt}")
def export(id: str, fmt: str):
    return export_book(book_data(id), fmt, _read_png)

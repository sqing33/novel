import base64
import json
import socket
import sqlite3
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from novel import media, store

BOOK = "/api/books/b"
SPEC = {"kind": "character", "name": "小雨", "prompt": "蓝色短发"}


def sample(fmt="PNG"):
    stream = BytesIO()
    Image.new("RGB", (3, 2), "purple").save(stream, fmt)
    return stream.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    with store.db() as c:
        c.executemany(
            "INSERT INTO books(id,title) VALUES (?,?)",
            [("b", "风 & <雨>"), ("other", "别书")],
        )
        c.executemany(
            "INSERT INTO chapters(id,book_id,idx,title,content,status) VALUES (?,?,?,?,?,?)",
            [
                ("two", "b", 2, "末章", "结尾", "draft"),
                ("one", "b", 1, "初见", "甲 <云>\n\n乙 & 雾\n丙", "final"),
                ("x", "other", 1, "别章", "无关", "draft"),
            ],
        )
    app = FastAPI()
    app.include_router(media.api, prefix="/api")
    with TestClient(app) as test_client:
        yield test_client


def upload(client, **fields):
    return client.post(
        BOOK + "/upload",
        files={"file": ("../bad.jpg", sample("JPEG"))},
        data={"kind": "scene", "name": '山<雨>"', **fields},
    )


def mock_provider(monkeypatch, handler):
    monkeypatch.setattr(
        media,
        "settings",
        lambda: {
            "image_url": "https://example.test/v1/",
            "image_key": "test-only",
            "image_model": "fake",
            "image_price": 0.25,
        },
    )
    original = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )


def test_upload_select_and_export(client, tmp_path):
    asset = upload(client, chapter_id="one").json()
    assert asset["selected"] is False and asset["paragraph"] == 1 and asset["cost"] == 0
    assert not (tmp_path / "bad.jpg").exists()
    pic = client.get(asset["url"])
    assert pic.headers["content-type"] == "image/png"
    assert Image.open(BytesIO(pic.content)).size == (3, 2)
    upload(client, name="未选", chapter_id="one").raise_for_status()
    chosen = client.patch(asset["url"], json={"selected": True, "paragraph": 2}).json()
    assert chosen["selected"] is True and chosen["paragraph"] == 2
    assert store.book_data("b")["assets"][0] == chosen
    txt = client.get(BOOK + "/export/txt").text
    assert txt.index("第1章 初见") < txt.index("第2章 末章") < txt.index("结尾")
    assert "甲 <云>\n\n乙 & 雾\n丙" in txt and "无关" not in txt and "base64" not in txt
    md = client.get(BOOK + "/export/md").text
    assert md.startswith("# 风 & <雨>") and md.count("data:image/png;base64,") == 1
    assert (
        md.index("乙 & 雾")
        < md.index(base64.b64encode(pic.content).decode())
        < md.index("丙")
    )
    epub = client.get(BOOK + "/export/epub")
    assert epub.headers["content-type"] == "application/epub+zip"
    assert "filename*=UTF-8''" in epub.headers["content-disposition"]
    with ZipFile(BytesIO(epub.content)) as z:
        assert z.testzip() is None and z.namelist()[0] == "mimetype"
        assert z.getinfo("mimetype").compress_type == ZIP_STORED
        assert z.read("mimetype") == b"application/epub+zip"
        container = ET.fromstring(z.read("META-INF/container.xml"))
        package = ET.fromstring(
            z.read(container.find(".//{*}rootfile").get("full-path"))
        )
        assert (
            package.get("version") == "3.0"
            and package.find(".//{*}title").text == "风 & <雨>"
        )
        paths = {el.get("id"): el.get("href") for el in package.findall(".//{*}item")}
        assert set(z.namelist()) == {
            "mimetype",
            "META-INF/container.xml",
            "EPUB/book.opf",
        } | {"EPUB/" + p for p in paths.values()}
        spine = [paths[item.get("idref")] for item in package.findall(".//{*}itemref")]
        nav = ET.fromstring(z.read("EPUB/" + spine[0]))
        assert [a.get("href") for a in nav.findall(".//{*}a")] == spine[1:]
        body = ET.fromstring(z.read("EPUB/" + spine[1])).find("{*}body")
        assert [e.text for e in body] == [
            "第1章 初见",
            "甲 <云>",
            "乙 & 雾",
            None,
            "丙",
        ]
        image = body[3].find("{*}img")
        assert (
            image.get("alt") == asset["name"]
            and z.read("EPUB/" + image.get("src")) == pic.content
        )
        assert len([p for p in paths.values() if p.endswith(".png")]) == 1
        assert ET.fromstring(z.read("EPUB/" + spine[2])).find(".//{*}p").text == "结尾"
    off = client.patch(asset["url"], json={"selected": False}).json()
    assert (
        off["paragraph"] == 2
        and "data:image" not in client.get(BOOK + "/export/md").text
    )


def test_generation_edit_download_and_cost(client, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        if request.method == "GET":
            assert (
                "authorization" not in request.headers
                and "cookie" not in request.headers
            )
            return httpx.Response(200, content=sample())
        assert request.headers["authorization"] == "Bearer test-only"
        if request.url.path == "/v1/images/generations":
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(sample()).decode()}]}
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"url": "https://example.test/result", "b64_json": ""}
                ]
            },
            headers={"Set-Cookie": "private=test"},
        )

    mock_provider(monkeypatch, handler)
    ref = client.post(BOOK + "/images", json=SPEC).json()
    payload = json.loads(requests[0].content)
    assert payload["model"] == "fake" and SPEC["prompt"] in payload["prompt"]
    scene = {
        "kind": "scene",
        "name": "远山",
        "prompt": "雨中",
        "reference_id": ref["id"],
        "chapter_id": "one",
    }
    result = client.post(BOOK + "/images", json=scene).json()
    assert result["chapter_id"] == "one" and result["cost"] == 0.25
    assert [r.url.path for r in requests] == [
        "/v1/images/generations",
        "/v1/images/edits",
        "/result",
    ]
    edit = requests[1]
    assert edit.headers["content-type"].startswith("multipart/form-data")
    assert (
        b'name="image"' in edit.content
        and client.get(ref["url"]).content in edit.content
    )
    assert (
        "雨中".encode() in edit.content and store.book_data("b")["usage"]["cost"] == 0.5
    )


def test_external_image_url_accepts_fake_ip_and_rejects_lan(client, monkeypatch):
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=sample())
        return httpx.Response(
            200, json={"data": [{"url": "https://cdn.example.net/result.png"}]}
        )

    def resolve(address):
        return lambda host, port, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
        ]

    mock_provider(monkeypatch, handler)
    monkeypatch.setattr(media.socket, "getaddrinfo", resolve("198.18.0.230"))
    assert client.post(BOOK + "/images", json=SPEC).status_code == 200
    monkeypatch.setattr(media.socket, "getaddrinfo", resolve("192.168.1.5"))
    assert client.post(BOOK + "/images", json=SPEC).status_code == 502


def test_upstream_large_image_is_downscaled(client, monkeypatch):
    big = BytesIO()
    Image.new("RGB", (5000, 4000), "teal").save(big, "JPEG")

    def resolve(address):
        return lambda host, port, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
        ]

    monkeypatch.setattr(media.socket, "getaddrinfo", resolve("198.18.0.230"))

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=big.getvalue())
        return httpx.Response(
            200, json={"data": [{"url": "https://cdn.example.net/large.jpg"}]}
        )

    mock_provider(monkeypatch, handler)
    result = client.post(BOOK + "/images", json=SPEC)
    assert result.status_code == 200
    pic = client.get(result.json()["url"])
    assert Image.open(BytesIO(pic.content)).size[0] * Image.open(BytesIO(pic.content)).size[1] <= 16_000_000


def test_local_validation_and_ownership(client):
    asset = upload(client).json()
    assert upload(client, chapter_id="x").status_code == 404
    assert (
        client.post(
            "/api/books/other/images", json={**SPEC, "reference_id": asset["id"]}
        ).status_code
        == 404
    )
    assert client.post(BOOK + "/images", json=SPEC).status_code == 400
    assert client.get(BOOK + "/export/pdf").status_code == 400
    assert client.get("/api/images/missing").status_code == 404
    for bad in [
        client.patch(asset["url"], json={"selected": True, "paragraph": 0}),
        client.patch(asset["url"], json={"selected": "yes"}),
        client.post(BOOK + "/images", json={**SPEC, "kind": "bad"}),
        upload(client, paragraph="0"),
        upload(client, name=" "),
        client.post(
            BOOK + "/upload", data=SPEC, files={"file": ("fake.png", b"invalid")}
        ),
    ]:
        assert bad.status_code == 422 and isinstance(bad.json()["detail"], str)
    assert len(store.book_data("b")["assets"]) == 1


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(429, text="test-only"),
        httpx.Response(200, json={"data": []}),
        httpx.Response(200, json={"data": [{"b64_json": "???"}]}),
        httpx.Response(200, json={"data": [{"url": "http://127.0.0.1/private"}]}),
        httpx.Response(200, json={"data": [{"b64_json": "YQ=="}]}),
    ],
)
def test_provider_error_leaves_no_asset(client, monkeypatch, reply):
    def handler(request):
        assert request.method == "POST"
        return reply

    mock_provider(monkeypatch, handler)
    result = client.post(BOOK + "/images", json=SPEC)
    assert result.status_code == 502 and "test-only" not in result.json()["detail"]
    assert store.book_data("b")["assets"] == []


def test_shortened_draft_and_missing_image(client, monkeypatch, tmp_path):
    asset = upload(client, chapter_id="one", paragraph=3).json()
    client.patch(asset["url"], json={"selected": True}).raise_for_status()
    with store.db() as c:
        c.execute("UPDATE chapters SET content='短章' WHERE id='one'")
    md = client.get(BOOK + "/export/md").text
    assert md.index("短章") < md.index("data:image/png") < md.index("末章")
    monkeypatch.setattr(media, "_path", lambda key: tmp_path / "missing.png")
    for path in (asset["url"], BOOK + "/export/epub", BOOK + "/export/md"):
        result = client.get(path)
        assert result.status_code == 404 and "缺失" in result.json()["detail"]
    assert client.get(BOOK + "/export/txt").status_code == 200


def test_timeout_does_not_retry(client, monkeypatch):
    calls = []

    def timeout(request):
        calls.append(request.url.path)
        raise httpx.ReadTimeout("test-only")

    mock_provider(monkeypatch, timeout)
    result = client.post(BOOK + "/images", json=SPEC)
    assert result.status_code == 504 and "test-only" not in result.text
    assert calls == ["/v1/images/generations"]
    assert store.book_data("b")["usage"]["cost"] == 0


def test_database_failure_removes_file(client, monkeypatch, tmp_path):
    def fail(*args):
        raise sqlite3.OperationalError("insert failed")

    monkeypatch.setattr(media, "insert", fail)
    assert upload(client).status_code == 500
    assert not list((tmp_path / "images").iterdir())
    assert store.book_data("b")["assets"] == []

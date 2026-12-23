import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from novel import library, store


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    app = FastAPI()
    app.include_router(library.api)
    with TestClient(app) as http:
        yield http


def setup_book(client, title="渡口"):
    bid = client.post("/books", json={"title": title, "banned": "不禁"}).json()["id"]
    base = "/books/" + bid
    volume = client.post(base + "/volumes", json={"title": "第一卷"}).json()
    arc = client.post(
        base + "/arcs", json={"title": "启程", "volume_id": volume["id"]}
    ).json()
    return base, arc["id"]


def add(client, base, arc):
    return (
        "/chapters/"
        + client.post(base + "/chapters", json={"arc_id": arc}).json()["id"]
    )


def test_recompute(client):
    b, a = setup_book(client)
    paths = [add(client, b, a) for _ in range(3)]
    for path, text, val in zip(
        paths,
        ["何青拾得铜钥匙。", "何青丢失铜钥匙。", "船开了。"],
        ["持有", "遗失", ""],
    ):
        values = (
            [
                {
                    "kind": "人物",
                    "name": "何青",
                    "field": "铜钥匙",
                    "value": val,
                    "quote": text,
                }
            ]
            if val
            else []
        )
        saved = client.patch(
            path, json={"rev": 1, "content": text, "summary": text, "changes": values}
        ).json()
        assert client.post(path + "/commit", json={"rev": saved["rev"]}).is_success
    assert client.get(paths[2] + "/context").json()["facts"][0]["value"] == "遗失"
    assert client.patch(paths[0], json={"rev": 2, "content": "过时"}).status_code == 409
    updated = client.patch(
        paths[0], json={"rev": 3, "content": "何青两手空空。"}
    ).json()
    assert updated["changes"] == [] and updated["summary"] == ""
    assert not client.get(paths[2] + "/context").json()["facts"]
    later = client.get(paths[1]).json()
    assert later["status"] == "stale" and later["content"] == "何青丢失铜钥匙。"
    assert (
        client.post(paths[1] + "/commit", json={"rev": later["rev"]}).status_code == 409
    )
    assert client.get(paths[0] + "/history").json()[0]["content"] == "何青拾得铜钥匙。"
    assert client.post(paths[0] + "/commit", json={"rev": 4}).is_success
    assert "铜钥匙" not in client.get(paths[2] + "/context").json()["text"]
    client.patch(paths[1], json={"rev": later["rev"], "content": "何青登船。"})
    assert client.post(paths[1] + "/commit", json={"rev": later["rev"] + 1}).is_success
    assert "铜钥匙" not in client.get(paths[2] + "/context").json()["text"]


def test_boundaries(client):
    b, a = setup_book(client)
    b2, a2 = setup_book(client, "别册")
    assert client.post(b + "/chapters", json={"arc_id": a2}).status_code == 422
    p = add(client, b, a)
    add(client, b2, a2)
    ch = client.patch(
        p,
        json={
            "rev": 1,
            "locked": True,
            "content": "不禁起身。",
            "changes": [
                {
                    "kind": "伏笔",
                    "name": "雨",
                    "field": "状态",
                    "value": "埋下",
                    "quote": "根本没写",
                }
            ],
        },
    ).json()
    assert client.patch(p, json={"rev": ch["rev"], "plan": "覆盖"}).status_code == 409
    assert client.post(p + "/commit", json={"rev": ch["rev"]}).status_code == 422
    report = client.post(p + "/check").json()
    assert report["errors"] and "禁用词" in str(report["warnings"])
    client.patch(b, json={"budget": 256, "rules": "规则" * 600})
    ctx = client.get(p + "/context").json()
    assert ctx["tokens"] <= 256 and "世界规则" in ctx["mandatory_missing"]


def test_partial_memory_is_saved_but_cannot_be_committed(client):
    b, a = setup_book(client)
    p = add(client, b, a)
    entry = {"kind": "人物", "name": "阿青", "field": "", "value": "", "quote": ""}
    draft = (
        client.patch(
            p, json={"rev": 1, "content": "阿青拿走了信。", "changes": [entry]}
        )
        .raise_for_status()
        .json()
    )
    assert client.get(p).json()["changes"] == [entry]
    assert client.post(p + "/commit", json={"rev": draft["rev"]}).status_code == 422
    assert not client.get(add(client, b, a) + "/context").json()["facts"]


def test_settings(client):
    if os.name != "nt":
        # 非 Windows 不落盘密钥：设置里的新密钥被拒绝，其余设置照常保存与校验。
        assert (
            client.put(
                "/settings",
                json={"base_url": "http://192.168.1.100:16487/v1", "key": "dummy"},
            ).status_code
            == 422
        )
        out = client.put(
            "/settings", json={"base_url": "http://192.168.1.100:16487/v1"}
        ).json()
        assert out["base_url"] == "http://192.168.1.100:16487/v1"
        assert not out["has_key"] and "key" not in out
    else:
        out = client.put(
            "/settings",
            json={"base_url": "http://192.168.1.100:16487/v1", "key": "dummy"},
        ).json()
        assert out["base_url"] == "http://192.168.1.100:16487/v1"
        assert out["has_key"] and "key" not in out
    assert (
        client.put(
            "/settings", json={"image_url": "http://192.168.1.100:16487/v1"}
        ).json()["image_url"]
        == "http://192.168.1.100:16487/v1"
    )
    for bad in (
        "ftp://a.example/v1",
        "http://user:pass@a.example/v1",
        "http://a.example/v1?x=1",
        "http://a.example/v1#x",
        "http://",
    ):
        assert client.put("/settings", json={"base_url": bad}).status_code == 422
    with store.db(False) as c:
        assert "dummy" not in c.execute("SELECT value FROM config").fetchone()[0]
    if os.name == "nt":
        assert store.settings()["key"] == "dummy"
    assert client.put("/settings", json={"reasoning_effort": "none"}).json()["reasoning_effort"] == "none"
    assert client.put("/settings", json={"reasoning_effort": "max"}).status_code == 422
    assert client.put("/settings", json={"reasoning_effort": ""}).json()["reasoning_effort"] == ""
    if os.name == "nt":
        assert client.put("/settings", json={"key": ""}).json()["has_key"]
        assert not client.put(
            "/settings", json={"base_url": "https://b.example/v1"}
        ).json()["has_key"]

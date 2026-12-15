"""Real local HTTP stream with deterministic, explicitly synthetic prose."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from novel.server import app
from novel.store import dump


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, data = request["messages"]
        kind = system["content"].splitlines()[0].split("：")[1]
        args = json.loads(data["content"])
        i = args["chapter"]["idx"]
        self.server.calls.append((i, kind))
        assert self.path == "/v1/chat/completions"
        quote = f"第{i}日，阿青抵达第{i}站。"
        value = {
            "kind": "人物",
            "name": "阿青",
            "field": "位置",
            "value": f"第{i}站",
            "quote": quote,
        }
        changes = [value]
        if i == 1:
            changes.extend(
                [
                    {
                        "kind": "伏笔",
                        "name": "密信",
                        "field": "状态",
                        "value": "埋下",
                        "quote": quote,
                    },
                    {
                        "kind": "信息差",
                        "name": "阿青",
                        "field": "航线",
                        "value": "未知",
                        "quote": quote,
                    },
                ]
            )
        if i == 3:
            changes.append(
                {
                    "kind": "伏笔",
                    "name": "密信",
                    "field": "状态",
                    "value": "回收",
                    "quote": quote,
                }
            )
        result = {
            "volume": {"plan": "第一卷剧情"},
            "arc": {"plan": "三个转折"},
            "plan": {"plan": f"阿青前往第{i}站，寻找密信。"},
            "draft": {
                "content": quote
                + "\n"
                + "\n".join(f"河岸第{j}座木屋旁有一艘船。" for j in range(80)),
                "summary": quote,
                "changes": changes,
            },
            "extract": {"summary": quote, "changes": [value]},
            "polish": {"output": "灯火如豆。"},
        }[kind]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(frame):
            text = "data: " + dump(frame) + "\n\n"
            self.wfile.write(text.encode())
            self.wfile.flush()

        raw = dump(result)
        cut = 18
        try:
            send({"choices": [{"delta": {"content": raw[:cut]}}]})
            if (i, kind) == self.server.hold:
                self.server.release.wait(20)
            if (i, kind) == self.server.fail:
                return
            send(
                {
                    "choices": [
                        {"delta": {"content": raw[cut:]}, "finish_reason": "stop"}
                    ]
                }
            )
            send(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 60},
                }
            )
            self.wfile.write(b"data: [DONE]\n\n")
        except (ConnectionError, OSError):
            pass


def model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    server.calls = []
    server.hold = None
    server.fail = None
    server.release = threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def studio(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    stub = model()
    try:
        with TestClient(app, base_url="http://127.0.0.1") as c:
            c.put(
                "/api/settings",
                json={
                    "base_url": f"http://127.0.0.1:{stub.server_port}/v1",
                    "model": "fixture",
                    "input_price": 1,
                    "output_price": 2,
                },
            ).raise_for_status()
            book = (
                "/api/books/"
                + c.post("/api/books", json={"title": "模拟连载"}).json()["id"]
            )
            volume = c.post(book + "/volumes", json={}).json()["id"]
            arc = c.post(book + "/arcs", json={"volume_id": volume}).json()["id"]
            ch = (
                "/api/chapters/"
                + c.post(book + "/chapters", json={"arc_id": arc}).json()["id"]
            )
            yield c, book, ch, stub
    finally:
        stub.release.set()
        stub.shutdown()
        stub.server_close()


def wait(c, r, until=lambda r: r["status"] != "running"):
    rid = r.raise_for_status().json()["id"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        current = c.get("/api/runs/" + rid).raise_for_status().json()
        if until(current):
            return current
        time.sleep(0.05)
    raise AssertionError(current)


def run(c, ch, kind, **options):
    return c.post(
        ch + "/runs", json={"kind": kind, "rev": c.get(ch).json()["rev"], **options}
    )


def test_single_owner(studio):
    with pytest.raises(RuntimeError, match="此书库"), TestClient(app):
        pytest.fail("duplicate worker started")


def test_50_chapters(studio):
    c, book, ch, stub = studio
    out = wait(c, run(c, ch, "batch", count=50))
    assert out["status"] == "done", out["error"]
    data = c.get(book).json()
    assert len(data["chapters"]) == 50 and all(
        p["status"] == "final" for p in data["chapters"]
    )
    assert len(stub.calls) == 100 and data["usage"]["cost"] == pytest.approx(0.024)
    previews = [
        c.get("/api/chapters/" + data["chapters"][i - 1]["id"] + "/context").json()
        for i in [3, 5, 20, 50]
    ]
    assert previews[0]["facts"][0]["value"] == "第2站"
    assert {f["value"] for f in previews[1]["facts"]} == {"第4站", "回收", "未知"}
    sizes = [p["tokens"] for p in previews]
    print("chapter 3/5/20/50:", sizes)
    assert abs(sizes[2] / sizes[1] - 1) < 0.30 and all(n <= 8192 for n in sizes)
    assert "回顾" in previews[-1]["text"]
    assert c.post(ch + "/runs", json={"rev": 1, "kind": "draft"}).status_code == 409
    assert run(c, ch, "batch", count=2).status_code == 409


def test_fail_resume(studio):
    c, book, ch, stub = studio
    stub.fail = (2, "draft")
    r = wait(c, run(c, ch, "batch", count=3))
    assert r["status"] == "failed" and r["output"]
    assert [x["status"] for x in c.get(book).json()["chapters"]] == ["final", "draft"]
    stub.fail = None
    retry = "/api/runs/" + r["id"] + "/retry"
    done = wait(c, c.post(retry))
    assert done["status"] == "done"
    assert stub.calls == [
        (1, "plan"),
        (1, "draft"),
        (2, "plan"),
        (2, "draft"),
        (2, "draft"),
        (3, "plan"),
        (3, "draft"),
    ]
    assert c.post(retry).status_code == 409
    assert len(c.get(book).json()["chapters"]) == 3


def test_stop_and_conflict(studio):
    c, _book, ch, stub = studio
    c.patch(ch, json={"rev": 1, "content": "保留本稿。"}).raise_for_status()
    stub.hold = (1, "draft")
    started = wait(c, run(c, ch, "draft"), lambda r: bool(r["output"]))
    assert started["status"] == "running" and run(c, ch, "plan").status_code == 409
    assert c.post("/api/runs/" + started["id"] + "/stop").json()["status"] == "stopped"
    assert c.get(ch).json()["content"] == "保留本稿。"
    newer = wait(c, run(c, ch, "draft"), lambda r: bool(r["output"]))
    c.patch(ch, json={"rev": 2, "content": "作者抢先保存。"}).raise_for_status()
    stub.release.set()
    failed = wait(c, c.get("/api/runs/" + newer["id"]))
    assert failed["status"] == "failed"
    assert c.get(ch).json()["content"] == "作者抢先保存。"
    assert c.post("/api/runs/" + started["id"] + "/retry").status_code == 409
    assert (
        c.post(
            "/api/books",
            json={"title": "禁止跨域"},
            headers={"origin": "https://example.org"},
        ).status_code
        == 403
    )


def test_outline_is_preview_only(studio):
    c, book, _, _stub = studio
    v = c.get(book).json()["volumes"][0]
    for kind, expected in [("volume", "第一卷剧情"), ("arc", "三个转折")]:
        response = c.post(
            book + "/outline",
            json={"kind": kind, "title": "夏夜", "volume_id": v["id"]},
        )
        job = wait(c, response)
        assert job["status"] == "done" and job["output"] == expected
    assert c.get(book).json()["volumes"][0] == v
    assert c.get(book).json()["usage"]["input"] == 240


def test_polish_extract(studio):
    c, _, ch, _stub = studio
    assert wait(c, run(c, ch, "draft"))["status"] == "done"
    old = c.get(ch).json()
    assert wait(c, run(c, ch, "polish", selection="阿青"))["output"] == "灯火如豆。"
    assert c.get(ch).json() == old
    assert wait(c, run(c, ch, "extract"))["status"] == "done"
    assert len(c.get(ch).json()["changes"]) == 1

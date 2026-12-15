import io
import json
import sys

import httpx
import pytest

from novel import cli


@pytest.fixture
def api(monkeypatch):
    """按调用次序核对完整请求，测试不会接触真实服务。"""
    expected = []
    client = httpx.Client

    def expect(method, path, response, body=None):
        expected.append((method, path, response, body))

    def handle(request):
        method, path, response, body = expected.pop(0)
        assert request.method == method
        assert str(request.url) == "http://127.0.0.1:8765/api/" + path
        assert (json.loads(request.content) if request.content else None) == body
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    yield expect
    assert not expected


def test_init_hierarchy(api, capsys):
    fields = {"title": "渡口", "premise": "失踪", "genre": "", "rules": "", "style": ""}
    api("POST", "books", {"id": "b"}, fields)
    api("POST", "books/b/volumes", {"id": "v"}, {"title": "第一卷", "outline": ""})
    api(
        "POST",
        "books/b/arcs",
        {"id": "a"},
        {"title": "第一弧", "outline": "", "volume_id": "v"},
    )
    api("POST", "books/b/chapters", {"id": "c"}, {"title": "第一章", "arc_id": "a"})
    assert cli.main(["--json", "init", "渡口", "--premise", "失踪"]) == 0
    assert json.loads(capsys.readouterr().out)["chapter"]["id"] == "c"
    api("POST", "books", {"id": "b2"}, fields)
    assert cli.main(["init", "渡口", "--premise", "失踪", "--empty"]) == 0
    assert json.loads(capsys.readouterr().out) == {"book": {"id": "b2"}}


def test_book_commands(api, capsys):
    book = {"id": "b", "title": "渡口"}
    detail = {
        "book": book,
        "usage": {"cost": 0.2},
        "arcs": [{"id": "a1"}, {"id": "a2"}],
    }
    api("GET", "books", [book])
    assert cli.main(["list"]) == 0
    assert "渡口" in capsys.readouterr().out
    for cmd, value in [("show", detail), ("usage", detail["usage"])]:
        api("GET", "books/b", detail)
        assert cli.main([cmd, "b", "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == value
    api("GET", "books/b", detail)
    api("POST", "books/b/chapters", {"id": "c"}, {"title": "夜航", "arc_id": "a2"})
    assert cli.main(["add", "b", "夜航"]) == 0


def test_read_write_revision_and_conflict(api, monkeypatch, capsys, tmp_path):
    chapter = {"id": "c", "content": "雨落。", "rev": 4}
    api("GET", "chapters/c", chapter)
    assert cli.main(["read", "c"]) == 0
    assert capsys.readouterr().out == "雨落。"
    source = tmp_path / "稿件.txt"
    source.write_text("初雪。", encoding="utf-8-sig")
    api("GET", "chapters/c", chapter)
    api("PATCH", "chapters/c", {"rev": 5}, {"rev": 4, "content": "初雪。"})
    assert cli.main(["write", "c", str(source)]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("积雪"))
    conflict = httpx.Response(409, json={"detail": "版本已变更"})
    api("PATCH", "chapters/c", conflict, {"rev": 4, "plan": "积雪"})
    assert cli.main(["write", "c", "-", "--field", "plan", "--rev", "4"]) == 1
    output = capsys.readouterr()
    assert not output.out and "版本已变更" in output.err


def test_review_and_commit(api, capsys):
    for name, data in [("context", {"text": "雾"}), ("history", [{"rev": 0}])]:
        api("GET", f"chapters/c/{name}", data)
        assert cli.main([name, "c"]) == 0
        assert json.loads(capsys.readouterr().out) == data
    for errors, code in [(["缺少证据"], 1), ([], 0)]:
        api("POST", "chapters/c/check", {"warnings": ["未提取"], "errors": errors})
        assert cli.main(["check", "c"]) == code
    api("GET", "chapters/c", {"rev": 0})
    api("POST", "chapters/c/commit", {"status": "final"}, {"rev": 0})
    assert cli.main(["commit", "c"]) == 0


@pytest.mark.parametrize("kind", ["plan", "draft", "extract", "polish", "batch"])
def test_generation_waits_for_completion(api, kind, capsys):
    args = [kind, "c", "--instruction", "第一人称", "--json"]
    body = {"kind": kind, "rev": 4, "instruction": "第一人称"}
    if kind == "batch":
        args += ["--yes", "--count", "2"]
        body["count"] = 2
    elif kind == "polish":
        args += ["--selection", "他撑开了伞。"]
        body["selection"] = "他撑开了伞。"
    api("GET", "chapters/c", {"rev": 4})
    api("POST", "chapters/c/runs", {"id": "r", "status": "running"}, body)
    api("GET", "runs/r", {"id": "r", "status": "done"})
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"


def test_polish_requires_selection_before_contacting_server(api):
    with pytest.raises(SystemExit) as exc:
        cli.main(["polish", "c"])
    assert exc.value.code == 2


def test_batch_confirmation_and_run_control(api, capsys):
    for flags in [["--count", "2"], ["--count", "0", "--yes"], ["--count", "2", "--y"]]:
        with pytest.raises(SystemExit) as exc:
            cli.main(["batch", "c", *flags])
        assert exc.value.code == 2
    api("GET", "runs/r", {"kind": "batch"})
    assert cli.main(["retry", "r"]) == 1
    assert "--yes" in capsys.readouterr().err
    api("POST", "runs/r/retry", {"id": "r2", "status": "running"})
    assert cli.main(["retry", "r", "--yes", "--no-wait"]) == 0
    api("POST", "runs/r2/stop", {"id": "r2", "status": "stopped"})
    assert cli.main(["stop", "r2"]) == 0
    api("GET", "runs/r2", {"id": "r2", "status": "failed", "error": "余额不足"})
    assert cli.main(["run", "r2"]) == 1
    assert "余额不足" in capsys.readouterr().out


@pytest.mark.parametrize("fmt", ["md", "txt", "epub"])
def test_export_keeps_exact_bytes_without_overwrite(api, fmt, tmp_path):
    path = tmp_path / f"渡口.{fmt}"
    args = ["export", "b", fmt, str(path)]
    data = b"PK\x03\x04\xff" if fmt == "epub" else "渡口\n".encode()
    api("GET", f"books/b/export/{fmt}", httpx.Response(200, content=data))
    assert cli.main(args) == 0
    api("GET", f"books/b/export/{fmt}", httpx.Response(200, content=b"new"))
    assert cli.main(args) == 1
    assert path.read_bytes() == data

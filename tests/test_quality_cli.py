import json

import httpx
import pytest

from novel import cli


@pytest.fixture
def api(monkeypatch):
    expected = []
    client = httpx.Client

    def expect(method, path, response, body=None):
        expected.append((method, path, response, body))

    def handle(request):
        method, path, response, body = expected.pop(0)
        assert request.method == method
        assert str(request.url) == "http://127.0.0.1:8765/api/" + path
        assert (json.loads(request.content) if request.content else None) == body
        return httpx.Response(200, json=response)

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    yield expect
    assert not expected


REPORT = {
    "chapter_id": "c",
    "chapter_idx": 1,
    "chapter_rev": 2,
    "flagged": True,
    "stale": False,
    "summary": "有 1 个问题",
    "report": {"id": "d1", "rev": 2, "stale": False},
    "issues": [
        {
            "id": "1-abc",
            "type": "时间线",
            "severity": "high",
            "chapter": 1,
            "paragraph": 2,
            "quote": "原文",
            "message": "与上一章冲突",
            "other": 0,
            "evidence": "",
            "fix": "local",
            "suggestion": "改写第 2 段",
            "instruction": "改写第 2 段",
        }
    ],
}
REPAIR = {
    "id": "r1",
    "chapter_idx": 1,
    "status": "fixed",
    "mode": "local",
    "max_attempts": 2,
    "attempts": 1,
    "before_rev": 2,
    "after_rev": 4,
    "run_id": "run1",
    "rolled_back": None,
    "error": "",
    "issues_after": [],
    "steps": [{"attempt": 1, "action": "local", "issue_ids": ["1-abc"], "replacements": [{"paragraph": 2, "before": "旧", "after": "新"}]}],
}


def test_diagnose_fix_rollback_cli(api, capsys):
    api("POST", "chapters/c/diagnose", {"id": "run1", "kind": "diagnose", "status": "done"}, {})
    api("GET", "chapters/c/diagnosis", REPORT)
    assert cli.main(["diagnose", "c", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["report"]["issues"][0]["type"] == "时间线"

    body = {"mode": "local", "max_attempts": 2}
    api("POST", "chapters/c/repair", {"id": "run1", "kind": "repair", "status": "done"}, body)
    api("GET", "chapters/c/repairs", [REPAIR])
    assert cli.main(["fix", "c", "--mode", "local", "--attempts", "2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["repair"]["id"] == "r1" and out["repair"]["status"] == "fixed"

    api("GET", "chapters/c/repairs", [REPAIR])
    assert cli.main(["repairs", "c", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == "r1"

    api("POST", "repairs/r1/rollback", {**REPAIR, "rolled_back": "now"})
    assert cli.main(["rollback", "r1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rolled_back"] == "now"

    failed = {**REPAIR, "status": "failed", "blocking_after": 1}
    api("POST", "chapters/c/repair", {"id": "run2", "kind": "repair", "status": "done"}, body)
    api("GET", "chapters/c/repairs", [failed])
    assert cli.main(["fix", "c", "--mode", "local", "--attempts", "2", "--json"]) == 1
    capsys.readouterr()


def test_batch_and_flag_cli(api, capsys):
    channel = {"chapter_id": "c", "chapter_idx": 1, "flagged": True, "flag": {"reason": "抽查"}}
    api("POST", "chapters/c/flag", channel, {"flagged": True, "reason": "抽查"})
    assert cli.main(["flag", "c", "--reason", "抽查", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["flagged"] is True
    api("POST", "chapters/c/flag", {**channel, "flagged": False}, {"flagged": False})
    assert cli.main(["unflag", "c", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["flagged"] is False

    book_issues = {"book_id": "b", "chapters": [{"idx": 1, "title": "第一章", "issues": REPORT["issues"], "summary": "x"}], "total_issues": 1, "blocking_issues": 1, "flagged_count": 1}
    api("POST", "books/b/diagnose", {"id": "run1", "kind": "diagnose", "status": "done"}, {"chapters": [1, 2]})
    api("GET", "books/b/issues", book_issues)
    assert cli.main(["scan", "b", "--chapters", "1,2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["issues"]["blocking_issues"] == 1

    api("GET", "books/b/issues", book_issues)
    assert cli.main(["issues", "b", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total_issues"] == 1

    body = {"mode": "auto", "max_attempts": 4}
    api("POST", "books/b/repair", {"id": "run2", "kind": "repair", "status": "done"}, body)
    api("GET", "books/b/repairs", [{**REPAIR, "run_id": "other"}, {**REPAIR, "run_id": "run2"}])
    assert cli.main(["repair", "b", "--flagged", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["repairs"]) == 1 and out["repairs"][0]["run_id"] == "run2"

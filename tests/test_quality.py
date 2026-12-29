"""诊断、修复、回滚与批量标记的合成接口测试。"""

import json
import time

import pytest
from fastapi.testclient import TestClient

from novel import ledger, provider, store
from novel.server import app

CONFIG = {
    "base_url": "http://127.0.0.1:18700/v1",
    "model": "offline",
    "input_price": 1,
    "output_price": 2,
}


def padding(start=1, count=14):
    return [
        f"清晨第{i}缕光斜斜照进教室窗台，粉笔灰在空气里浮着，远处操场传来哨声。"
        for i in range(start, start + count)
    ]


class QualityModel:
    def __init__(self):
        self.calls = []
        self.diagnose_rule = None
        self.local_rule = None
        self.regen_rule = None

    def request(self, cfg, messages, cancelled):
        system = messages[0]["content"]
        user = json.loads(messages[1]["content"])
        stage = system.splitlines()[0].split("：")[1]
        self.calls.append((stage, user))
        if stage == "diagnose":
            issues = self.diagnose_rule(user) if self.diagnose_rule else []
            raw = store.dump({"summary": "测试诊断", "issues": issues})
        elif stage == "review":
            raw = store.dump({"issues": [], "ledger": {"events": []}, "lookup": []})
        elif stage == "extract":
            raw = store.dump({"summary": "修复后的摘要", "changes": []})
        elif stage == "repair_local":
            text = (
                self.local_rule(user)
                if self.local_rule
                else "改写后的第二段，她把发绳仔细收进口袋，不再重复那个动作。"
            )
            raw = text
        elif stage == "repair_regenerate":
            text = (
                self.regen_rule(user)
                if self.regen_rule
                else "修复完成。" + "".join(padding(start=100, count=18))
            )
            raw = text
        else:
            raise AssertionError(f"unexpected stage {stage}")
        yield {
            "choices": [
                {"message": {"content": raw}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 80},
        }


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    with TestClient(app) as client:
        model = QualityModel()
        monkeypatch.setattr(provider, "_request", model.request)
        client.put("/api/settings", json=CONFIG).raise_for_status()
        yield client, model


def make_book(client, chapters):
    book_response = client.post("/api/books", json={"title": "质量测试"})
    book_response.raise_for_status()
    book = book_response.json()
    volume = client.post(
        f"/api/books/{book['id']}/volumes", json={"title": "第一卷", "outline": ""}
    ).json()
    arc = client.post(
        f"/api/books/{book['id']}/arcs",
        json={"title": "第一弧", "outline": "", "volume_id": volume["id"]},
    ).json()
    result = []
    for title, content in chapters:
        response = client.post(
            f"/api/books/{book['id']}/chapters",
            json={"title": title, "arc_id": arc["id"], "content": content},
        )
        response.raise_for_status()
        result.append(response.json())
    return book, result


def wait_run(client, response):
    response.raise_for_status()
    rid = response.json()["id"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with store.db(False) as c:
            run = store.one(c, "runs", rid)
        if run["status"] != "running":
            return run
        time.sleep(0.02)
    pytest.fail("quality run timeout")


def chapter_body(issue_quote="他重复把发绳塞回她手心。"):
    rows = padding()
    rows[1] = issue_quote
    return "\n\n".join(rows)


def valid_issue(**changes):
    issue = {
        "type": "道具动作",
        "severity": "high",
        "paragraph": 2,
        "quote": "他重复把发绳塞回她手心。",
        "message": "同一发绳动作在本章重复，且与第 1 章已发生的动作冲突。",
        "other": 1,
        "evidence": "清晨第1缕光斜斜照进教室窗台",
        "fix": "local",
        "suggestion": "改写第 2 段，只保留一次收好发绳的动作。",
        "instruction": "第 2 段不得再次出现递回发绳动作。",
    }
    issue.update(changes)
    return issue


def test_diagnose_structured_issues_and_flags(studio):
    client, model = studio
    first_body = chapter_body("他把发绳收进了口袋。")
    second_body = chapter_body()
    book, chapters = make_book(
        client, [("第一章", first_body), ("第二章", second_body)]
    )
    target = chapters[1]
    calls = {"n": 0}

    def rule(user):
        calls["n"] += 1
        assert user["paragraphs"][1]["n"] == 2
        if calls["n"] == 1:
            return [
                {"type": "时间线", "severity": "high", "quote": "不存在的引文"},
                valid_issue(),
            ]
        return [valid_issue()]

    model.diagnose_rule = rule
    run = wait_run(
        client,
        client.post(f"/api/chapters/{target['id']}/diagnose", json={}),
    )
    assert run["status"] == "done", run["error"]
    assert calls["n"] == 2  # 首次引文无效后自动重校正一次

    report = client.get(f"/api/chapters/{target['id']}/diagnosis").json()
    assert report["stale"] is False and report["flagged"] is True
    issue = next(item for item in report["issues"] if item["type"] == "道具动作")
    assert sum(item["severity"] == "high" for item in report["issues"]) == 1
    assert issue["type"] == "道具动作"
    assert issue["severity"] == "high"
    assert issue["chapter"] == 2 and issue["paragraph"] == 2
    assert issue["quote"] in second_body
    assert issue["other"] == 1 and issue["evidence"] in first_body
    assert issue["fix"] == "local"
    assert issue["suggestion"] and issue["instruction"] and issue["id"]

    data = client.get(f"/api/books/{book['id']}/issues").json()
    assert data["blocking_issues"] == 1 and data["flagged_count"] == 1
    entry = next(x for x in data["chapters"] if x["idx"] == 2)
    assert entry["flagged"] and entry["blocking"] == 1
    assert entry["report"]["id"] == report["report"]["id"]

    flagged = client.post(
        f"/api/chapters/{chapters[0]['id']}/flag",
        json={"flagged": True, "reason": "抽查"},
    ).json()
    assert flagged["flagged"] is True
    assert client.post(
        f"/api/chapters/{chapters[0]['id']}/flag",
        json={"flagged": False},
    ).json()["flagged"] is False


def test_repair_local_review_rollback(studio):
    client, model = studio
    original_body = chapter_body()
    _book, chapters = make_book(client, [("第一章", original_body)])
    target = chapters[0]
    committed = client.post(
        f"/api/chapters/{target['id']}/commit",
        json={"rev": target["rev"]},
    )
    committed.raise_for_status()
    original = committed.json()
    assert original["status"] == "final"
    original_summary = original["summary"]

    def rule(user):
        content = user["chapter"]["content"]
        if "他重复把发绳塞回她手心。" in content:
            return [valid_issue()]
        return []

    model.diagnose_rule = rule
    run = wait_run(
        client,
        client.post(
            f"/api/chapters/{target['id']}/repair",
            json={"mode": "auto", "max_attempts": 2},
        ),
    )
    assert run["status"] == "done", run["error"]
    repairs = client.get(f"/api/chapters/{target['id']}/repairs").json()
    assert len(repairs) == 1
    repair = client.get(f"/api/repairs/{repairs[0]['id']}").json()
    assert repair["status"] == "fixed" and repair["attempts"] == 1
    assert repair["original"]["content"] == original_body
    assert repair["original"]["summary"] == original_summary
    assert repair["steps"][0]["action"] == "local"
    replacement = repair["steps"][0]["replacements"][0]
    assert replacement["paragraph"] == 2
    assert replacement["before"] == "他重复把发绳塞回她手心。"
    assert "不再重复那个动作" in replacement["after"]

    after = client.get(f"/api/chapters/{target['id']}").json()
    assert after["content"] != original_body
    assert "他重复把发绳塞回她手心。" not in after["content"]
    assert "不再重复那个动作" in after["content"]
    assert after["status"] == "final"
    assert after["rev"] == original["rev"] + 2  # 保存 + 重新定稿
    history = client.get(f"/api/chapters/{target['id']}/history").json()
    assert any(item["content"] == original_body for item in history)
    latest = client.get(f"/api/chapters/{target['id']}/diagnosis").json()
    assert not any(
        item["severity"] in ("high", "medium") for item in latest["issues"]
    )
    assert latest["flagged"] is False
    assert latest["report"]["rev"] == after["rev"] and latest["stale"] is False

    rolled = client.post(f"/api/repairs/{repair['id']}/rollback")
    rolled.raise_for_status()
    assert rolled.json()["rolled_back"]
    restored = client.get(f"/api/chapters/{target['id']}").json()
    assert restored["content"] == original_body
    assert restored["summary"] == original_summary
    assert restored["changes"] == original["changes"]
    assert restored["status"] == "final"
    assert restored["rev"] == after["rev"] + 1
    assert (
        client.post(f"/api/repairs/{repair['id']}/rollback").status_code == 409
    )


def test_batch_regenerate_flagged_chapters(studio):
    client, model = studio
    quote = "缺陷台词在这里。"
    contents = [chapter_body(quote), chapter_body(quote)]
    book, chapters = make_book(
        client, [("第一章", contents[0]), ("第二章", contents[1])]
    )
    for ch in chapters:
        client.post(
            f"/api/chapters/{ch['id']}/flag",
            json={"flagged": True, "reason": "待批量修复"},
        ).raise_for_status()

    def diag(user):
        content = user["chapter"]["content"]
        if quote in content:
            return [
                valid_issue(
                    type="关系进展",
                    severity="high",
                    quote=quote,
                    paragraph=2,
                    fix="regenerate",
                    message="关系状态倒退，需要整章重写。",
                )
            ]
        return []

    def regen(user):
        return "修复完成。" + "".join(padding(start=200, count=20))

    model.diagnose_rule = diag
    model.regen_rule = regen
    run = wait_run(
        client,
        client.post(
            f"/api/books/{book['id']}/repair",
            json={"scope": "flagged", "mode": "regenerate", "max_attempts": 1},
        ),
    )
    assert run["status"] == "done", run["error"]
    repairs = client.get(f"/api/books/{book['id']}/repairs").json()
    assert len(repairs) == 2
    assert all(item["status"] == "fixed" and item["attempts"] == 1 for item in repairs)
    assert all(item["steps"][0]["action"] == "regenerate" for item in [client.get(f"/api/repairs/{r['id']}").json() for r in repairs])
    for ch in chapters:
        fresh = client.get(f"/api/chapters/{ch['id']}").json()
        assert "修复完成" in fresh["content"] and quote not in fresh["content"]
    data = client.get(f"/api/books/{book['id']}/issues").json()
    assert data["flagged_count"] == 0
    assert all(not item["flagged"] for item in data["chapters"])


def test_repair_stops_at_retry_limit(studio):
    client, model = studio
    quote = "缺陷台词在这里。"
    _book, chapters = make_book(client, [("第一章", chapter_body(quote))])
    target = chapters[0]

    def diag(user):
        if quote in user["chapter"]["content"]:
            return [
                valid_issue(
                    type="关系进展",
                    quote=quote,
                    fix="regenerate",
                    message="始终存在的关系倒退。",
                )
            ]
        return []

    def regen(user):
        rows = padding(start=500)
        rows[1] = quote
        return "\n\n".join(rows)

    model.diagnose_rule = diag
    model.regen_rule = regen
    run = wait_run(
        client,
        client.post(
            f"/api/chapters/{target['id']}/repair",
            json={"mode": "regenerate", "max_attempts": 2},
        ),
    )
    assert run["status"] == "done", run["error"]
    repairs = client.get(f"/api/chapters/{target['id']}/repairs").json()
    assert len(repairs) == 1 and repairs[0]["status"] == "failed"
    repair = client.get(f"/api/repairs/{repairs[0]['id']}").json()
    assert repair["attempts"] == 2
    assert len(repair["steps"]) == 2
    assert any(
        issue["severity"] in ("high", "medium")
        for issue in repair["issues_after"]
    )


def test_ledger_rules_drive_diagnosis_and_repair_updates_ledger(studio):
    """统一验证：诊断读取账本规则，修复/回滚后账本状态随章节同步更新。"""
    client, model = studio
    first_body = "陈屿说，我喜欢你。两个人相视而笑，确定了关系。\n\n" + "\n\n".join(padding())
    quote = "陈屿还没表白，她打算明天鼓起勇气让他说清楚。"
    second_body = quote + "\n\n" + "\n\n".join(padding(start=40))
    book, chapters = make_book(
        client, [("第一章", first_body), ("第二章", second_body)]
    )
    first, second = chapters
    edited = client.patch(
        f"/api/chapters/{first['id']}",
        json={
            "rev": first["rev"],
            "changes": [
                {
                    "kind": "人物",
                    "name": "陈屿",
                    "field": "关系",
                    "value": "与林知夏已确认恋人关系",
                    "quote": "陈屿说，我喜欢你",
                }
            ],
        },
    ).json()
    client.post(
        f"/api/chapters/{first['id']}/commit", json={"rev": edited["rev"]}
    ).raise_for_status()
    second = client.get(f"/api/chapters/{second['id']}").json()
    client.post(
        f"/api/chapters/{second['id']}/commit", json={"rev": second["rev"]}
    ).raise_for_status()

    state = client.get(f"/api/books/{book['id']}/ledger").json()
    assert state["schema"] == ledger.SCHEMA
    assert state["through_chapter"] == 2
    assert any("已确认恋人关系" in rel["status"] for rel in state["relationships"])

    model.diagnose_rule = lambda _user: []
    run = wait_run(
        client, client.post(f"/api/chapters/{second['id']}/diagnose", json={})
    )
    assert run["status"] == "done", run["error"]
    report = client.get(f"/api/chapters/{second['id']}/diagnosis").json()
    ledger_issues = [item for item in report["issues"] if item["source"] == "ledger"]
    assert any(item["type"] == "进度倒回" for item in ledger_issues)
    assert any(item["quote"] == quote for item in ledger_issues)
    diagnose_material = next(
        user for stage, user in reversed(model.calls) if stage == "diagnose"
    )
    assert "已确认恋人关系" in diagnose_material["story_state"]["ledger"]

    model.local_rule = lambda _user: "陈屿已经表白过了，她笑着点头。"
    run = wait_run(
        client,
        client.post(
            f"/api/chapters/{second['id']}/repair",
            json={"mode": "local", "max_attempts": 2},
        ),
    )
    assert run["status"] == "done", run["error"]
    record = client.get(f"/api/chapters/{second['id']}/repairs").json()[0]
    detail = client.get(f"/api/repairs/{record['id']}").json()
    assert detail["status"] == "fixed" and detail["attempts"] == 1
    after = client.get(f"/api/chapters/{second['id']}").json()
    assert quote not in after["content"]
    updated = client.get(f"/api/books/{book['id']}/ledger").json()
    last = next(row for row in updated["chapters"] if row["chapter"] == 2)
    assert updated["through_chapter"] == 2
    assert last["rev"] == after["rev"]
    assert last["summary"] == "修复后的摘要"

    rolled = client.post(f"/api/repairs/{detail['id']}/rollback")
    rolled.raise_for_status()
    restored = client.get(f"/api/chapters/{second['id']}").json()
    assert restored["content"] == second_body
    reverted = client.get(f"/api/books/{book['id']}/ledger").json()
    last = next(row for row in reverted["chapters"] if row["chapter"] == 2)
    assert last["rev"] == restored["rev"]
    assert last["summary"] == restored["summary"]
    with store.db(False) as c:
        prev_state = ledger.load(c, book["id"], through=1)
        delta = ledger.get_delta(c, restored)
    conflicts = ledger.check_conflicts(prev_state, delta, restored)
    assert any(item["kind"] == "进度倒回" for item in conflicts)

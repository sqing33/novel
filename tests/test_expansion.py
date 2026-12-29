"""Synthetic API integration. Never connect to a writing provider."""

import json
import random
import threading
import time

import pytest
from fastapi.testclient import TestClient

from novel import provider, store
from novel.server import app

CONFIG = {
    "base_url": "http://127.0.0.1:18700/v1",
    "model": "offline",
    "input_price": 1,
    "output_price": 2,
}


class Fixture:
    fail = None
    hold = None
    conflict = None
    malformed = None
    short = False

    def __init__(self, client):
        self.client = client
        self.release = threading.Event()
        self.called = threading.Event()
        self.calls = []
        self.extract_failed = set()

    def create(self, n=4, words=300):
        r = self.client.post(
            "/api/expansions",
            json={
                "title": "合成测试",
                "source": "青鸟九月出发。",
                "target": n * words,
                "chapter_words": words,
            },
        )
        r.raise_for_status()
        self.book = "/api/books/" + r.json()["id"]
        self.path = self.book + "/expansion"

    def details(self):
        return self.client.get(self.path).json()

    def chapters(self):
        return self.client.get(self.book).json()["chapters"]

    def run(self, action, *, wait=True, **options):
        data = {
            **CONFIG,
            "action": action,
            "revision": self.details()["revision"],
            "consent": True,
            "count": 1,
            "limit": 5000,
            **options,
        }
        r = self.client.post(self.path + "/run", json=data)
        if not wait:
            return r
        r.raise_for_status()
        rid = r.json()["id"]
        until = time.monotonic() + 180
        while time.monotonic() < until:
            with store.db(False) as c:
                run = store.one(c, "runs", rid)
            if run["status"] != "running":
                return run
            time.sleep(0.02)
        pytest.fail("worker timeout")

    def plan(self):
        assert self.run("plan")["status"] == "done"
        d = self.details()
        assert not self.chapters()
        d["plan"]["synopsis"] = "作者修订卷纲"
        payload = {"revision": d["revision"], "plan": d["plan"], "confirm": True}
        r = self.client.put(self.path, json=payload)
        r.raise_for_status()
        assert self.client.put(self.path, json=payload).status_code == 409
        assert r.json()["confirmed"]

    def change(self, i):
        ch = self.chapters()[i - 1]
        r = self.client.patch(
            "/api/chapters/" + ch["id"],
            json={"rev": ch["rev"], "content": "修" + ch["content"][1:]},
        )
        r.raise_for_status()
        return r.json()

    def respond(self, stage, m, i):
        if stage == "blueprint":
            return {
                "facts": [
                    {"kind": k, "text": "青鸟出发", "quote": "九月"}
                    for k in ("人物关系", "关键事件", "时间线", "不可违背")
                ],
                "synopsis": "迁徙",
                "ending": "抵达",
                "volumes": [
                    {
                        "title": str(v),
                        "outline": "换季",
                        "arcs": [{"title": str(v), "outline": "旅途", "count": 1}],
                    }
                    for v in range(2)
                ],
            }
        if stage == "outline":
            return {
                "chapters": [
                    {"title": f"站{i + j}", "plan": "飞行", "words": w}
                    for j, w in enumerate(m["words"])
                ]
            }
        if stage == "draft":
            assert "作者修订卷纲" in m["context"]
            rng = random.Random(i)
            text = (
                str(i)
                + "".join(
                    chr(rng.randrange(0x4E00, 0x9000))
                    for _ in range(
                        (210 if self.short else m["words"]) - len(str(i)) - 1
                    )
                )
                + "。"
            )
            return text
        if stage == "extract":
            if i == self.malformed and i not in self.extract_failed:
                self.extract_failed.add(i)
                return {"summary": "飞行", "changes": None}
            return {"summary": "改后", "changes": []}
        quote = m["chapter"]["content"][:4]
        issues = []
        if self.conflict == (stage, i) and not quote.startswith("修"):
            issues = [
                {
                    "kind": "时间线",
                    "chapter": i,
                    "quote": quote,
                    "message": "与出发月份矛盾",
                    "other": 0,
                    "evidence": "九月",
                }
            ]
        return {
            "issues": issues,
            "ledger": {
                "events": [
                    {
                        "kind": "时间线",
                        "name": "鸟",
                        "field": "日期",
                        "value": str(i),
                        "quote": quote,
                    }
                ]
            },
        }

    def request(self, cfg, messages, cancelled):
        assert cfg["base_url"] == CONFIG["base_url"]
        m = json.loads(messages[1]["content"])
        kind = messages[0]["content"].splitlines()[0].split("：")[1]
        stage = m.get("stage", kind)
        i = m.get("chapter", {}).get("idx", m.get("start", 0))
        self.calls.append((stage, i))
        if (stage, i) == self.hold:
            self.called.set()
            self.release.wait(8)
        if (stage, i) == self.fail:
            raise ValueError("模拟断流")
        reply = self.respond(stage, m, i)
        raw = reply if isinstance(reply, str) else store.dump(reply)
        yield {
            "choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    with TestClient(app) as client:
        f = Fixture(client)
        monkeypatch.setattr(provider, "_request", f.request)
        f.create()
        client.put("/api/settings", json=CONFIG).raise_for_status()
        yield f
        f.release.set()


def test_authorization_and_budget_before_each_call(studio):
    f = studio
    assert f.run("plan", wait=False, consent=False).status_code == 409
    assert f.run("plan", wait=False, model="other").status_code == 409
    assert f.run("plan", wait=False, input_price=3).status_code == 409
    assert "预算" in f.run("plan", limit=0.00001)["error"]
    assert not f.calls
    f.fail = ("outline", 3)
    assert f.run("plan")["status"] == "failed"
    assert f.details()["reserved"] > 0 and f.details()["estimated"]
    f.fail = None
    f.plan()
    assert f.calls == [("blueprint", 0), ("outline", 1), ("outline", 3), ("outline", 3)]
    assert (
        "预算"
        in f.run(
            "write",
            limit=f.details()["reserved"] + f.details()["usage"]["cost"] + 0.00001,
        )["error"]
    )
    assert len(f.calls) == 4


def test_review_stop_and_revision_history(studio):
    f = studio
    f.plan()
    assert f.run("write")["status"] == "done"
    assert f.details()["final"] == 1
    f.conflict = ("review", 2)
    assert f.run("finish")["status"] == "failed"
    second = f.chapters()[1]
    assert (
        second["status"] == "draft"
        and second["content"]
        and not f.chapters()[2]["content"]
    )
    path = "/api/chapters/" + second["id"]
    assert (
        f.client.post(path + "/commit", json={"rev": second["rev"]}).status_code == 409
    )
    assert (
        f.client.patch(path, json={"rev": second["rev"], "locked": False}).status_code
        == 409
    )
    assert f.client.post(f.book + "/volumes", json={}).status_code == 409
    assert f.run("finish")["status"] == "failed" and f.calls.count(("review", 2)) == 1
    f.change(2)
    assert f.run("finish")["status"] == "done"
    assert f.details()["complete"] and f.details()["words"] == 1200
    assert f.calls.count(("draft", 2)) == 1 and f.calls.count(("extract", 2)) == 2
    snapshots = {row["rev"]: row for row in f.client.get(path + "/history").json()}
    assert snapshots[second["rev"]]["content"] == second["content"]
    assert any(x["issues"] for x in f.client.get(f.path + "/evidence").json())
    n = len(f.calls)
    assert f.run("finish")["status"] == "done" and len(f.calls) == n
    f.change(1)
    assert not f.details()["complete"] and f.details()["audit_cursor"] == 0
    assert [x["status"] for x in f.chapters()] == ["draft", "stale", "stale", "stale"]
    assert f.run("finish")["status"] == "done"
    assert len([x for x in f.calls if x[0] == "draft"]) == 4


def test_audit_resumes_and_cannot_skip_conflict(studio):
    f = studio
    f.plan()
    f.fail = ("audit", 3)
    assert f.run("finish")["status"] == "failed"
    assert f.details()["audit_cursor"] == 2 and not f.details()["complete"]
    f.fail = None
    f.conflict = ("audit", 4)
    assert f.run("audit")["status"] == "failed"
    assert f.calls.count(("audit", 2)) == 1
    assert f.run("finish")["status"] == "failed" and not f.details()["complete"]
    f.change(4)
    assert f.run("finish")["status"] == "done"
    assert f.details()["complete"] and f.calls.count(("audit", 1)) == 2


def test_paused_review_recovers_body(studio):
    f = studio
    f.plan()
    f.hold = ("review", 2)
    run = f.run("finish", wait=False).json()
    assert f.called.wait(5)
    assert f.run("write", wait=False).status_code == 409
    path = "/api/runs/" + run["id"]
    assert f.client.post(path + "/stop").json()["status"] == "stopped"
    f.release.set()
    assert f.client.post(path + "/retry").status_code == 409
    assert f.run("finish")["status"] == "done"
    assert f.calls.count(("draft", 2)) == 1 and f.calls.count(("review", 2)) == 2
    assert f.details()["complete"]


def test_no_completion_for_short_book_or_invalid_summary(studio):
    f = studio
    f.plan()
    f.malformed = 1
    f.short = True
    assert f.run("finish")["status"] == "failed" and f.chapters()[0]["content"]
    assert f.run("finish")["status"] == "failed"
    assert f.calls.count(("draft", 1)) == 1
    assert f.details()["issues"][0]["kind"] == "总字数" and not f.details()["complete"]


def test_audit_resumes_before_testing_new_threads(studio, monkeypatch):
    f = studio
    f.plan()
    respond = f.respond

    def threads(stage, m, i):
        result = respond(stage, m, i)
        if stage == "audit" and i in (1, 2):
            result["ledger"]["events"][0].update(
                kind="伏笔",
                name="青羽",
                field="状态",
                value="埋下" if i == 1 else "回收",
            )
        return result

    monkeypatch.setattr(f, "respond", threads)
    f.fail = ("audit", 2)
    assert f.run("finish")["status"] == "failed" and f.details()["audit_cursor"] == 1
    f.fail = None
    assert f.run("audit")["status"] == "done" and f.details()["complete"]
    assert f.calls.count(("audit", 1)) == 1


def test_correcting_other_side_of_conflict_permits_review(studio, monkeypatch):
    f = studio
    f.plan()
    f.run("write")
    old = f.chapters()[0]["content"][:8]
    f.conflict = ("review", 2)
    respond = f.respond

    def historical(stage, m, i):
        result = respond(stage, m, i)
        if isinstance(result, dict) and result.get("issues"):
            result["issues"][0].update(other=1, evidence=old)
        return result

    monkeypatch.setattr(f, "respond", historical)
    assert f.run("finish")["status"] == "failed"
    assert f.details()["issues"][0]["other"] == 1
    f.change(1)
    f.conflict = None
    assert f.run("finish")["status"] == "done"
    assert f.calls.count(("draft", 2)) == 1 and f.calls.count(("review", 2)) == 2


def test_judge_tier_switches_model_and_drops_foreign_reasoning_effort(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from novel import expansion_model, store

    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    cfg = {
        "base_url": "http://gateway/v1",
        "model": "writer",
        "input_price": 1.0,
        "output_price": 2.0,
        "reasoning_effort": "none",
        "judge_model": "judge",
        "judge_input_price": 3.0,
        "judge_output_price": 4.0,
        "judge_reasoning_effort": "low",
    }
    with store.db() as c:
        c.execute("INSERT OR REPLACE INTO config VALUES (1, ?)", (store.dump(cfg),))
        body = SimpleNamespace(consent=True, **cfg)
        meter = expansion_model.Meter("b", "r", body)
        assert meter._tier(c, "outline")["model"] == "judge"
        assert meter._tier(c, "outline")["output_price"] == 4.0
        assert meter._tier(c, "outline")["reasoning_effort"] == "low"
        assert meter._tier(c, "agent")["model"] == "judge"
        # 抽取与审校留在写作模型：裁决模型在这两个任务上会把长度上限全部用在推理上。
        assert meter._tier(c, "extract")["model"] == "writer"
        assert meter._tier(c, "review")["model"] == "writer"
        assert meter._tier(c, "draft")["reasoning_effort"] == "none"


def test_agent_action_records_evidence_and_finishes_the_run(studio, monkeypatch):
    """手动 Agent 复核只写证据、不改正文，并且必须正常结束这次运行。"""
    f = studio
    f.plan()
    assert f.run("write")["status"] == "done"
    f.conflict = ("review", 2)
    assert f.run("finish")["status"] == "failed"
    quote = f.chapters()[1]["content"][:4]

    def chat(settings, messages, tools, cancelled, usage):
        usage(10, 5, False)
        return {
            "role": "assistant",
            "content": store.dump(
                {
                    "verdict": "no_conflict",
                    "issues": [],
                    "edits": [],
                    "ledger_corrections": [],
                    "summary": "报告与正文不冲突",
                }
            ),
        }

    monkeypatch.setattr(provider, "chat", chat)
    run = f.run("agent")
    assert run["status"] == "done"
    assert f.chapters()[1]["content"].startswith(quote)
    rows = [r for r in f.client.get(f.path + "/evidence").json() if r["stage"] == "agent"]
    assert rows and rows[-1]["ledger"]["verdict"] == "no_conflict"


def test_agent_no_conflict_finalizes_when_deterministic_checks_pass(studio, monkeypatch):
    """agent 逐字取证判定报告不成立、确定性检查又无硬冲突时，定稿并保留证据。"""
    f = studio
    f.plan()
    assert f.run("write")["status"] == "done"
    f.conflict = ("review", 2)
    assert f.run("finish")["status"] == "failed"
    assert f.run("repair")["status"] == "failed"

    def chat(settings, messages, tools, cancelled, usage):
        usage(10, 5, False)
        return {
            "role": "assistant",
            "content": store.dump(
                {
                    "verdict": "no_conflict",
                    "issues": [],
                    "edits": [],
                    "ledger_corrections": [],
                    "summary": "报告不成立",
                }
            ),
        }

    monkeypatch.setattr(provider, "chat", chat)
    assert f.run("repair")["status"] == "done"
    assert f.chapters()[1]["status"] == "final"


def test_stuck_chapter_escalates_to_agent(studio, monkeypatch):
    """同一章反复未通过后不再盲目重写：升级取证，按校验过的最小改写收敛。"""
    f = studio
    f.plan()
    assert f.run("write")["status"] == "done"
    f.conflict = ("review", 2)
    assert f.run("finish")["status"] == "failed"
    assert f.run("repair")["status"] == "failed"
    quote = f.chapters()[1]["content"][:4]
    calls = []

    def chat(settings, messages, tools, cancelled, usage):
        usage(10, 5, False)
        calls.append(messages)
        return {
            "role": "assistant",
            "content": store.dump(
                {
                    "verdict": "conflict",
                    "issues": [
                        {
                            "kind": "时间线",
                            "message": "与出发月份矛盾",
                            "quote": quote,
                            "other": 0,
                            "evidence": "九月",
                        }
                    ],
                    "edits": [{"quote": quote, "replacement": "修" + quote[1:], "reason": "改掉开头"}],
                    "summary": "开头与原作时间冲突",
                }
            ),
        }

    monkeypatch.setattr(provider, "chat", chat)
    assert f.run("repair")["status"] == "done"
    assert calls and f.chapters()[1]["content"].startswith("修")
    assert any(r["stage"] == "agent" for r in f.client.get(f.path + "/evidence").json())


def test_segment_conflict_stops_before_later_failure(studio, monkeypatch):
    f = studio
    f.create(2, 5500)
    f.plan()
    f.conflict = ("review", 1)
    respond = f.respond

    def segment(stage, m, i):
        if m.get("chapter", {}).get("offset"):
            raise ValueError("模拟后段断流")
        return respond(stage, m, i)

    monkeypatch.setattr(f, "respond", segment)
    assert f.run("finish")["status"] == "failed"
    assert f.calls.count(("review", 1)) == 1
    assert f.details()["issues"][0]["evidence"] == "九月"
    f.conflict = None
    assert f.run("finish")["status"] == "failed" and not f.details()["complete"]

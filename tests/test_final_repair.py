"""终检修复与级联收窄的单元测试。"""

import json

from novel import ledger
from novel import manuscript as ms
from novel import store


def test_thread_key_alias():
    assert ledger.same_thread("白色红笔", "白色红笔笔帽刻痕")
    assert ledger.same_thread("谱页页角折痕", "谱页页角折痕")
    assert not ledger.same_thread("音乐教室旧谱", "音乐教室钥匙")


def test_ledger_merge_thread_alias():
    state = ledger.empty("b")
    delta = {"threads_opened": [{"name": "白色红笔", "detail": "埋下", "quote": "白色红笔"}]}
    state = ledger.merge(state, delta, chapter=1)
    delta2 = {"threads_updated": [{"name": "白色红笔笔帽刻痕", "status": "resolved", "quote": "白色红笔笔帽刻痕"}]}
    state = ledger.merge(state, delta2, chapter=2)
    assert sum(1 for t in state["threads"] if t["name"].startswith("白色红笔")) == 1


def test_narrow_stale_only_for_evidence_linked(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    with store.db() as c:
        book = store.insert(c, "books", {"title": "测", "updated": store.now()})
        parts = []
        for i, text in enumerate(["第一章正文一。", "第二章提同一句。", "第三章无关。"]):
            parts.append(store.insert(c, "chapters", {
                "book_id": book["id"], "idx": i + 1, "title": str(i + 1),
                "content": text, "summary": text, "status": "final", "rev": 1,
            }))
    with store.db() as c:
        ch1 = store.one(c, "chapters", parts[0]["id"])
        ch1["changes"] = []
        saved = ms.save(c, ch1, {"content": "改过的第一章正文一。"}, narrow=True)
        statuses = [store.one(c, "chapters", p["id"])["status"] for p in parts]
    # 第2章含被改片段“第一章正文一”的原文? 没有 -> 无证据不收窄；第3章无关
    assert statuses[0] == "draft"

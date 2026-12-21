"""终检修复、级联收窄与定稿保险的单元测试。"""

import pytest

from novel import guard, ledger, store
from novel import manuscript as ms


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


def _book(tmp_path, monkeypatch, texts):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    with store.db() as c:
        book = store.insert(c, "books", {"title": "测", "updated": store.now()})
        parts = []
        for i, text in enumerate(texts):
            parts.append(store.insert(c, "chapters", {
                "book_id": book["id"], "idx": i + 1, "title": str(i + 1),
                "content": text, "summary": text, "status": "final", "rev": 1,
            }))
    return book["id"], parts


def test_narrow_stale_only_when_old_quote_quoted_later(tmp_path, monkeypatch):
    quote = "庙里没有人这句话他一直记到很多年以后。"
    bid, parts = _book(tmp_path, monkeypatch, [
        "山门开着一半。" + quote,
        "后来他想起「" + quote + "」便笑了。",
        "第三章完全无关。",
    ])
    with store.db() as c:
        ch1 = store.one(c, "chapters", parts[0]["id"])
        ch1["changes"] = []
        ms.save(c, ch1, {"content": "山门开着一半。庙里只剩余香。"}, narrow=True)
        st = [store.one(c, "chapters", p["id"])["status"] for p in parts]
    # ch2 原样引用了被改原句 -> stale；ch3 无关 -> 保持 final
    assert st[0] == "draft" and st[1] == "stale" and st[2] == "final"


def test_narrow_does_not_use_ngram_fragments(tmp_path, monkeypatch):
    # 整段改写产生的 n-gram 不能命中（旧判据的回归案例）
    bid, parts = _book(tmp_path, monkeypatch, [
        "山门开着一半，风吹进来，庙里没有人，香炉上积着灰。",
        "山门开着，风吹进来，庙里没有人说过的那些往事。",
        "香炉上积着灰。",
    ])
    with store.db() as c:
        ch1 = store.one(c, "chapters", parts[0]["id"])
        ch1["changes"] = []
        ms.save(c, ch1, {"content": "山门开着一半，风吹进来，庙里只剩余香，香炉上积着灰。"}, narrow=True)
        st = [store.one(c, "chapters", p["id"])["status"] for p in parts]
    assert st[0] == "draft" and st[1] == "final" and st[2] == "final"


def test_guard_rolls_back_on_mass_stale(tmp_path, monkeypatch):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 101)])
    snap = guard.snapshot(bid, "t")
    before = guard.final_count(bid)
    with store.db() as c:
        c.execute("UPDATE chapters SET status='stale' WHERE book_id=? AND idx<=20", (bid,))
    with pytest.raises(ValueError) as exc:
        guard.check(bid, before, snap, "test")
    assert "保险触发" in str(exc.value)
    assert guard.final_count(bid) == before


def test_guard_small_drop_does_not_trigger(tmp_path, monkeypatch):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 101)])
    snap = guard.snapshot(bid, "t")
    before = guard.final_count(bid)
    with store.db() as c:
        c.execute("UPDATE chapters SET status='stale' WHERE book_id=? AND idx<=1", (bid,))
    after = guard.check(bid, before, snap, "test")
    assert after == before - 1

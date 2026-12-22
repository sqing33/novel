"""终检修复、级联收窄与定稿保险的单元测试。"""

import pytest

import types

from novel import guard, ledger, manuscript as ms, serial, store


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


def test_narrow_threshold_is_16_chars(tmp_path, monkeypatch):
    # 被改掉的整句不足 16 字时不作为原文证据，不会被判成受影响。
    short = "这是一句十五个字的原句。"
    bid, parts = _book(tmp_path, monkeypatch, [short + "尾巴。", "这一章也写：" + short, "无关。"])
    with store.db() as c:
        ch1 = store.one(c, "chapters", parts[0]["id"])
        ch1["changes"] = []
        ms.save(c, ch1, {"content": "改过了。"}, narrow=True)
        st = [store.one(c, "chapters", p["id"])["status"] for p in parts]
    assert st[0] == "draft" and st[1] == "final"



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


def test_guard_snapshot_retention_keeps_latest_three(tmp_path, monkeypatch):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 21)])
    for i in range(5):
        assert guard.snapshot(bid, f"t{i}") is not None
    files = list((tmp_path / "snapshots").glob(f"{bid}-*.sqlite"))
    assert len(files) == 3


def test_guard_snapshot_skip_when_disk_low(tmp_path, monkeypatch, caplog):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 21)])
    monkeypatch.setattr(guard, "_free_bytes", lambda: 0)
    assert guard.snapshot(bid, "low") is None
    assert not list((tmp_path / "snapshots").glob("*.sqlite"))
    assert "磁盘余量" in caplog.text


def test_guard_snapshot_write_failure_leaves_no_truncated_file(tmp_path, monkeypatch, caplog):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 21)])

    def boom(_tmp):
        raise OSError("no space")

    monkeypatch.setattr(guard, "_backup_db", boom)
    assert guard.snapshot(bid, "bad") is None
    d = tmp_path / "snapshots"
    assert not list(d.glob("*.sqlite"))
    assert not list(d.glob("*.tmp"))
    assert "写入失败" in caplog.text


def _word_plan():
    chapters = [{"title": "x", "plan": "x", "words": 1000} for _ in range(10)]
    return {"volumes": [{"arcs": [{"chapters": chapters}]}]}


def test_total_word_repair_stops_on_round_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    calls = {"n": 0}

    def expand(*args, **kwargs):
        calls["n"] += 1
        return None

    monkeypatch.setattr(serial.repair, "expand", expand)
    monkeypatch.setattr(serial.continuity, "local", lambda *a, **k: [])
    meter = types.SimpleNamespace(bid="b1", rid="r1", step="")
    book = [{"idx": i + 1, "content": "字" * 100} for i in range(10)]
    msg = serial._repair_total_words(meter, {"target": 100000}, _word_plan(), book, max_rounds=2, no_progress_limit=99)
    assert calls["n"] == 2
    assert "轮次上限" in msg


def test_total_word_repair_stops_on_no_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    calls = {"n": 0}

    def expand(*args, **kwargs):
        calls["n"] += 1
        return "加"

    monkeypatch.setattr(serial.repair, "expand", expand)
    monkeypatch.setattr(serial.continuity, "local", lambda *a, **k: [])
    monkeypatch.setattr(serial.jobs, "active", lambda *a, **k: None)
    monkeypatch.setattr(serial.ms, "save", lambda c, ch, *a, **k: ch)
    monkeypatch.setattr(serial, "extract_chapter", lambda m, ch: ch)
    monkeypatch.setattr(serial, "run_chapter", lambda m, d, p, book, i, words, total: book[i])
    meter = types.SimpleNamespace(bid="b1", rid="r1", step="")
    book = [{"idx": i + 1, "content": "字" * 100} for i in range(10)]
    msg = serial._repair_total_words(meter, {"target": 100000}, _word_plan(), book, max_rounds=99, no_progress_limit=2)
    assert calls["n"] == 2
    assert "连续无进展" in msg


def test_same_thread_exact_or_explicit_alias_only(monkeypatch):
    assert ledger.same_thread("白色红笔", "白色 红笔")
    # 归一化后的子串包含不得算同一条线索（旧判据会把「草稿纸」并进「草稿纸上的长直线」）
    assert not ledger.same_thread("草稿纸", "草稿纸上的长直线")
    assert not ledger.same_thread("白色红笔", "白色红笔笔帽刻痕")
    monkeypatch.setitem(ledger.THREAD_ALIASES, ledger.thread_key("白色红笔"), ledger.thread_key("白色红笔笔帽刻痕"))
    assert ledger.same_thread("白色红笔", "白色红笔笔帽刻痕")


def test_ledger_merge_thread_explicit_alias(monkeypatch):
    monkeypatch.setitem(ledger.THREAD_ALIASES, ledger.thread_key("白色红笔"), ledger.thread_key("白色红笔笔帽刻痕"))
    state = ledger.empty("b")
    delta = {"threads_opened": [{"name": "白色红笔", "detail": "埋下", "quote": "白色红笔"}]}
    state = ledger.merge(state, delta, chapter=1)
    delta2 = {"threads_updated": [{"name": "白色红笔笔帽刻痕", "status": "resolved", "quote": "白色红笔笔帽刻痕"}]}
    state = ledger.merge(state, delta2, chapter=2)
    assert sum(1 for t in state["threads"] if t["name"].startswith("白色红笔")) == 1


def test_guard_snapshot_keep_is_configurable(tmp_path, monkeypatch):
    bid, _ = _book(tmp_path, monkeypatch, [f"第{i}章。" for i in range(1, 21)])
    monkeypatch.setenv("NOVEL_GUARD_KEEP", "1")
    for i in range(3):
        guard.snapshot(bid, f"k{i}")
    assert len(list((tmp_path / "snapshots").glob(f"{bid}-*.sqlite"))) == 1

"""终检修复、级联收窄与定稿保险的单元测试。"""

import pytest

from novel import manuscript as ms, store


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
    # 被改掉的整句只有 15 字时不作为原文证据，不会被判成受影响。
    short = "这是一句十五个字的原句。"  # 13 chars incl punctuation -> below 16
    bid, parts = _book(tmp_path, monkeypatch, [short + "尾巴。", "这一章也写：" + short, "无关。"])
    with store.db() as c:
        ch1 = store.one(c, "chapters", parts[0]["id"])
        ch1["changes"] = []
        ms.save(c, ch1, {"content": "改过了。"}, narrow=True)
        st = [store.one(c, "chapters", p["id"])["status"] for p in parts]
    assert st[0] == "draft" and st[1] == "final"

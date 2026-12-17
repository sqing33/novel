"""阅读跨章记忆与故事状态的适配层。

诊断与修复只通过本模块读取 story state，方便并行分支合入专用故事状态账本后
只改这里。目前兼容两类现有来源：
1. chapters.changes（定稿章节的章末人物/伏笔/信息差）；
2. expansion_reviews.ledger（扩写审校台账，按当前定稿版本对齐）。
"""

import json

from . import continuity
from .store import chapters


def _expansion(c, bid):
    row = c.execute("SELECT * FROM expansions WHERE book_id=?", (bid,)).fetchone()
    return dict(row) if row else None


def _ledgers(c, bid, before):
    """读取当前定稿版本对应、无冲突的最近一次扩写审校台账。"""
    rows = c.execute(
        """SELECT ch.idx, r.ledger FROM expansion_reviews r
        JOIN chapters ch ON ch.id=r.chapter_id AND ch.rev=r.rev
        WHERE ch.book_id=? AND ch.idx<? AND ch.status='final' AND r.issues='[]'
        ORDER BY r.rowid""",
        (bid, before),
    ).fetchall()
    result = {}
    for idx, raw in rows:
        try:
            ledger = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(ledger, dict) and isinstance(ledger.get("events"), list):
            result[idx] = ledger
    return result


def _clip(text, limit=7000):
    if len(text) <= limit:
        return text
    return text[: limit // 2] + "……（节选）……" + text[-limit // 2 :]


def target_words(plan, idx):
    """按分章规划读取目标字数，找不到时返回 0。"""
    if not plan:
        return 0
    try:
        rows = list(continuity._outline(plan))
    except (TypeError, KeyError, AttributeError):
        return 0
    if 0 < idx <= len(rows):
        words = rows[idx - 1][2].get("words", 0)
        if isinstance(words, int) and words > 0:
            return words
    return 0


def snapshot(c, bid, before):
    """返回供诊断/修复使用的前文状态快照（只含 before 之前的章节）。"""
    book_row = c.execute("SELECT * FROM books WHERE id=?", (bid,)).fetchone()
    if book_row is None:
        return None
    book = dict(book_row)
    past = chapters(c, bid, before)
    # 已定稿与待复核（stale）章节都承载当前前文事实；草稿仅在作为紧邻上一章时提供正文。
    usable = [
        ch
        for ch in past
        if ch["status"] in ("final", "stale") and (ch["content"].strip() or ch["changes"])
    ]
    ledgers = _ledgers(c, bid, before)
    enriched = []
    for ch in usable:
        item = dict(ch)
        if ch["idx"] in ledgers:
            item["ledger"] = ledgers[ch["idx"]]
        enriched.append(item)

    state = {}
    for old in usable:
        for fact in old["changes"]:
            if not all(fact.get(key) for key in ("kind", "name", "field", "value", "quote")):
                continue
            state[(fact["kind"], fact["name"], fact["field"])] = {
                **fact,
                "source": old["idx"],
                "revision": old["rev"],
            }
    facts = [
        {
            "chapter": f["source"],
            "kind": f["kind"],
            "name": f["name"],
            "field": f["field"],
            "value": f["value"],
            "quote": f["quote"],
        }
        for f in sorted(state.values(), key=lambda row: -row["source"])[:120]
    ]
    threads = continuity._open_threads(enriched)
    open_threads = [
        {
            "name": name,
            "since": idx,
            "kind": event.get("kind", "伏笔"),
            "field": event.get("field", "状态"),
            "value": event.get("value", ""),
            "quote": event.get("quote", ""),
        }
        for name, (idx, event) in sorted(
            threads.items(), key=lambda pair: pair[1][0], reverse=True
        )
    ]
    summaries = [
        {
            "chapter": ch["idx"],
            "title": ch["title"],
            "status": ch["status"],
            "summary": (ch["summary"] or ch["content"][:180])[:280],
        }
        for ch in usable[-10:]
    ]
    # 紧邻上一章即便处于待复核/草稿，也提供其正文用于判断时间线与场景重复。
    prev = past[-1] if past and (past[-1]["content"].strip() or past[-1]["summary"].strip()) else (
        usable[-1] if usable else None
    )
    previous = None
    if prev is not None:
        previous = {
            "chapter": prev["idx"],
            "title": prev["title"],
            "status": prev["status"],
            "content": _clip(prev["content"]),
        }

    exp = _expansion(c, bid)
    plan = None
    source = ""
    if exp:
        source = exp.get("source") or ""
        if exp.get("plan"):
            try:
                plan = json.loads(exp["plan"])
            except (TypeError, ValueError):
                plan = None
    synopsis = (plan or {}).get("synopsis") or book.get("premise") or ""
    ending = (plan or {}).get("ending") or ""
    material = {
        "book": {
            "title": book["title"],
            "synopsis": book.get("premise") or synopsis,
            "ending": ending,
            "genre": book.get("genre") or "",
            "rules": book.get("rules") or "",
            "style": book.get("style") or "",
        },
        "book_summary": {
            "synopsis": synopsis,
            "ending": ending,
            "source_excerpt": source[:4000],
        },
        "source": source,
        "story_state": {
            "recent_summaries": summaries,
            "facts": facts,
            "open_threads": open_threads,
            "previous_end": (prev["content"][-600:] if prev is not None else ""),
        },
        "previous_chapter": previous,
    }
    return {
        "material": material,
        "target_words": target_words(plan, before) or 2500,
        "is_expansion": exp is not None,
    }

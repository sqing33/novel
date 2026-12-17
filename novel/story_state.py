"""诊断与修复读取故事状态的唯一适配层。

诊断、修复与一键重生成只通过本模块读取故事状态，统一以 novel.ledger
（固定结构 novel.story_state/1）为唯一真相：前文事实、章节摘要索引、
未回收伏笔与账本文本都从 ledger.load 派生，不再单独维护
chapters.changes / expansion_reviews.ledger 的另一套状态。
"""

import json

from . import continuity, ledger
from .store import chapters


def _expansion(c, bid):
    row = c.execute("SELECT * FROM expansions WHERE book_id=?", (bid,)).fetchone()
    return dict(row) if row else None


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


def _facts(state):
    """把账本结构展开为诊断/修复沿用的扁平事实清单（只读账本，无第二来源）。"""
    rows = []
    for rel in state.get("relationships") or []:
        source, target = rel.get("source", ""), rel.get("target", "")
        if source and target and rel.get("status"):
            rows.append(
                {
                    "chapter": rel.get("since_chapter", 0),
                    "kind": "人物关系",
                    "name": f"{source}→{target}",
                    "field": "关系",
                    "value": rel["status"],
                    "quote": rel.get("quote", ""),
                }
            )
    for event in state.get("events") or []:
        summary = event.get("summary", "")
        if summary:
            rows.append(
                {
                    "chapter": event.get("chapter", 0),
                    "kind": "事件",
                    "name": summary[:60],
                    "field": "进展",
                    "value": summary,
                    "quote": event.get("quote", ""),
                }
            )
    for item in state.get("items") or []:
        name = item.get("name", "")
        if not name:
            continue
        bits = [str(x) for x in (item.get("owner"), item.get("location"), item.get("state")) if x]
        if not bits:
            continue
        rows.append(
            {
                "chapter": item.get("chapter", 0),
                "kind": item.get("kind", "道具"),
                "name": name,
                "field": "状态",
                "value": "；".join(bits)[:800],
                "quote": item.get("quote", ""),
            }
        )
    through = state.get("through_chapter", 0)
    for name, char in (state.get("characters") or {}).items():
        if not name:
            continue
        if char.get("state"):
            rows.append(
                {
                    "chapter": through,
                    "kind": "人物",
                    "name": name,
                    "field": "状态",
                    "value": char["state"],
                    "quote": "",
                }
            )
        for knowledge in char.get("knowledge") or []:
            if knowledge:
                rows.append(
                    {
                        "chapter": through,
                        "kind": "信息差",
                        "name": name,
                        "field": "知情",
                        "value": knowledge,
                        "quote": "",
                    }
                )
    for thread in state.get("threads") or []:
        name = thread.get("name", "")
        if not name:
            continue
        status = "已回收" if thread.get("status") == "resolved" else "未回收"
        detail = thread.get("detail", "")
        rows.append(
            {
                "chapter": thread.get("last_chapter", thread.get("opened_chapter", 0)),
                "kind": "伏笔",
                "name": name,
                "field": "状态",
                "value": f"{status}：{detail}"[:800],
                "quote": thread.get("quote", ""),
            }
        )
    rows = [row for row in rows if row.get("name") and row.get("value")]
    rows.sort(key=lambda row: -int(row.get("chapter") or 0))
    return rows[:120]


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
    # 唯一真相：账本统一从 ledger 读取（与 generate/expand/review 同口径）。
    state = ledger.load(c, bid, through=before - 1, statuses=("final", "stale"))
    by_chapter = {row.get("chapter"): row for row in state.get("chapters", [])}

    summaries = [
        {
            "chapter": ch["idx"],
            "title": (by_chapter.get(ch["idx"]) or {}).get("title") or ch["title"],
            "status": ch["status"],
            "summary": (
                (by_chapter.get(ch["idx"]) or {}).get("summary")
                or ch["summary"]
                or ch["content"][:180]
            )[:280],
        }
        for ch in usable[-10:]
    ]
    open_threads = [
        {
            "name": thread.get("name", ""),
            "since": thread.get("opened_chapter", 0),
            "last_chapter": thread.get("last_chapter", thread.get("opened_chapter", 0)),
            "kind": "伏笔",
            "field": "状态",
            "value": "未回收",
            "detail": thread.get("detail", ""),
            "known_by": thread.get("known_by", []),
            "quote": thread.get("quote", ""),
        }
        for thread in state.get("threads", [])
        if thread.get("status") != "resolved" and thread.get("name")
    ]
    open_threads.sort(key=lambda item: -int(item.get("last_chapter") or 0))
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
            "facts": _facts(state),
            "open_threads": open_threads,
            "previous_end": (prev["content"][-600:] if prev is not None else ""),
            "schema": ledger.SCHEMA,
            "through_chapter": state.get("through_chapter", 0),
            "ledger": ledger.render(state, limit=8000),
        },
        "previous_chapter": previous,
    }
    return {
        "material": material,
        "target_words": target_words(plan, before) or 2500,
        "is_expansion": exp is not None,
        "state": state,
    }

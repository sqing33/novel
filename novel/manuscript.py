"""Derive memory only from accepted revisions in the requested past."""

import difflib
import re
from collections import Counter
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from . import ledger
from .store import chapters, dump, is_expansion, now, one, touch, update


class Change(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    kind: Literal["人物", "伏笔", "信息差"]
    name: str = Field(max_length=160)
    field: str = Field(max_length=160)
    value: str = Field(max_length=1000)
    quote: str = Field(max_length=2000)


def normalize(changes):
    try:
        return [
            x.model_dump() for x in TypeAdapter(list[Change]).validate_python(changes)
        ]
    except ValueError:
        raise HTTPException(
            422, "每项记忆都需要类别、名称、字段、值和正文原句"
        ) from None


def key(f):
    return (f["kind"], f["name"], f["field"])


def history(c, ch):
    c.execute(
        "INSERT INTO history VALUES (?,?,?,?)", (ch["id"], ch["rev"], dump(ch), now())
    )


def revision(ch, rev):
    if ch["rev"] != rev:
        raise HTTPException(409, "章节已被其他操作修改，请保留本地稿并刷新核对。")


def _change_terms(ch, values):
    """从本章改动里取可做文本证据的连续片段（>=8 字，空白无关）。"""
    terms = set()
    for field in ("content", "summary"):
        if field in values:
            terms |= _terms_between(ch.get(field, "") or "", values.get(field) or "")
    if "changes" in values:
        old_changes = dump(ch.get("changes") or [])
        new_changes = values.get("changes") or ""
        if isinstance(new_changes, list):
            new_changes = dump(new_changes)
        terms |= _terms_between(old_changes, new_changes)
    return {t for t in terms if len(t) >= 8}


def _terms_between(old, new):
    old = old or ""
    new = new or ""
    if old == new:
        return set()
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    out = set()
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for block in (old[i1:i2], new[j1:j2]):
            block = "".join(block.split())
            if len(block) >= 8:
                out.add(block)
            for piece in re.split(r"[，。！？、；：,.;:!?\n]", block):
                piece = piece.strip()
                if len(piece) >= 8:
                    out.add(piece)
    return out


def save(c, ch, changes, *, generated=False, narrow=False):
    values = {k: v for k, v in changes.items() if k != "rev" and v != ch.get(k)}
    if "plan" in values and ch["locked"] and values.get("locked", True):
        raise HTTPException(409, "请先解锁章纲再修改")
    if "content" in values:
        for field, blank in [("summary", ""), ("changes", [])]:
            values[field] = (
                changes.get(field, blank) if generated or field in values else blank
            )
    if "changes" in values:
        values["changes"] = dump(normalize(values["changes"]))
    if not values:
        return ch
    history(c, ch)
    if any(k in values for k in ("content", "changes", "summary")):
        if ch["status"] == "final":
            terms = _change_terms(ch, values) if narrow else set()
            for later in c.execute(
                "SELECT id FROM chapters WHERE book_id=? AND idx>? AND status='final'",
                (ch["book_id"], ch["idx"]),
            ).fetchall():
                old = one(c, "chapters", later["id"])
                if narrow:
                    # 级联收窄：只把「正文/摘要/记忆里直接引用被改文字片段」的后续
                    # final 章置 stale，不再把后面所有章一律作废。判据是文本证据
                    # （被改动的连续片段 >= 8 字必须出现在后章正文/摘要/changes）。
                    hay = (old.get("content") or "") + (old.get("summary") or "") + dump(old.get("changes") or [])
                    if not (terms and any(term in hay for term in terms)):
                        continue
                history(c, old)
                update(
                    c, "chapters", old["id"], {"status": "stale", "rev": old["rev"] + 1}
                )
        values["status"] = "draft"
    touch(c, ch["book_id"])
    saved = update(c, "chapters", ch["id"], {**values, "rev": ch["rev"] + 1})
    ledger.save_delta(c, saved, None)
    return saved


def previous(c, ch):
    return chapters(c, ch["book_id"], ch["idx"])


def require_previous(c, ch):
    first = c.execute(
        "SELECT idx FROM chapters WHERE book_id=? AND idx<? AND status!='final' ORDER BY idx LIMIT 1",
        (ch["book_id"], ch["idx"]),
    ).fetchone()
    if first:
        raise HTTPException(409, f"请先复核并定稿第 {first[0]} 章，防止沿用失效记忆")


def facts_at(past):
    state = {}
    for old in past:
        if old["status"] != "final":
            continue
        for f in old["changes"]:
            state[key(f)] = {**f, "source": old["idx"], "revision": old["rev"]}
    return sorted(state.values(), key=lambda f: -f["source"])


def check(c, ch):
    book = one(c, "books", ch["book_id"])
    text = ch["content"].strip()
    errors = []
    warnings = []
    if not text:
        errors.append("正文为空")
    if re.search(
        r"---CHANGES---|<think>|</think>|^#{0,3}\s*(?:系统提示词|system prompt)\s*[:：]",
        text,
        re.MULTILINE | re.IGNORECASE,
    ):
        errors.append("正文含模型协议或内部提示，请移除")
    if len(text) < 300:
        warnings.append("正文不足 300 字，确认是否为短章")
    if text and text[-1] not in "。？！…”’」』）.!?—":
        warnings.append("结尾可能截断，请检查最后一句")
    if not ch["plan"].strip():
        warnings.append("缺少章纲")
    if not ch["summary"].strip():
        warnings.append("未填摘要，定稿时将使用正文首尾摘录")
    for word in re.split(r"[\n,，、]+", book["banned"]):
        if word.strip() and word.strip() in text:
            warnings.append(
                f"禁用词「{word.strip()}」出现 {text.count(word.strip())} 次"
            )
    for phrase, num in Counter(
        s.strip() for s in re.split("[。！？\n]", text) if len(s.strip()) >= 10
    ).items():
        if num >= 2:
            warnings.append(f"重复 {num} 次「{phrase[:32]}」")
        if num >= 4:
            errors.append("同一长句重复至少四次，请排除生成退化")
    for pat in ("不禁倒吸一口凉气", "嘴角勾起一抹", "空气仿佛凝固", "时间仿佛静止"):
        if pat in text:
            warnings.append(f"可尝试具体描写替换套语「{pat}」")
    state = {key(f): f for f in facts_at(previous(c, ch))}
    seen = set()
    for idx, item in enumerate(ch["changes"], 1):
        if not all(item.values()):
            errors.append(f"第 {idx} 条记忆尚未填完，请补齐名称、字段、值和引文")
            continue
        k = key(item)
        label = " · ".join(k)
        if item["quote"] not in text:
            errors.append(f"{label} 的引文不在当前正文中")
        if k in seen:
            errors.append(f"{label} 只能保留一个章末值")
        seen.add(k)
        if k in state and state[k]["value"] != item["value"]:
            warnings.append(
                f"{label} 从第 {state[k]['source']} 章的「{state[k]['value']}」改为「{item['value']}」，请核对"
            )
    return {
        "errors": errors,
        "warnings": warnings,
        "words": len(re.sub(r"\s", "", text)),
    }


def excerpt(text):
    return text if len(text) <= 350 else text[:170] + "……" + text[-170:]


def commit(c, ch):
    if ch["status"] == "final":
        return ch
    require_previous(c, ch)
    report = check(c, ch)
    if report["errors"]:
        raise HTTPException(422, "；".join(report["errors"]))
    history(c, ch)
    touch(c, ch["book_id"])
    old_rev = ch["rev"]
    saved = update(
        c,
        "chapters",
        ch["id"],
        {
            "rev": old_rev + 1,
            "status": "final",
            "summary": ch["summary"].strip() or excerpt(ch["content"].strip()),
        },
    )
    ledger.carry(c, ch["id"], old_rev, saved["rev"])
    ledger.persist(c, ch["book_id"], saved["idx"])
    return saved


def tokens(s):
    # Conservative CJK estimate. Provider usage is accounted separately.
    n = sum(ord(x) > 127 for x in s)
    return (n * 6 + len(s) - n + 3) // 4


def context(c, ch):
    book = one(c, "books", ch["book_id"])
    arc = one(c, "arcs", ch["arc_id"])
    vol = one(c, "volumes", arc["volume_id"])
    past = previous(c, ch)
    accepted = [p for p in past if p["status"] == "final"]
    facts = facts_at(accepted)
    budget = book["budget"]
    parts = []
    dropped = []
    used = 0

    def add(label, value, clip=False):
        nonlocal used
        if not value.strip():
            return
        prefix = f"【{label}】\n"
        piece = prefix + value + "\n"
        if used + tokens(piece) > budget:
            dropped.append(label)
            if not clip:
                return
            n = max(0, (budget - used - tokens(prefix) - 4) * 2 // 3)
            if n < 20:
                return
            piece = prefix + value[:n] + "…\n"
        parts.append(piece)
        used += tokens(piece)

    add("作品", f"{book['title']} · {book['genre']}\n{book['premise']}")
    add("世界规则", book["rules"])
    add("文风", book["style"])
    add("禁用词", book["banned"])
    add("当前章纲", f"第 {ch['idx']} 章 {ch['title']}\n{ch['plan']}")
    mandatory = list(dropped)
    if not is_expansion(c, ch["book_id"]):
        state = ledger.load(c, ch["book_id"], through=ch["idx"] - 1)
        if state.get("through_chapter"):
            add("故事状态账本", ledger.render(state, focus=ch["plan"], limit=3200), True)
    for f in sorted(facts, key=lambda x: x["name"] not in ch["plan"]):
        add(
            f"{f['kind']} · 第{f['source']}章",
            f"{f['name']} / {f['field']} = {f['value']}",
        )
    add("本卷计划", vol["title"] + " " + vol["outline"], True)
    add("本弧计划", arc["title"] + " " + arc["outline"], True)
    if accepted:
        last = accepted[-1]
        add("最近定稿摘要", last["summary"][:500], True)
        add("最近定稿结尾", last["content"][-800:], True)
        for p in reversed(accepted[-4:-1]):
            add(f"第{p['idx']}章摘要", p["summary"][:350], True)
        older = accepted[:-4]
        # Only include completed 20-chapter blocks. Current-window details are in facts.
        boundary = len(older) // 20 * 20
        for end in range(boundary, 0, -20):
            block = older[max(0, end - 20) : end]
            add(
                f"回顾 {block[0]['idx']}–{block[-1]['idx']}",
                "\n".join(f"{p['idx']}. {p['summary'][:28]}" for p in block),
                True,
            )
    if len(accepted) != len(past):
        dropped.append("未定稿或待复核的前章已排除")
    text = "".join(parts)
    return {
        "text": text,
        "tokens": tokens(text),
        "budget": budget,
        "dropped": dropped,
        "facts": facts,
        "mandatory_missing": mandatory,
    }

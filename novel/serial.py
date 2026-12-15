"""Run a confirmed book in reading order. No remote call holds a database lock."""

import json

from . import continuity, jobs, provider, store
from . import manuscript as ms
from .store import db, dump, now, one


def length(ch):
    return len("".join(ch["content"].split()))


def load_book(bid, cursor):
    with db(False) as c:
        chapters = store.chapters(c, bid)
        # A new revision (including a downstream stale revision) invalidates its ledger.
        for idx, ledger in c.execute(
            """SELECT ch.idx, r.ledger FROM expansion_reviews r JOIN chapters ch
            ON ch.id=r.chapter_id AND ch.rev=r.rev WHERE ch.book_id=?
            AND ch.status='final' AND r.issues='[]'
            AND r.stage=CASE WHEN ch.idx<=? THEN 'audit' ELSE 'review' END ORDER BY r.rowid""",
            (bid, cursor),
        ):
            chapters[idx - 1]["ledger"] = json.loads(ledger)
        return chapters


_DRAFT = (
    "你是中文长篇小说作家。按章纲写完整中文小说正文，延续已有文风与人物认知，不重复章名。"
    "只输出纯正文：不要标题、说明、摘要、事实清单或 JSON。\n"
    "字数要求非常严格：正文（去掉空白）控制在 {low} 到 {high} 字之间，目标 {words} 字。"
    "超过 {high} 字即不合格。请在约 {words} 字处结束本章。\n"
)


def prepare(meter, d, plan, ch, words, total, past):
    if ch["content"].strip() and ch["summary"].strip():
        return ch
    stage = "extract" if ch["content"].strip() else "draft"
    material = {"chapter": {k: ch[k] for k in ("idx", "title", "plan", "content")}}
    if stage == "draft":
        with db(False) as c:
            context = ms.context(c, ch)
        prompt = _DRAFT.format(
            low=words * 96 // 100, high=words * 103 // 100, words=words
        ) + (
            "这是原作的长篇扩写，从头重构场景，不从原作结尾续写。延续视角和文风，遵守原作事实、留白和叙事边界。"
            "只写当前章，不把卷弧计划、创作新增或未来事件当作前情。只在终章完成结局，不添加后日谈。"
            "对照前章结尾、人物知情范围与伏笔，自然推进，避免重复。正文不加标题和标签。"
            "words 是去掉空白后含标点的正文目标，尽量达到且不多于目标的 103%。"
        )
        material.update(
            source=d["source"],
            facts=plan["facts"],
            ending=plan["ending"],
            context=context["text"],
            words=words,
            total=total,
            previous_end=past[-1]["content"][-800:] if past else "",
            history=continuity._select(continuity._memory(past), ch["plan"], 2400),
        )
        # 部分模型（如 deepseek-v4.1-flash）在创作长文时会忽略 JSON 包裹，直接输出正文。
        # 先按纯正文接收并保存，再用独立的提取阶段生成摘要和事实台账。
        content = meter("draft", prompt, material, plain=True).strip()
        with db() as c:
            jobs.active(c, meter.rid)
            ch = ms.save(c, ch, {"content": content}, generated=True)
        stage = "extract"
        material = {"chapter": {k: ch[k] for k in ("idx", "title", "plan", "content")}}
    prompt = provider._TASKS[stage][1] + provider._FACTS
    raw = meter(stage, prompt, material)
    values = provider._result(dump(raw), stage, ch)
    with db() as c:
        jobs.active(c, meter.rid)
        return ms.save(c, ch, values, generated=True)


def record(meter, ch, stage, issues, ledger):
    with db() as c:
        jobs.active(c, meter.rid)
        ms.revision(one(c, "chapters", ch["id"]), ch["rev"])
        if not issues and stage == "review":
            ch = ms.commit(c, ch)
        c.execute(
            """INSERT INTO expansion_reviews(chapter_id,rev,stage,ledger,issues,created,run_id)
               VALUES(?,?,?,?,?,?,?)""",
            (ch["id"], ch["rev"], stage, dump(ledger), dump(issues), now(), meter.rid),
        )
        c.execute(
            "UPDATE expansions SET issues=? WHERE book_id=?", (dump(issues), meter.bid)
        )
        if not issues and stage == "audit":
            c.execute(
                "UPDATE expansions SET audit_cursor=? WHERE book_id=?",
                (ch["idx"], meter.bid),
            )
        if issues:
            c.execute("UPDATE runs SET chapter_id=? WHERE id=?", (ch["id"], meter.rid))
    if issues:
        raise ValueError(
            f"第 {ch['idx']} 章未通过，请修订后继续。" + issues[0]["message"]
        )
    return {**ch, "ledger": ledger}


def inspect_chapter(meter, d, plan, prefix, stage):
    ch = prefix[-1]
    issues = continuity.local(plan, prefix, False) if stage == "review" else []
    with db(False) as c:
        errors = ms.check(c, ch)["errors"]
    issues.extend(
        continuity._issue("正文或记忆", e, ch["idx"], ch["content"][:60])
        for e in errors
    )
    ledger = {}
    if not issues:

        def ask(kind, instruction, material):
            if stage == "audit":
                instruction += "这是独立的完结复审，请重新从正文核查，尤其检查跨卷衔接、原作结局与遗漏。"
            return meter(kind, instruction, {**material, "stage": stage})

        issues, ledger = continuity.review(d["source"], plan, prefix, ask)
    for issue in issues:
        if issue["other"]:
            issue["other_rev"] = prefix[issue["other"] - 1]["rev"]
    return record(meter, ch, stage, issues, ledger)


def final_checks(meter, d, plan, chapters):
    issues = continuity.local(plan, chapters, True)
    words = sum(map(length, chapters))
    target = d["target"]
    ceiling = target * 105 // 100
    if not target <= words <= ceiling:
        issues.append(
            continuity._issue(
                "总字数",
                f"实际正文 {words} 字，须在 {target} 至 {ceiling} 字之间，请补写或精简。",
                len(chapters),
            )
        )
    if issues:
        ch = chapters[issues[0]["chapter"] - 1]
        record(meter, ch, "local", issues, {})
    return words


def write_book(meter, d):
    if d["complete"]:
        return "本书已完结"
    plan = json.loads(d["plan"])
    budgets = [ch["words"] for _, _, ch in continuity._outline(plan)]
    book = load_book(meter.bid, d["audit_cursor"])
    total = len(book)
    if (
        not total
        or total != len(budgets)
        or any(ch["idx"] != i for i, ch in enumerate(book, 1))
    ):
        raise ValueError("目录与已确认规划不一致，请核对书库")
    if issues := json.loads(d["issues"]):
        with db(False) as c:
            failed = c.execute(
                """SELECT ch.idx FROM expansion_reviews r JOIN chapters ch
                ON ch.id=r.chapter_id WHERE ch.book_id=? AND r.issues!='[]' AND ch.rev=r.rev AND r.stage!='local'
                ORDER BY r.rowid DESC LIMIT 1""",
                (meter.bid,),
            ).fetchone()
        corrected = any(
            issue.get("other_rev")
            and book[issue["other"] - 1]["rev"] != issue["other_rev"]
            for issue in issues
        )
        if failed and not corrected:
            raise ValueError(
                f"请先修订第 {failed[0]} 章或对照章再复核，已保留冲突证据。"
            )
    start = next((i for i, ch in enumerate(book) if ch["status"] != "final"), total)
    count = meter.request.count
    stop = min(total, start + count) if meter.request.action == "write" else total
    spent = sum(map(length, book[:start]))
    planned = sum(budgets[:start])
    for i in range(start, stop):
        meter.step = f"第 {(i - start) // count + 1} 批 · 第 {i + 1}/{total} 章"
        # Spread drift over upcoming chapters and avoid a disproportionately long finale.
        correction = (planned - spent) // min(8, total - i)
        words = max(
            budgets[i] * 7 // 10, min(budgets[i] * 14 // 10, budgets[i] + correction)
        )
        book[i] = prepare(meter, d, plan, book[i], words, total, book[:i])
        book[i] = inspect_chapter(meter, d, plan, book[: i + 1], "review")
        spent += length(book[i])
        planned += budgets[i]
    if meter.request.action == "write":
        return f"已定稿 {stop}/{total} 章" + (
            "，请进行完结验收" if stop == total else "，可继续下一批"
        )
    # A partially audited prefix can introduce threads resolved by the unaudited suffix.
    if not d["audit_cursor"]:
        final_checks(meter, d, plan, book)
    for i in range(d["audit_cursor"], total):
        meter.step = f"完结复审 · 第 {i + 1}/{total} 章"
        book[i] = inspect_chapter(meter, d, plan, book[: i + 1], "audit")
    words = final_checks(meter, d, plan, book)
    with db() as c:
        jobs.active(c, meter.rid)
        c.execute(
            "UPDATE expansions SET complete=1,issues='[]' WHERE book_id=?", (meter.bid,)
        )
        store.touch(c, meter.bid)
    return f"全书已完结 · {total} 章 · 正文 {words} 字"

"""Run a confirmed book in reading order. No remote call holds a database lock."""

import json

from . import agent, continuity, jobs, ledger, provider, repair, store
from . import manuscript as ms
from .store import db, dump, now, one, read_settings

# 每章最多自动修订轮数（每轮重新审校）；超过后保留冲突证据并停下等待人工处理。
MAX_REPAIR = 3

# 同一章累计这么多次定稿级审校未通过后，不再盲目重写，改为升级取证。
MAX_FAILED_REVIEWS = 2

# 一次「总字数补写」最多尝试的轮数；连续多轮字数未增即提前停，避免无界烧预算。
MAX_TOTAL_WORD_ROUNDS = 30
TOTAL_WORD_NO_PROGRESS = 3


def length(ch):
    return len("".join(ch["content"].split()))


def load_book(bid, cursor):
    with db(False) as c:
        chapters = store.chapters(c, bid)
        # A new revision (including a downstream stale revision) invalidates its ledger.
        for idx, ledger_data in c.execute(
            """SELECT ch.idx, r.ledger FROM expansion_reviews r JOIN chapters ch
            ON ch.id=r.chapter_id AND ch.rev=r.rev WHERE ch.book_id=?
            AND ch.status='final' AND r.issues='[]'
            AND r.stage=CASE WHEN ch.idx<=? THEN 'audit' ELSE 'review' END ORDER BY r.rowid""",
            (bid, cursor),
        ):
            chapters[idx - 1]["ledger"] = json.loads(ledger_data)
        return chapters


_DRAFT = (
    "你是中文长篇小说作家。按章纲写完整中文小说正文，延续已有文风与人物认知，不重复章名。"
    "只输出纯正文：不要标题、说明、摘要、事实清单或 JSON。\n"
    "字数要求非常严格：正文（去掉空白）控制在 {low} 到 {high} 字之间，目标 {words} 字。"
    "超过 {high} 字即不合格。请在约 {words} 字处结束本章。\n"
    "【续写前必读】story_state 是截至上一章定稿的故事状态账本，与 previous_end、context 一起作为硬前情：\n"
    "1. 只能从上一章结尾之后往下推进；禁止倒回关系/进度，禁止把已发生、已看过、已听过的事写成未发生或第一次；\n"
    "2. 禁止重演 forbidden 中的已完成进度与已用桥段，禁止照抄前章场景、段落、动作或对白，同一章内同一道具动作不要写两遍；\n"
    "3. 时间指代以 story_state 的时间线故事日为锚点：第二天/次日=+1，当天/当晚=+0，N天后=+N；\n"
    "4. 未回收伏笔必须沿用 threads 中的名称、细节与知情者，不得每章重新猜设定。\n"
)


def prepare(meter, d, plan, ch, words, total, past):
    if ch["content"].strip() and ch["summary"].strip():
        return ch
    if not ch["content"].strip():
        with db(False) as c:
            context = ms.context(c, ch)
            state = ledger.load(c, meter.bid, through=ch["idx"] - 1)
        seen = ledger.render(state, focus=ch["plan"], limit=4200)
        prompt = _DRAFT.format(
            low=words * 96 // 100, high=words * 103 // 100, words=words
        ) + ledger.HARD_RULES + (
            "这是原作的长篇扩写，从头重构场景，不从原作结尾续写。延续视角和文风，遵守原作事实、留白和叙事边界。"
            "只写当前章，不把卷弧计划、创作新增或未来事件当作前情。只在终章完成结局，不添加后日谈。"
            "对照前章结尾、人物知情范围与伏笔，自然推进，避免重复。正文不加标题和标签。"
            "words 是去掉空白后含标点的正文目标，尽量达到且不多于目标的 103%。"
        )
        material = {
            "chapter": {k: ch[k] for k in ("idx", "title", "plan")},
            "source": d["source"],
            "facts": plan["facts"],
            "ending": plan["ending"],
            "context": context["text"],
            "story_state": seen,
            "words": words,
            "total": total,
            "previous_end": past[-1]["content"][-800:] if past else "",
            "history": continuity._select(continuity._memory(past), ch["plan"], 2400),
        }
        # 部分模型（如 deepseek-v4.1-flash）在创作长文时会忽略 JSON 包裹，直接输出正文。
        # 先按纯正文接收并保存，再用独立的提取阶段生成摘要和事实台账。
        content = meter("draft", prompt, material, plain=True).strip()
        with db() as c:
            jobs.active(c, meter.rid)
            ch = ms.save(c, ch, {"content": content}, generated=True)
    return extract_chapter(meter, ch)


def extract_chapter(meter, ch):
    """从当前正文提取摘要、兼容事实与结构化账本增量，并保存到 story_deltas。"""
    with db(False) as c:
        state = ledger.load(c, meter.bid, through=ch["idx"] - 1)
    material = {
        "chapter": {k: ch[k] for k in ("idx", "title", "plan", "content")},
        "previous_state": ledger.render(state, focus=ch["plan"], limit=3600),
    }
    prompt = provider._TASKS["extract"][1] + provider._FACTS + ledger.EXTRACT_RULES
    last_error = None
    raw = values = None
    for attempt in range(3):
        note = (
            ""
            if attempt == 0
            else "上一轮提取未通过程序校验：仅返回一个 JSON 对象，summary 与 changes 字段齐全，"
            "changes 每条 quote 和 ledger 中所有 quote 必须逐字连续摘录 chapter.content，不能改写、拼接或省略。"
        )
        try:
            raw = meter("extract", prompt + note, material)
            if not isinstance(raw, dict):
                raise TypeError("模型未返回 JSON 对象")
            values = provider._result(dump(raw), "extract", ch)
            break
        except (TypeError, ValueError) as exc:
            last_error = exc
            raw = values = None
            continue
    if values is None:
        raise last_error if last_error is not None else ValueError("提取结果无效")
    raw_ledger = raw.get("ledger") if isinstance(raw, dict) else None
    with db() as c:
        jobs.active(c, meter.rid)
        saved = ms.save(c, ch, values, generated=True)
        ledger.save_delta(c, saved, raw_ledger)
        return saved


def _stuck(bid, idx, issues):
    """该章是否该升级取证：反复未通过，且卡住的是需要判断的硬冲突。

    篇幅、缺章这类确定性问题的修法是扩写或补章，不是取证；只有四类硬冲突才值得让 agent 回查原句。
    """
    if not any(x.get("kind") in ledger.CONFLICT_KINDS for x in issues):
        return False
    with db(False) as c:
        failed = c.execute(
            """SELECT count(*) FROM expansion_reviews r JOIN chapters ch ON ch.id=r.chapter_id
               WHERE ch.book_id=? AND ch.idx=? AND r.issues!='[]' AND r.stage IN ('review','audit')""",
            (bid, idx),
        ).fetchone()[0]
    return failed >= MAX_FAILED_REVIEWS


def _deterministic(bid, plan, prefix):
    """不调用模型的确定性检查：本地规则、账本四类冲突与正文校验。"""
    ch = prefix[-1]
    with db(False) as c:
        state = ledger.load(c, bid, through=ch["idx"] - 1)
        delta = ledger.get_delta(c, one(c, "chapters", ch["id"]))
        errors = ms.check(c, ch)["errors"]
    issues = continuity.local(plan, prefix, False)
    issues.extend(ledger.check_conflicts(state, delta, ch))
    issues.extend(
        continuity._issue("正文或记忆", e, ch["idx"], ch["content"][:60], paragraph=1)
        for e in errors
    )
    return issues


def _record_agent(meter, ch, result):
    """把取证结论写成审校证据（stage=agent），不改写正文。"""
    with db() as c:
        jobs.active(c, meter.rid)
        c.execute(
            """INSERT INTO expansion_reviews(chapter_id,rev,stage,ledger,issues,created,run_id)
               VALUES(?,?,?,?,?,?,?)""",
            (
                ch["id"],
                ch["rev"],
                "agent",
                dump(
                    {
                        k: result[k]
                        for k in (
                            "verdict",
                            "edits",
                            "ledger_corrections",
                            "summary",
                            "turns",
                            "cost",
                            "tools",
                            "dropped",
                        )
                    }
                ),
                dump(result["issues"]),
                now(),
                meter.rid,
            ),
        )


def _escalate(meter, ch, issues):
    """卡住章升级取证：agent 只读取证，逐字校验后记录证据。

    只有 agent 自己也确认存在可核验冲突、且设置允许自动应用时，才把最小改写落回正文，
    返回改写并重新提取后的章；否则返回 None，由调用方停下并保留证据。
    """
    with db(False) as c:
        auto = bool(read_settings(c).get("agent_auto_apply", 1))
    result = agent.investigate(
        meter, ch["idx"], issues, goal=f"第 {ch['idx']} 章反复未通过审校"
    )
    _record_agent(meter, ch, result)
    if not (auto and result["verdict"] == "conflict" and result["issues"] and result["edits"]):
        return result, None
    content = ch["content"]
    for edit in result["edits"]:
        if edit["quote"] in content:
            content = content.replace(edit["quote"], edit["replacement"], 1)
    if content == ch["content"]:
        return result, None
    with db() as c:
        jobs.active(c, meter.rid)
        saved = ms.save(c, ch, {"content": content}, generated=True, narrow=True)
    return result, extract_chapter(meter, saved)


def _stop_with_evidence(meter, ch, issues, ledger_data, result):
    """记录最终未通过并停下；错误信息带上取证结论，便于人工判断是误报还是真冲突。"""
    try:
        record(meter, ch, "review", issues, ledger_data)
    except ValueError as exc:
        raise ValueError(
            f"{exc}（该章已多次未通过，已停止自动重写；agent 取证结论：{result['verdict']}，{result['summary'] or '无摘要'}）"
        ) from None
    raise AssertionError("unreachable")


def agent_review(meter, d):
    """手动触发：对当前记有冲突的章节逐章取证，只写证据不改写正文。"""
    issues = json.loads(d["issues"])
    book = load_book(meter.bid, d["audit_cursor"])
    targets = sorted({x.get("chapter") for x in issues if x.get("chapter")})
    if not targets:
        return "当前没有待取证的冲突章节"
    lines = []
    for idx in targets:
        ch = book[idx - 1]
        meter.step = f"Agent 取证 · 第 {idx}/{len(book)} 章"
        result = agent.investigate(
            meter, idx, [x for x in issues if x.get("chapter") == idx]
        )
        _record_agent(meter, ch, result)
        lines.append(
            f"第 {idx} 章：{result['verdict']}，问题 {len(result['issues'])} 条，"
            f"改写提议 {len(result['edits'])} 条，账本纠偏 {len(result['ledger_corrections'])} 条，"
            f"丢弃 {result['dropped']} 条，{result['turns']} 轮"
        )
    return "Agent 取证完成：\n" + "\n".join(lines)


def record(meter, ch, stage, issues, ledger_data, *, attempt=False):
    """写入审校证据；无问题时定稿并落账本快照；有问题时抛 ValueError 停下。"""
    ledger_data = ledger_data or {}
    with db() as c:
        jobs.active(c, meter.rid)
        if attempt:
            c.execute(
                """INSERT INTO expansion_reviews(chapter_id,rev,stage,ledger,issues,created,run_id)
                   VALUES(?,?,?,?,?,?,?)""",
                (ch["id"], ch["rev"], "auto-repair", dump({}), dump(issues), now(), meter.rid),
            )
            return ch
        current = one(c, "chapters", ch["id"])
        ms.revision(current, ch["rev"])
        if not issues and stage == "review":
            ch = ms.commit(c, current)
        if not issues and ledger_data.get("events"):
            ledger.absorb_events(c, ch, ledger_data.get("events"))
            ledger.persist(c, meter.bid, ch["idx"])
        c.execute(
            """INSERT INTO expansion_reviews(chapter_id,rev,stage,ledger,issues,created,run_id)
               VALUES(?,?,?,?,?,?,?)""",
            (ch["id"], ch["rev"], stage, dump(ledger_data), dump(issues), now(), meter.rid),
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
    return {**ch, "ledger": ledger_data}


def evaluate(meter, d, plan, prefix, stage):
    """本地规则 + 账本硬约束 + 模型审校，返回 (issues, ledger_data)。"""
    ch = prefix[-1]
    with db(False) as c:
        state = ledger.load(c, meter.bid, through=ch["idx"] - 1)
        delta = ledger.get_delta(c, one(c, "chapters", ch["id"]))
        errors = ms.check(c, ch)["errors"]
    issues = continuity.local(plan, prefix, False) if stage == "review" else []
    issues.extend(ledger.check_conflicts(state, delta, ch))
    issues.extend(
        continuity._issue("正文或记忆", e, ch["idx"], ch["content"][:60], paragraph=1)
        for e in errors
    )
    # 去重：同类型同引文只保留一条
    deduped, seen = [], set()
    for issue in issues:
        key = (issue.get("kind"), issue.get("quote"), issue.get("other"))
        if key not in seen:
            seen.add(key)
            deduped.append(issue)
    issues = deduped
    ledger_data = {}
    if not issues:

        def ask(kind, instruction, material):
            if stage == "audit":
                instruction += "这是独立的完结复审，请重新从正文核查，尤其检查跨卷衔接、原作结局与遗漏。"
            return meter(kind, instruction, {**material, "stage": stage})

        issues, ledger_data = continuity.review(
            d["source"], plan, prefix, ask, state=state
        )
    for issue in issues:
        if issue["other"]:
            other = prefix[issue["other"] - 1] if issue["other"] <= len(prefix) else None
            if other:
                issue["other_rev"] = other["rev"]
    return issues, ledger_data


def inspect_chapter(meter, d, plan, prefix, stage):
    issues, ledger_data = evaluate(meter, d, plan, prefix, stage)
    return record(meter, prefix[-1], stage, issues, ledger_data)


def run_chapter(meter, d, plan, book, i, words, total):
    """生成/取出当前章并审校；冲突时按账本自动修订（最多 MAX_REPAIR 轮），失败才停下等人工。"""
    ch = prepare(meter, d, plan, book[i], words, total, book[:i])
    book[i] = ch
    for attempt in range(MAX_REPAIR + 1):
        prefix = book[: i + 1]
        issues, ledger_data = evaluate(meter, d, plan, prefix, "review")
        if not issues:
            book[i] = record(meter, ch, "review", [], ledger_data)
            return book[i]
        if attempt == 0 and _stuck(meter.bid, ch["idx"], issues):
            # 该章已反复未通过：先取证再决定，不再盲目整章重写。
            result, fixed = _escalate(meter, ch, issues)
            if fixed is not None:
                ch = book[i] = fixed
                continue
            if result["verdict"] == "no_conflict" and not _deterministic(meter.bid, plan, prefix):
                # agent 逐字取证后判定报告不成立，且确定性检查没有硬冲突：
                # 模型审校只是线索，定稿并保留取证证据。
                book[i] = record(meter, ch, "review", [], ledger_data)
                return book[i]
            _stop_with_evidence(meter, ch, issues, ledger_data, result)
        if attempt >= MAX_REPAIR:
            record(meter, ch, "review", issues, ledger_data)
            raise AssertionError("unreachable")
        record(meter, ch, "review", issues, ledger_data, attempt=True)
        with db(False) as c:
            state = ledger.load(c, meter.bid, through=ch["idx"] - 1)
        prev_end = book[i - 1]["content"][-600:] if i else ""
        new_text = repair.revise(meter, plan, ch, words, state, issues, prev_end, prefix, force_rewrite=attempt > 0)
        if not new_text or new_text == ch["content"]:
            record(meter, ch, "review", issues, ledger_data)
            raise AssertionError("unreachable")
        with db() as c:
            jobs.active(c, meter.rid)
            ch = ms.save(c, ch, {"content": new_text}, generated=True)
        ch = extract_chapter(meter, ch)
        book[i] = ch
    raise AssertionError("unreachable")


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
                paragraph=1,
            )
        )
    if issues:
        ch = chapters[issues[0]["chapter"] - 1]
        record(meter, ch, "local", issues, {})
    return words


def _repair_total_words(meter, d, plan, book, *, max_rounds=None, no_progress_limit=None):
    """终检「总字数」不足：挑当前最缺的章，用 repair.expand 安全补写。

    补写走 ms.save(..., narrow=True)：只把正文引用被改原句的后续 final 章置 stale。
    带轮次上限与连续无进展停止，避免补不动时无限烧预算；补写调用 repair.expand
    自带的字数区间与重复桥段检查。
    """
    target = d["target"]
    budgets = [ch["words"] for _, _, ch in continuity._outline(plan)]
    max_rounds = MAX_TOTAL_WORD_ROUNDS if max_rounds is None else max_rounds
    no_progress_limit = TOTAL_WORD_NO_PROGRESS if no_progress_limit is None else no_progress_limit
    tried = set()
    rounds = stalled = 0
    while sum(map(length, book)) < target and rounds < max_rounds and stalled < no_progress_limit:
        cand = [i for i in range(len(book)) if i not in tried and budgets[i] - length(book[i]) >= 200]
        if not cand:
            break
        i = max(cand, key=lambda x: budgets[x] - length(book[x]))
        tried.add(i)
        rounds += 1
        before = sum(map(length, book))
        meter.step = f"总字数补写 · 第 {i + 1}/{len(book)} 章"
        with db(False) as c:
            state = ledger.load(c, meter.bid, through=book[i]["idx"] - 1)
        prev_end = book[i - 1]["content"][-600:] if i else ""
        text = repair.expand(meter, plan, book[i], budgets[i], state, prev_end, book[: i + 1])
        if not text:
            stalled += 1
            continue
        with db() as c:
            jobs.active(c, meter.rid)
            book[i] = ms.save(c, book[i], {"content": text}, generated=True, narrow=True)
        book[i] = extract_chapter(meter, book[i])
        book[i] = run_chapter(meter, d, plan, book, i, budgets[i], len(book))
        if sum(map(length, book)) > before:
            stalled = 0
        else:
            stalled += 1
    new_issues = continuity.local(plan, book, True)
    with db() as c:
        c.execute("UPDATE expansions SET issues=? WHERE book_id=?", (dump(new_issues), meter.bid))
    note = ""
    if sum(map(length, book)) < target:
        note = f"（轮次上限 {max_rounds} / 连续无进展 {no_progress_limit} 触发，已停）"
    return f"总字数补写完成：{sum(map(length, book))} 字，余 {len(new_issues)} 条终检问题{note}"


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
    failed = None
    if issues := json.loads(d["issues"]):
        with db(False) as c:
            failed = c.execute(
                """SELECT ch.idx FROM expansion_reviews r JOIN chapters ch
                ON ch.id=r.chapter_id WHERE ch.book_id=? AND r.issues!='[]' AND ch.rev=r.rev
                AND r.stage != 'auto-repair'
                ORDER BY r.rowid DESC LIMIT 1""",
                (meter.bid,),
            ).fetchone()
        corrected = any(
            issue.get("other_rev")
            and book[issue["other"] - 1]["rev"] != issue["other_rev"]
            for issue in issues
        )
        if failed and not corrected and meter.request.action != "repair":
            raise ValueError(
                f"请先修订第 {failed[0]} 章或对照章再复核，已保留冲突证据。"
            )
    start = next((i for i, ch in enumerate(book) if ch["status"] != "final"), total)
    count = meter.request.count
    if meter.request.action == "repair" and any(str(x.get("kind")) == "总字数" for x in issues):
        return _repair_total_words(meter, d, plan, book)
    if meter.request.action == "repair":
        target = failed[0] - 1 if failed else (start if start < total else None)
        if target is None:
            return "当前没有待自动修订的章节"
        i = target
        words = budgets[i]
        ch = prepare(meter, d, plan, book[i], words, total, book[:i])
        book[i] = ch
        for attempt in range(MAX_REPAIR + 1):
            prefix = book[: i + 1]
            issues, ledger_data = evaluate(meter, d, plan, prefix, "review")
            if not issues:
                book[i] = record(meter, ch, "review", [], ledger_data)
                return f"第 {i + 1} 章已由 AI 自动修订并通过审校"
            if attempt == 0 and _stuck(meter.bid, ch["idx"], issues):
                result, fixed = _escalate(meter, ch, issues)
                if fixed is not None:
                    ch = book[i] = fixed
                    continue
                if result["verdict"] == "no_conflict" and not _deterministic(meter.bid, plan, prefix):
                    book[i] = record(meter, ch, "review", [], ledger_data)
                    return f"第 {i + 1} 章经 Agent 取证判定报告不成立，已定稿"
                _stop_with_evidence(meter, ch, issues, ledger_data, result)
            if attempt >= MAX_REPAIR:
                record(meter, ch, "review", issues, ledger_data)
            record(meter, ch, "review", issues, ledger_data, attempt=True)
            with db(False) as c:
                state = ledger.load(c, meter.bid, through=ch["idx"] - 1)
            prev_end = book[i - 1]["content"][-600:] if i else ""
            new_text = repair.revise(meter, plan, ch, words, state, issues, prev_end, prefix, force_rewrite=attempt > 0)
            if not new_text or new_text == ch["content"]:
                record(meter, ch, "review", issues, ledger_data)
            with db() as c:
                jobs.active(c, meter.rid)
                ch = ms.save(c, ch, {"content": new_text}, generated=True, narrow=True)
            ch = extract_chapter(meter, ch)
            book[i] = ch
        raise AssertionError("unreachable")
    stop = min(total, start + count) if meter.request.action == "write" else total
    spent = sum(map(length, book[:start]))
    planned = sum(budgets[:start])
    for i in range(start, stop):
        if book[i]["status"] == "final":
            # 窄化级联后 final 章会与 stale 章交错；写批只处理非 final 章，
            # 跳过中间夹着的 final 章（否则 run_chapter 会把它们改回 draft 并级联）。
            spent += length(book[i])
            planned += budgets[i]
            continue
        meter.step = f"第 {(i - start) // count + 1} 批 · 第 {i + 1}/{total} 章"
        # Spread drift over upcoming chapters and avoid a disproportionately long finale.
        correction = (planned - spent) // min(8, total - i)
        words = max(
            budgets[i] * 7 // 10, min(budgets[i] * 14 // 10, budgets[i] + correction)
        )
        book[i] = run_chapter(meter, d, plan, book, i, words, total)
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

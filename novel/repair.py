"""按故事状态账本自动修订单章：只在当前章内扩写、定点改写或整章重写。

所有函数都不直接调用数据库；由 serial 负责保存、重抽摘要/账本与重新审校。
"""

import re

from . import ledger

_EXPAND = (
    "你是中文长篇小说编辑。把下面 chapter.content 扩写到指定字数区间，必须明显长于原稿。"
    "只在本章现有场景和已有情节内扩写：通过补充环境、动作、心理、对话细节增加篇幅，"
    "保留原有情节、人物、视角、时间线、结尾与文风；严禁引入前章已经发生的场景、事件、对话或桥段，"
    "严禁回忆/重演 story_state 里列出的已完成事件、已用桥段与禁止重复项，严禁倒回人物关系或进度，"
    "时间指代以 story_state 的时间线锚点计算，伏笔链以 story_state.threads 为准。"
    "不得新增本章没有出现的重大事件或新人物，不改变结局。只输出扩写后的完整正文纯文本，"
    "不要标题、解释、清单或 JSON。去掉空白后的字数必须在 range 区间内。"
)

_REWRITE = (
    "你是中文长篇小说编辑。按 chapter.plan 重写整章正文，消除 issues 指出的冲突，"
    "达到 words 要求的字数区间。严格以 story_state 的已发生事实为准："
    "不得倒回已确认的关系/已完成的进度，不得把已看过听过的事写成第一次，"
    "不得重演或照抄前章场景、段落、动作与对白，不得在同一章重复同一道具动作，"
    "时间指代必须遵守时间线锚点与硬约束，伏笔细节与知情者必须沿用 threads。"
    "【严禁】成段复述、回忆或重演 story_state 中列出的已完成事件（如校庆演出、图书馆坦白、表白、"
    "周末约会等），也不要按时间顺序把前情再讲一遍；这些事只可一句带过或不提。"
    "开头直接承接 previous_end 的时间、地点与人物状态往下推进，本章只写 chapter.plan 指定的新场景，"
    "不把计划中的未来事件当作前情，也不从上一章结尾重新写起。"
    "只输出纯正文，不要标题、解释、修改清单或 JSON。"
)

_PATCH = (
    "你是中文长篇小说编辑。只改写 issue.quote 这一段，消除审校指出的冲突或事实错误；"
    "保持原句/原段措辞、语气和大致长度，只改造成问题的细节，不要新增情节、场景或回忆，"
    "不得把前章旧场景写入本章，不得倒回进度，时间指代与伏笔以 story_state 为准。"
    "只输出改写后的片段纯文本，不要解释、引号、标题或 JSON。"
)


def clean(text):
    text = (text or "").strip()
    fence = re.search(r"\x60\x60\x60(?:\w+)?\s*(.*?)\x60\x60\x60", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    for prefix in ("修改后：", "重写后：", "扩写后：", "修订后的完整正文：", "完整正文：", "正文：", "片段："):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text.strip().strip('"').strip()


def length(text):
    return len("".join(text.split()))


def _target(words):
    return words * 96 // 100, words * 103 // 100


def _duplicate_local(plan, prefix, new_ch, idx):
    from . import continuity

    rows = [ch for ch in prefix if ch["idx"] != idx] + [new_ch]
    try:
        found = continuity.local(plan, rows, False)
    except Exception:
        return []
    return [x for x in found if x.get("kind") in ("重复桥段", "正文重复", "正文高度相似")]


def _ask(meter, stage, prompt, material):
    return clean(meter(stage, prompt, material, plain=True))


def expand(meter, plan, ch, words, state, prev_end, prefix):
    low, high = _target(words)
    state_text = ledger.render(state, focus=ch["plan"], limit=3800)
    material = {
        "words": words,
        "range": [low, high],
        "chapter": {k: ch[k] for k in ("idx", "title", "plan", "content")},
        "story_state": state_text,
        "previous_end": (prev_end or "")[-500:],
    }
    prompt = _EXPAND + "\n" + ledger.HARD_RULES
    original = length(ch["content"])
    for _ in range(3):
        try:
            text = _ask(meter, "expand", prompt, material)
        except (ValueError, TypeError, KeyError):
            return None
        size = length(text)
        if size < max(low, original + 80) or size > high * 115 // 100:
            continue
        if text == ch["content"]:
            continue
        trial = {**ch, "content": text}
        if _duplicate_local(plan, prefix, trial, ch["idx"]):
            continue
        return text
    return None


def rewrite(meter, plan, ch, words, state, prev_end, issues, prefix):
    low, high = _target(words)
    state_text = ledger.render(state, focus=ch["plan"], limit=3800)
    material = {
        "words": words,
        "range": [low, high],
        "chapter": {k: ch[k] for k in ("idx", "title", "plan")},
        "story_state": state_text,
        "previous_end": (prev_end or "")[-700:],
        "issues": [
            {k: x.get(k) for k in ("kind", "message", "quote", "evidence", "other")}
            for x in issues[:6]
        ],
    }
    minimum = max(1, words * 60 // 100)
    prompt = (
        _REWRITE
        + f"\n字数要求：去掉空白后正文须在 {low} 到 {high} 字之间，不得少于 {minimum} 字；请写完整场景与必要细节，不要提前收尾。\n"
        + ledger.HARD_RULES
    )
    for _ in range(3):
        try:
            text = _ask(meter, "repair", prompt, material)
        except (ValueError, TypeError, KeyError):
            continue
        size = length(text)
        if size < minimum or size > high * 115 // 100:
            continue
        trial = {**ch, "content": text}
        if _duplicate_local(plan, prefix, trial, ch["idx"]):
            continue
        return text
    return None


def patch(meter, ch, issue, state):
    quote = issue.get("quote") or ""
    content = ch["content"]
    if not quote or quote not in content:
        return None
    pos = content.index(quote)
    material = {
        "words": min(24000, max(600, len(quote))),
        "issue": {k: issue.get(k) for k in ("kind", "message", "quote", "evidence", "other", "paragraph")},
        "story_state": ledger.render(state, focus=quote, limit=3000),
        "context_before": content[max(0, pos - 200):pos],
        "context_after": content[pos + len(quote):pos + len(quote) + 200],
        "chapter": {"idx": ch["idx"], "title": ch["title"], "plan": ch["plan"][:400]},
    }
    prompt = _PATCH + "\n" + ledger.HARD_RULES
    def plain_norm(value):
        return re.sub(r"[\W_]+", "", value).casefold()

    for _ in range(3):
        try:
            text = _ask(meter, "repair", prompt, material)
        except (ValueError, TypeError, KeyError):
            return None
        if not text or text == quote:
            continue
        ratio = len(text) / max(1, len(quote))
        if ratio < 0.25 or ratio > 3.0:
            continue
        if len(quote) < 25 and len(text) > len(quote) * 2 + 20:
            continue
        if "\n" in text and "\n" not in quote and len(text) > len(quote) * 2 + 40:
            continue
        if quote in text or (plain_norm(quote) and plain_norm(quote) in plain_norm(text)):
            continue
        if any(bad in text for bad in ("。。", "。，", "，。", "；，", "：，")):
            continue
        next_char = content[pos + len(quote):pos + len(quote) + 1]
        if next_char and next_char not in "。！？，、；：”’」』）\n" and text.endswith(("。", "！", "？")):
            continue
        return content[:pos] + text + content[pos + len(quote):]
    return None


def revise(meter, plan, ch, words, state, issues, prev_end, prefix, force_rewrite=False):
    """返回修订后的正文文本；无法修订返回 None。后续轮次直接整章重写，避免逐句打补丁引入新矛盾。"""
    short = any(x.get("kind") in ("篇幅过短", "总字数") for x in issues)
    continuity_issues = [x for x in issues if x.get("kind") not in ("篇幅过短", "总字数")]
    if short and not continuity_issues:
        return expand(meter, plan, ch, words, state, prev_end, prefix)
    if not continuity_issues:
        return None
    problematic = [x for x in continuity_issues if x.get("kind") in ("正文重复", "正文高度相似", "重复桥段")]
    content = ch["content"]
    touched = False
    if force_rewrite or (short and continuity_issues):
        return rewrite(meter, plan, ch, words, state, prev_end, issues, prefix)
    if len(continuity_issues) <= 3 and not problematic:
        for issue in continuity_issues:
            quote = issue.get("quote") or ""
            if not quote or quote not in content:
                continue
            updated = patch(meter, {**ch, "content": content}, issue, state)
            if updated and updated != content:
                content = updated
                touched = True
    if touched:
        trial = {**ch, "content": content}
        if not _duplicate_local(plan, prefix, trial, ch["idx"]):
            # 如果同时篇幅过短，继续针对扩写处理
            if short:
                return expand(meter, plan, trial, words, state, prev_end, prefix) or content
            return content
    return rewrite(meter, plan, ch, words, state, prev_end, issues, prefix)

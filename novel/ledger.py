"""故事状态账本（novel.story_state/1）。

按章维护已发生事实的固定结构，供生成、扩写、审校与其他模块读取：

    {
      "schema": "novel.story_state/1",
      "book_id": str,
      "through_chapter": int,          # 已计入的最后一章章号（只含已定稿章节）
      "chapters": [                    # 按章索引，稳定有序
        {"chapter": int, "rev": int, "title": str, "summary": str,
         "events": [str], "progress": [str], "items": [str],
         "threads_opened": [str], "threads_updated": [str],
         "timeline": {...}, "do_not_repeat": [str]}
      ],
      "characters": {                  # 人物状态与知情
        "姓名": {"name": str, "state": str, "knowledge": [str],
                 "relationships": {"对方": "关系状态"}}},
      "relationships": [{"source": str, "target": str, "status": str,
                         "since_chapter": int, "quote": str}],
      "events": [{"id": str, "chapter": int, "summary": str,
                  "participants": [str], "done": bool, "quote": str}],
      "items": [{"id": str, "kind": "道具|线索", "name": str, "owner": str,
                 "location": str, "state": str, "known_by": [str],
                 "chapter": int, "quote": str}],
      "timeline": {"story_day": int, "date_label": str, "time_of_day": str,
                   "chapter": int, "quote": str, "relative_from_prev": str},
      "threads": [{"id": str, "name": str, "status": "open|resolved",
                   "opened_chapter": int, "last_chapter": int,
                   "detail": str, "known_by": [str], "quote": str,
                   "facts": [{"chapter": int, "who": str, "what": str,
                              "quote": str}]}],
      "forbidden": [{"id": str, "kind": "已完成进度|已用桥段|已演出场景",
                     "chapter": int, "summary": str, "quote": str}],
      "updated": str,
    }

公开接口（其他模块请只依赖这里）：
    load(c, book_id, through=None) -> dict     固定结构账本；只读取 status='final' 且章号<=through 的章节
    read_state(book_id, through=None) -> dict  读取持久化 JSON 快照（无快照时返回空账本）
    state_dir(book_id) -> Path                 快照目录；state.json 为最新，chapter-<n>.json 为按章快照
    render(state, focus="", limit=...) -> str  渲染成提示词文本
    normalize_delta(raw, content) -> dict     校验并规范化本章增量（引文必须逐字出现在正文）
    merge(state, delta, ...) -> dict          合并一章增量，返回新状态
    check_conflicts(prev_state, delta, ch) -> list[dict]  按账本检出四类冲突

数据库表（store.init 创建）：
    story_deltas(chapter_id PK, book_id, idx, rev, delta, updated)
    story_ledgers(book_id, idx, data, updated, PRIMARY KEY(book_id, idx))

冲突类型固定为："进度倒回"、"重复桥段"、"时间指代错乱"、"伏笔链断裂"。
"""

from __future__ import annotations

import copy
import json
import os
import re

from .store import dump, home, now

# 显式别名映射（归一化名 -> 归一化名）：除精确同名外唯一允许的同线索判定。
THREAD_ALIASES: dict[str, str] = {}


def thread_key(name):
    """伏笔名称归一化：去标点空白、忽略大小写（只做同键比较，不做子串匹配）。"""
    return re.sub(r"[\W_]+", "", str(name or "")).casefold()


def same_thread(a, b):
    """同一条线索：归一化后精确同名，或 THREAD_ALIASES 里显式登记的别名对。"""
    ka, kb = thread_key(a), thread_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    return THREAD_ALIASES.get(ka) == kb or THREAD_ALIASES.get(kb) == ka


SCHEMA = "novel.story_state/1"
TOP_KEYS = (
    "schema",
    "book_id",
    "through_chapter",
    "chapters",
    "characters",
    "relationships",
    "events",
    "items",
    "timeline",
    "threads",
    "forbidden",
    "updated",
)
CONFLICT_KINDS = ("进度倒回", "重复桥段", "时间指代错乱", "伏笔链断裂")

# 生成/扩写/修订共用的硬约束。审校按同一套规则检查。
HARD_RULES = (
    "【硬约束（违反即不合格）】\n"
    "1. 进度不可倒回：账本 characters / relationships / events 已写明的进度（已确认的关系、已完成的表白、演出、"
    "已发生的关键事件）在本章不得写成尚未发生、准备去做或仍不确定；已看过、听过、知道的事物不得写成第一次。\n"
    "2. 不重复桥段：forbidden 中列出的已完成进度与已用桥段不得重演，不得把前章场景、段落、动作或对白整段拼回本章；"
    "同一章内同一个道具动作、同一句关键动作描写不得重复出现。\n"
    "3. 时间指代规则：以账本 timeline.story_day 与 time_of_day 为唯一锚点计算相对时间。"
    "写「第二天/次日/翌日/隔天」表示 story_day+1；写「当天/同一天/当晚」表示 story_day 不变；"
    "写「N 天后」表示 story_day+N；不得把上一章已经发生过的场面重新写成将要发生，也不得无过渡倒回更早日期。\n"
    "4. 伏笔链规则：账本 threads 中每条未回收伏笔的细节、知情者与「谁在什么时候听见/看见什么」必须沿用；"
    "不得让不知道的人凭空知道，也不得让已经知道的人重新当作第一次听说或重新猜设定；本章新出现或推进的线索必须如实登记。\n"
)

EXTRACT_RULES = (
    "\n除 summary 与 changes 外，还必须返回 ledger 对象，记录本章新增或变化的结构化事实，供跨章状态账本使用：\n"
    '{"characters":[{"name":"人物名","state":"章末状态","knowledge":["本章新增知情"],'
    '"relationships":[{"with":"对方","status":"章末关系状态","quote":"正文原句"}]}],'
    '"events":[{"summary":"本章完成的重大事件","participants":["人物"],"done":true,"quote":"正文原句"}],'
    '"items":[{"kind":"道具","name":"名称","owner":"持有者","location":"位置","state":"状态",'
    '"known_by":["知情者"],"quote":"正文原句"}],'
    '"timeline":{"story_day":整数或null,"date_label":"日期/节日标签","time_of_day":"清晨/上午/下午/傍晚/夜里",'
    '"relative_from_prev":"相对上一章的时间指代，如 当天/第二天/三天后","quote":"体现时间的正文原句"},'
    '"threads_opened":[{"name":"线索名","detail":"谁在什么时候听见/看见/知道什么","known_by":["知情者"],"quote":"正文原句"}],'
    '"threads_updated":[{"name":"已有线索名","status":"open 或 resolved","detail":"新进展，谁在何时听见什么","known_by":["知情者"],"quote":"正文原句"}],'
    '"do_not_repeat":[{"kind":"已完成进度","summary":"以后不得重演/倒回的事实","quote":"正文原句"}]}\n'
    "只记录本章正文实际写出的事实，quote 必须逐字连续摘录正文，不能改写。人物关系、已完成事件、关键道具与线索、"
    "时间线、伏笔（含知情者）都要尽量登记；本章未变化的账本事实不要重复抄写；没有的字段返回空数组，timeline 可为空对象。"
    "previous_state 是截至上一章的账本，沿用其中的人物名、线索名和物品名，不要另起新名。"
    "伏笔只记作者刻意埋下、后文必须揭晓答案的悬念（秘密、未解身份、神秘物件）；人物关系、好感、"
    "心理活动与情绪变化、习惯、普通道具、日常细节、当场已交代清楚去向的小物件不算伏笔，"
    "应记为人物关系、人物或普通事件。拿不准时不要记伏笔。"
)

_CONFIRMED = (
    "已确认",
    "确认关系",
    "确定关系",
    "已表白",
    "表白成功",
    "已经表白",
    "在一起",
    "恋人",
    "情侣",
    "互相喜欢",
    "喜欢彼此",
    "心意已明",
)
_REGRESS = (
    re.compile(
        r"(?:还没|还没有|尚未|未曾|没来得及|来不及|未来得及|不敢|不敢去|不知道要不要).{0,12}"
        r"(?:表白|告白|说出心意|表明心意|说出口|在一起|确认关系|告诉她|告诉他|喜欢她|喜欢他)"
    ),
    re.compile(r"(?:打算|准备|计划|想找机会|想着要不要|犹豫要不要).{0,12}(?:表白|告白|表明心意|开口说喜欢)"),
)
_FIRST_TIME = re.compile(r"第一次|头一回|初次")
_SENT = re.compile(r"[^。！？!?\n]+[。！？!?]?")

# 进度断言必须有直接原句支撑：状态/摘要宣称表白、确认关系这类不可逆进度时，
# 引文要含当事人说出口的原句或明确的表白/确认动作；「本来想等期末再说」这类
# 未兑现的铺垫不算。缺少支撑的条目只作「待确认」，不作为进度倒回的硬证据。
_PROGRESS_CLAIM = ("表白", "告白", "确认关系", "在一起", "心意已明", "互相喜欢", "恋人", "情侣")
_DIRECT_STATEMENT = re.compile(
    r"(?:说|问|答|喊|叫|低声|轻声|开口|告诉|承认|表白|告白|回应|回答|写道|发来|消息)"
    r"[^。！？\n]{0,24}(?:喜欢|爱|在一起|心意)"
    r"|(?:我|你|他|她)(?:真的|一直|终于|其实|是)?(?:喜欢|爱)(?:你|她|他|我)"
    r"|(?:表白|告白)(?:了|成功|过|完)"
    r"|(?:做我|成为)(?:的)?(?:女朋友|男朋友|恋人|对象)"
)


def _unsupported(summary, quote):
    """进度断言缺少直接原句支撑时返回 True（只读判断，不改动入参）。"""
    if not summary or not any(key in summary for key in _PROGRESS_CLAIM):
        return False
    return not _DIRECT_STATEMENT.search(quote or "")


def _s(value, limit=2000):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _list(value):
    return value if isinstance(value, list) else []


def empty(book_id=""):
    return {
        "schema": SCHEMA,
        "book_id": book_id or "",
        "through_chapter": 0,
        "chapters": [],
        "characters": {},
        "relationships": [],
        "events": [],
        "items": [],
        "timeline": {},
        "threads": [],
        "forbidden": [],
        "updated": "",
    }


def empty_delta():
    return {
        "characters": [],
        "relationships": [],
        "events": [],
        "items": [],
        "timeline": {},
        "threads_opened": [],
        "threads_updated": [],
        "do_not_repeat": [],
    }


def _stamp():
    return now()


def issue(kind, message, chapter, quote="", other=0, evidence="", paragraph=0):
    return {
        "kind": kind,
        "message": message,
        "chapter": chapter,
        "paragraph": paragraph,
        "quote": quote,
        "other": other,
        "evidence": evidence,
    }


def paragraph_at(text, pos):
    """返回字符偏移 pos 所在的非空段落序号（从 1 起）。"""
    if pos < 0 or not text:
        return 0
    offset = 0
    para = 0
    for line in text.splitlines(keepends=True):
        if line.strip():
            para += 1
            if offset <= pos < offset + len(line):
                return para
        offset += len(line)
    return para or 1


def paragraph_of(text, quote):
    """返回 quote 在正文中首次所在的非空段落序号（从 1 起），找不到返回 0。"""
    if not quote or not text:
        return 0
    pos = text.find(quote)
    if pos < 0:
        return 0
    return paragraph_at(text, pos)


def _sentences(text):
    for match in _SENT.finditer(text):
        sentence = match.group(0).strip()
        if sentence:
            yield sentence


def _sentence_at(text, pos):
    for match in _SENT.finditer(text):
        if match.start() <= pos < match.end():
            return match.group(0).strip()
    for sentence in _sentences(text):
        if sentence:
            return sentence
    return text.strip()[:60]


def _quote_ok(quote, content):
    return not content or (bool(quote) and quote in content)


# ---------------------------------------------------------------- timeline

_CN = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_number(text):
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN.get(left, 1) if left else 1
        ones = _CN.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(text) == 1 and text in _CN:
        return _CN[text]
    return None


_TIME_MARKERS = (
    re.compile(r"(?:一周|一个星期|七天)(?:后|之后|以后)"),
    re.compile(r"(?:两周|两个星期|十四天)(?:后|之后|以后)"),
    re.compile(r"(?:(\d+|[一二两三四五六七八九十]+)(?:天|日))(?:后|之后|以后)"),
    re.compile(r"第二天|次日|翌日|隔天|转天"),
    re.compile(r"当天|同一天|这天|那一晚|当晚|这天晚上|这天傍晚|这一晚"),
    re.compile(r"昨天|昨日|前天"),
)


def _detect_relative(text, limit=260):
    """从章节开头识别相对上一章的时间指代，返回 (offset, marker, quote, forced)。

    forced=True 表示该指代有唯一确定偏移，可用于硬冲突检查。昨天/前天受上下文影响，
    仅记录不强制比较。
    """
    if not text:
        return None, "", "", False
    head = text[:limit]
    found = []
    for pattern in _TIME_MARKERS:
        for match in pattern.finditer(head):
            marker = match.group(0)
            before = head[max(0, match.start() - 10):match.start()]
            after = head[match.end():match.end() + 6]
            # 词边界：排除“校庆当天/演出当晚/开学第二天”这类复合名词；只认句首或标点/连接词后的相对指代
            if match.start() > 0:
                previous = head[match.start() - 1]
                boundary = "，。；：！？\n\r\t \"'“”‘’（）()《》—…,.;:!?可但而却"
                kept = any(
                    head[:match.start()].endswith(conn)
                    for conn in ("于是", "等到", "直到", "后来", "到了", "然后", "接着", "随后")
                )
                if previous not in boundary and not kept:
                    continue
            # “明天/准备/等到……第二天”是本章内部的未来指代，不是相对上一章
            if any(word in before for word in ("明天", "后天", "等到", "准备", "期待", "直到", "打算", "开学", "学期", "军训")):
                continue
            # “三天后就是校庆/第二天要考试”是计划或预告，不是章节起始时间
            if any(word in after for word in ("就是", "便是", "要", "将", "会", "有", "才", "是")):
                continue
            if marker.startswith("第") and match.start() > 80:
                continue
            offset, forced = None, True
            if marker.startswith("第二天") or marker in ("次日", "翌日", "隔天", "转天"):
                offset = 1
            elif marker.startswith(("一周后", "一周之后", "一周以后", "一个星期", "七天")):
                offset = 7
            elif "两周" in marker or "两个星期" in marker or "十四天" in marker:
                offset = 14
            elif any(x in marker for x in ("天后", "天之后", "天以后", "日后", "日之后", "日以后")):
                match_num = re.match(r"(\d+|[一二两三四五六七八九十]+)", marker)
                offset = _cn_number(match_num.group(1)) if match_num else None
            elif marker.startswith("第"):
                num = _cn_number(marker[1:-1])
                offset = max(1, num - 1) if num else None
            elif marker in ("昨天", "昨日"):
                offset, forced = 1, False
            elif marker == "前天":
                offset, forced = 2, False
            else:
                offset = 0
            if offset is not None:
                found.append((match.start(), offset, marker, forced))
    if not found:
        return None, "", "", False
    found.sort(key=lambda x: (x[0], -len(x[2])))
    pos, offset, marker, forced = found[0]
    quote = _sentence_at(head, pos)
    return offset, marker, quote, forced


def resolve_timeline(prev_timeline, raw, content, idx):
    prev = prev_timeline if isinstance(prev_timeline, dict) else {}
    prev_day = prev.get("story_day") if type(prev.get("story_day")) is int else None
    raw = raw if isinstance(raw, dict) else {}
    claimed = raw.get("story_day") if type(raw.get("story_day")) is int else None
    rel = _s(raw.get("relative_from_prev"), 120)
    offset, marker, quote, forced = _detect_relative(content)
    if offset is None and rel:
        r_offset, r_marker, r_quote, r_forced = _detect_relative(rel, len(rel) + 1)
        # 模型提取的相对指代必须有正文依据（标记词出现在正文中）才可采用
        if r_marker and r_marker in content:
            offset, marker, quote, forced = r_offset, r_marker, r_quote, r_forced
    if prev_day is None:
        day = max(1, claimed) if claimed and claimed > 0 else 1
    elif offset is not None:
        day = max(1, prev_day + offset)
    elif claimed is not None and claimed >= prev_day:
        day = claimed
    else:
        day = prev_day
    anchor = _s(raw.get("quote"), 300)
    if anchor and content and anchor not in content:
        anchor = ""
    return {
        "story_day": int(day),
        "date_label": _s(raw.get("date_label"), 120),
        "time_of_day": _s(raw.get("time_of_day"), 40),
        "chapter": idx,
        "quote": anchor or quote,
        "relative_from_prev": rel or marker,
        "day_offset": int(offset if offset is not None else (day - prev_day if prev_day is not None else 0)),
        "claimed_day": claimed,
        "forced_offset": bool(forced),
        "marker": marker,
    }


# ---------------------------------------------------------------- normalize

def normalize_delta(raw, content=""):
    """把模型返回的账本增量校验成固定结构；引文不在正文中的条目丢弃。"""
    delta = empty_delta()
    if not isinstance(raw, dict):
        return delta

    def q(value):
        value = _s(value, 500)
        return value if _quote_ok(value, content) else ""

    for item in _list(raw.get("characters")):
        if not isinstance(item, dict):
            continue
        name = _s(item.get("name"), 80)
        if not name:
            continue
        row = {
            "name": name,
            "state": _s(item.get("state"), 800),
            "knowledge": [_s(x, 500) for x in _list(item.get("knowledge")) if _s(x)],
            "relationships": [],
        }
        for rel in _list(item.get("relationships")):
            if not isinstance(rel, dict):
                continue
            other = _s(rel.get("with") or rel.get("target") or rel.get("name"), 80)
            status = _s(rel.get("status"), 400)
            quote = q(rel.get("quote"))
            if other and status and _quote_ok(quote, content):
                row["relationships"].append({"with": other, "status": status, "quote": quote})
        delta["characters"].append(row)
    for item in _list(raw.get("relationships")):
        if not isinstance(item, dict):
            continue
        source = _s(item.get("source") or item.get("from") or item.get("name"), 80)
        target = _s(item.get("target") or item.get("with") or item.get("to"), 80)
        status = _s(item.get("status"), 400)
        quote = q(item.get("quote"))
        if source and target and status and _quote_ok(quote, content):
            delta["relationships"].append({"source": source, "target": target, "status": status, "quote": quote})
    for char in delta["characters"]:
        for rel in char["relationships"]:
            delta["relationships"].append(
                {"source": char["name"], "target": rel["with"], "status": rel["status"], "quote": rel["quote"]}
            )

    for item in _list(raw.get("events")):
        if not isinstance(item, dict):
            continue
        summary = _s(item.get("summary") or item.get("text") or item.get("event"), 300)
        quote = q(item.get("quote"))
        if summary and _quote_ok(quote, content):
            delta["events"].append(
                {
                    "summary": summary,
                    "participants": [_s(x, 60) for x in _list(item.get("participants")) if _s(x)],
                    "done": bool(item.get("done", True)),
                    "quote": quote,
                }
            )
    for item in _list(raw.get("items")):
        if not isinstance(item, dict):
            continue
        name = _s(item.get("name"), 120)
        quote = q(item.get("quote"))
        if name and _quote_ok(quote, content):
            kind = _s(item.get("kind"), 20) or "道具"
            if kind not in ("道具", "线索"):
                kind = "线索" if "线索" in kind or "伏笔" in kind else "道具"
            delta["items"].append(
                {
                    "kind": kind,
                    "name": name,
                    "owner": _s(item.get("owner") or item.get("holder"), 80),
                    "location": _s(item.get("location"), 120),
                    "state": _s(item.get("state"), 400),
                    "known_by": [_s(x, 60) for x in _list(item.get("known_by") or item.get("known")) if _s(x)],
                    "quote": quote,
                }
            )
    tl = raw.get("timeline")
    if isinstance(tl, dict):
        cleaned = {}
        if type(tl.get("story_day")) is int:
            cleaned["story_day"] = tl["story_day"]
        for key in ("date_label", "time_of_day", "relative_from_prev"):
            value = _s(tl.get(key), 120)
            if value:
                cleaned[key] = value
        quote = q(tl.get("quote"))
        if quote:
            cleaned["quote"] = quote
        delta["timeline"] = cleaned

    def thread(item, opened):
        if not isinstance(item, dict):
            return
        name = _s(item.get("name"), 120)
        quote = q(item.get("quote"))
        detail = _s(item.get("detail") or item.get("what") or item.get("fact") or item.get("summary") or item.get("value"), 500)
        if not name or not _quote_ok(quote, content) or not (detail or quote):
            return
        status = _s(item.get("status"), 20).lower()
        resolved = status in ("resolved", "closed", "回收", "已回收", "关闭", "解决") or any(
            status.startswith(x) for x in ("回收", "已回收", "解决", "揭晓")
        )
        known = item.get("known_by") or item.get("known") or item.get("who")
        if isinstance(known, str):
            known = [known]
        row = {
            "name": name,
            "detail": detail or quote,
            "known_by": [_s(x, 60) for x in _list(known) if _s(x)],
            "quote": quote,
            "resolved": False if opened else resolved,
        }
        if opened:
            delta["threads_opened"].append(row)
        else:
            delta["threads_updated"].append(row)

    for item in _list(raw.get("threads_opened")):
        thread(item, True)
    for item in _list(raw.get("threads_updated")):
        thread(item, False)
    for item in _list(raw.get("threads")):
        if isinstance(item, dict):
            opened = item.get("opened", False) or not item.get("status")
            thread(item, opened)
    for item in _list(raw.get("do_not_repeat") or raw.get("forbidden")):
        if not isinstance(item, dict):
            if isinstance(item, str) and item.strip():
                item = {"summary": item}
            else:
                continue
        summary = _s(item.get("summary") or item.get("text"), 300)
        quote = q(item.get("quote"))
        if summary and _quote_ok(quote, content):
            kind = _s(item.get("kind"), 30) or "已用桥段"
            if kind not in ("已完成进度", "已用桥段", "已演出场景"):
                kind = "已完成进度" if any(k in summary for k in ("表白", "确认", "在一起", "演出", "结束")) else "已用桥段"
            delta["do_not_repeat"].append({"kind": kind, "summary": summary, "quote": quote})
    return delta


# ---------------------------------------------------------------- legacy mapping

_OPEN_PREFIX = ("埋下", "埋设", "铺垫")
_CLOSE_PREFIX = ("回收", "已回收", "揭晓", "解决", "已解决", "关闭")


def _thread_from_value(name, value, quote):
    value = _s(value, 500)
    opened = value.startswith(_OPEN_PREFIX)
    resolved = value.startswith(_CLOSE_PREFIX)
    return {
        "name": name,
        "detail": value or quote,
        "known_by": [],
        "quote": quote,
        "resolved": resolved and not opened,
    }


def delta_from_chapter(ch):
    """从章节既有 changes / review ledger / summary 构建兼容增量（旧数据回填）。"""
    delta = empty_delta()
    content = ch.get("content", "")

    def valid(quote):
        return isinstance(quote, str) and quote.strip() and (not content or quote in content)

    for item in _list(ch.get("changes")):
        if not isinstance(item, dict):
            continue
        kind = _s(item.get("kind"), 20)
        name = _s(item.get("name"), 120)
        field = _s(item.get("field"), 120)
        value = _s(item.get("value"), 800)
        quote = _s(item.get("quote"), 1000)
        if not name or not value or not valid(quote):
            continue
        if kind == "伏笔":
            row = _thread_from_value(name, value, quote)
            (delta["threads_opened"] if not row["resolved"] else delta["threads_updated"]).append(row)
        elif kind == "信息差":
            delta["characters"].append(
                {"name": name, "state": f"{field}: {value}", "knowledge": [f"{field}: {value}"], "relationships": []}
            )
            delta["items"].append(
                {
                    "kind": "线索",
                    "name": name[:120],
                    "owner": "",
                    "location": "",
                    "state": f"{field}: {value}",
                    "known_by": [],
                    "quote": quote,
                }
            )
        elif kind == "人物":
            if any(k in field for k in ("关系", "态度", "互动", "心意", "喜欢")):
                target = ""
                for other in ("陈屿", "林知夏"):
                    if other != name and other in value + field:
                        target = other
                        break
                if target:
                    delta["relationships"].append(
                        {"source": name, "target": target, "status": f"{field}: {value}", "quote": quote}
                    )
            delta["characters"].append(
                {"name": name, "state": f"{field}: {value}", "knowledge": [], "relationships": []}
            )
        elif kind in ("事件", "关键事件"):
            delta["events"].append({"summary": f"{field}: {value}" if field else value, "participants": [], "done": True, "quote": quote})
        elif kind in ("时间线", "时间"):
            if not delta["timeline"]:
                delta["timeline"] = {"date_label": value, "quote": quote}
        else:
            delta["items"].append(
                {
                    "kind": "道具" if any(k in kind + field for k in ("道具", "物品", "位置", "状态")) else "线索",
                    "name": name,
                    "owner": "",
                    "location": field if "位置" in field else "",
                    "state": f"{field}: {value}",
                    "known_by": [],
                    "quote": quote,
                }
            )
    ledger_obj = ch.get("ledger") or {}
    for event in _list(ledger_obj.get("events")):
        if not isinstance(event, dict):
            continue
        kind = _s(event.get("kind"), 30)
        name = _s(event.get("name"), 120)
        field = _s(event.get("field"), 120)
        value = _s(event.get("value"), 800)
        quote = _s(event.get("quote"), 1000)
        if not name or not value or not valid(quote):
            continue
        if kind == "伏笔" or "伏笔" in kind:
            row = _thread_from_value(name, value, quote)
            (delta["threads_opened"] if not row["resolved"] else delta["threads_updated"]).append(row)
        elif "时间" in kind:
            if not delta["timeline"]:
                delta["timeline"] = {"date_label": f"{name}: {value}" if name else value, "quote": quote}
        elif "事件" in kind or "因果" in kind:
            delta["events"].append({"summary": f"{name}: {value}", "participants": [], "done": True, "quote": quote})
        elif "道具" in kind or "物品" in kind or "线索" in kind:
            delta["items"].append(
                {"kind": "道具" if "道具" in kind or "物品" in kind else "线索", "name": name, "owner": "", "location": "", "state": value, "known_by": [], "quote": quote}
            )
        else:
            delta["characters"].append(
                {"name": name, "state": f"{field}: {value}" if field else value,
                 "knowledge": [value] if kind == "信息差" or "信息" in kind or "知情" in kind else [],
                 "relationships": []}
            )
    return delta


# ---------------------------------------------------------------- merge

def _apply(state, delta, chapter, rev=0, title="", summary="", updated="", content=""):
    delta = delta if isinstance(delta, dict) else empty_delta()
    state["through_chapter"] = max(state.get("through_chapter", 0), chapter)
    state["updated"] = updated or _stamp()
    chars = state["characters"]
    for item in delta.get("characters", []):
        name = item.get("name")
        if not name:
            continue
        row = chars.setdefault(name, {"name": name, "state": "", "knowledge": [], "relationships": {}})
        if item.get("state"):
            row["state"] = item["state"]
        for knowledge in item.get("knowledge", []):
            if knowledge and knowledge not in row["knowledge"]:
                row["knowledge"].append(knowledge)
                if len(row["knowledge"]) > 80:
                    del row["knowledge"][:-80]
        for rel in item.get("relationships", []):
            if rel.get("with") and rel.get("status"):
                row["relationships"][rel["with"]] = rel["status"]
    for rel in delta.get("relationships", []):
        source, target, status = rel.get("source"), rel.get("target"), rel.get("status")
        if not (source and target and status):
            continue
        chars.setdefault(source, {"name": source, "state": "", "knowledge": [], "relationships": {}})["relationships"][target] = status
        record = {
            "source": source,
            "target": target,
            "status": status,
            "since_chapter": chapter,
            "quote": rel.get("quote", ""),
            "unconfirmed": _is_confirmed(status) and not _DIRECT_STATEMENT.search(rel.get("quote", "") or ""),
        }
        for i, old in enumerate(state["relationships"]):
            if old.get("source") == source and old.get("target") == target:
                if old.get("status") == status:
                    record["since_chapter"] = old.get("since_chapter", chapter)
                state["relationships"][i] = record
                break
        else:
            state["relationships"].append(record)
    for item in delta.get("events", []):
        summary_text = item.get("summary")
        if not summary_text:
            continue
        if any(e.get("chapter") == chapter and e.get("summary") == summary_text for e in state["events"]):
            continue
        state["events"].append({
            "id": f"e{chapter}-{len(state['events']) + 1}",
            "chapter": chapter,
            "summary": summary_text,
            "participants": item.get("participants", []),
            "done": bool(item.get("done", True)),
            "quote": item.get("quote", ""),
            "unconfirmed": bool(item.get("done", True)) and _unsupported(summary_text, item.get("quote", "")),
        })
        if len(state["events"]) > 600:
            del state["events"][:-600]
    for item in delta.get("items", []):
        name = item.get("name")
        if not name:
            continue
        kind = item.get("kind", "道具")
        for old in state["items"]:
            if old.get("name") == name and old.get("kind") == kind:
                for key in ("owner", "location", "state"):
                    if item.get(key):
                        old[key] = item[key]
                known = set(old.get("known_by", []))
                known.update(item.get("known_by", []))
                old["known_by"] = sorted(known)
                old["chapter"] = chapter
                old["quote"] = item.get("quote", "") or old.get("quote", "")
                break
        else:
            state["items"].append({
                "id": f"i{chapter}-{len(state['items']) + 1}",
                "kind": kind,
                "name": name,
                "owner": item.get("owner", ""),
                "location": item.get("location", ""),
                "state": item.get("state", ""),
                "known_by": sorted(set(item.get("known_by", []))),
                "chapter": chapter,
                "quote": item.get("quote", ""),
            })
            if len(state["items"]) > 500:
                del state["items"][:-500]
    raw_tl = delta.get("timeline") or {}
    if raw_tl:
        resolved = resolve_timeline(state.get("timeline") or {}, raw_tl, content, chapter)
        resolved.pop("claimed_day", None)
        resolved.pop("forced_offset", None)
        resolved.pop("marker", None)
        if raw_tl.get("quote") and (not content or raw_tl["quote"] in content):
            resolved["quote"] = raw_tl["quote"]
        state["timeline"] = resolved
    threads = state["threads"]

    def apply_thread(item, opened):
        name = item.get("name")
        if not name:
            return
        detail = item.get("detail") or item.get("quote") or ""
        quote = item.get("quote", "")
        known = item.get("known_by") or []
        resolved = item.get("resolved", False)
        for thread in threads:
            if thread.get("name") == name or same_thread(thread.get("name"), name):
                thread["status"] = "resolved" if resolved and not opened else "open"
                thread["last_chapter"] = chapter
                if detail:
                    thread["detail"] = detail
                thread["known_by"] = sorted(set(thread.get("known_by", [])) | set(known))
                fact = {
                    "chapter": chapter,
                    "who": "、".join(known) if known else "",
                    "what": detail,
                    "quote": quote,
                }
                if fact not in thread["facts"]:
                    thread["facts"].append(fact)
                    if len(thread["facts"]) > 30:
                        del thread["facts"][:-30]
                if quote:
                    thread["quote"] = quote
                return
        threads.append({
            "id": f"t{chapter}-{len(threads) + 1}",
            "name": name,
            "status": "resolved" if resolved and not opened else "open",
            "opened_chapter": chapter,
            "last_chapter": chapter,
            "detail": detail,
            "known_by": sorted(set(known)),
            "quote": quote,
            "facts": [{"chapter": chapter, "who": "、".join(known) if known else "", "what": detail, "quote": quote}],
        })

    for item in delta.get("threads_opened", []):
        apply_thread(item, True)
    for item in delta.get("threads_updated", []):
        apply_thread(item, False)
    if len(threads) > 400:
        state["threads"] = threads[-400:]

    for item in delta.get("do_not_repeat", []):
        summary_text = item.get("summary")
        if not summary_text:
            continue
        if not any(f.get("summary") == summary_text for f in state["forbidden"]):
            state["forbidden"].append({
                "id": f"f{chapter}-{len(state['forbidden']) + 1}",
                "kind": item.get("kind", "已用桥段"),
                "chapter": chapter,
                "summary": summary_text,
                "quote": item.get("quote", ""),
                "unconfirmed": item.get("kind") == "已完成进度" and _unsupported(summary_text, item.get("quote", "")),
            })
            if len(state["forbidden"]) > 300:
                del state["forbidden"][:-300]

    entry = {
        "chapter": chapter,
        "rev": rev,
        "title": title,
        "summary": _s(summary, 400),
        "events": [e.get("summary", "") for e in delta.get("events", [])],
        "progress": [f"{r.get('source')}→{r.get('target')}={r.get('status')}" for r in delta.get("relationships", [])],
        "items": [i.get("name", "") for i in delta.get("items", [])],
        "threads_opened": [t.get("name", "") for t in delta.get("threads_opened", [])],
        "threads_updated": [t.get("name", "") for t in delta.get("threads_updated", [])],
        "timeline": {
            "story_day": (state.get("timeline") or {}).get("story_day"),
            "time_of_day": (state.get("timeline") or {}).get("time_of_day", ""),
            "relative_from_prev": (state.get("timeline") or {}).get("relative_from_prev", ""),
        }
        if delta.get("timeline")
        else {},
        "do_not_repeat": [f.get("summary", "") for f in delta.get("do_not_repeat", [])],
    }
    chapters = state["chapters"]
    for i, old in enumerate(chapters):
        if old.get("chapter") == chapter:
            chapters[i] = entry
            break
    else:
        chapters.append(entry)
        chapters.sort(key=lambda x: x.get("chapter", 0))
    return state


def merge(state, delta, *, chapter, rev=0, title="", summary="", updated="", content=""):
    result = copy.deepcopy(state if isinstance(state, dict) else empty())
    return _apply(result, delta, chapter, rev=rev, title=title, summary=summary, updated=updated, content=content)


# ---------------------------------------------------------------- storage

def state_dir(book_id):
    return home() / "ledgers" / str(book_id)


def state_path(book_id):
    return state_dir(book_id) / "state.json"


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def save_delta(c, ch, raw_delta=None):
    """保存某章某版本的规范化增量。raw_delta=None 时从既有 changes/summary 回填。"""
    delta = normalize_delta(raw_delta, ch.get("content", "")) if raw_delta is not None else delta_from_chapter(ch)
    c.execute(
        """INSERT INTO story_deltas(chapter_id,book_id,idx,rev,delta,updated)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(chapter_id) DO UPDATE SET
             book_id=excluded.book_id, idx=excluded.idx, rev=excluded.rev,
             delta=excluded.delta, updated=excluded.updated""",
        (ch["id"], ch["book_id"], ch["idx"], ch["rev"], dump(delta), now()),
    )
    return delta


def carry(c, chapter_id, old_rev, new_rev):
    c.execute(
        "UPDATE story_deltas SET rev=?,updated=? WHERE chapter_id=? AND rev=?",
        (new_rev, now(), chapter_id, old_rev),
    )


def get_delta(c, ch):
    """返回与当前章节版本匹配的增量；版本不匹配时回退到既有字段重建。"""
    row = c.execute("SELECT rev,delta FROM story_deltas WHERE chapter_id=?", (ch["id"],)).fetchone()
    if row and row["rev"] == ch["rev"]:
        try:
            return json.loads(row["delta"])
        except (ValueError, TypeError):
            pass
    return delta_from_chapter(ch)


def load(c, book_id, through=None, statuses=("final",)):
    """按章合并指定状态章节（默认只含已定稿），返回固定结构账本。"""
    state = empty(book_id)
    allowed = tuple(statuses) or ("final",)
    marks = ",".join("?" for _ in allowed)
    rows = c.execute(
        f"SELECT * FROM chapters WHERE book_id=? AND status IN ({marks}) ORDER BY idx",
        (book_id, *allowed),
    ).fetchall()
    for row in rows:
        ch = dict(row)
        if through is not None and ch["idx"] > through:
            break
        try:
            ch["changes"] = json.loads(ch["changes"] or "[]")
        except ValueError:
            ch["changes"] = []
        drow = c.execute("SELECT rev,delta FROM story_deltas WHERE chapter_id=?", (ch["id"],)).fetchone()
        delta = None
        if drow and drow["rev"] == ch["rev"]:
            try:
                delta = json.loads(drow["delta"])
            except ValueError:
                delta = None
        if delta is None:
            delta = delta_from_chapter(ch)
        _apply(state, delta, ch["idx"], rev=ch["rev"], title=ch["title"], summary=ch["summary"], content=ch["content"])
    return state


def persist(c, book_id, through=None):
    """写按章快照表与 JSON 文件，返回最新账本。"""
    state = load(c, book_id, through)
    idx = state.get("through_chapter", 0)
    if idx:
        directory = state_dir(book_id)
        _write_json(directory / f"chapter-{idx}.json", state)
        _write_json(directory / "state.json", state)
        c.execute(
            """INSERT INTO story_ledgers(book_id,idx,data,updated) VALUES(?,?,?,?)
               ON CONFLICT(book_id,idx) DO UPDATE SET data=excluded.data,updated=excluded.updated""",
            (book_id, idx, dump(state), state.get("updated") or now()),
        )
    return state


def absorb_events(c, ch, events):
    """把审校返回的 ledger.events 合并进该章增量（识别伏笔状态、时间线、事件）。"""
    if not events:
        return
    try:
        row = c.execute("SELECT rev,delta FROM story_deltas WHERE chapter_id=?", (ch["id"],)).fetchone()
        current = json.loads(row["delta"]) if row and row["rev"] == ch["rev"] else delta_from_chapter(ch)
    except (ValueError, TypeError):
        current = delta_from_chapter(ch)
    extra = delta_from_chapter({**ch, "changes": [], "ledger": {"events": events}})
    for key in ("events", "items", "do_not_repeat", "threads_opened", "threads_updated", "relationships"):
        for item in extra.get(key, []):
            if item not in current.get(key, []):
                current.setdefault(key, []).append(item)
    if extra.get("timeline") and not current.get("timeline"):
        current["timeline"] = extra["timeline"]
    for item in extra.get("characters", []):
        matches = [x for x in current.get("characters", []) if x.get("name") == item.get("name")]
        if matches:
            for knowledge in item.get("knowledge", []):
                if knowledge not in matches[0].setdefault("knowledge", []):
                    matches[0]["knowledge"].append(knowledge)
        else:
            current.setdefault("characters", []).append(item)
    c.execute(
        "UPDATE story_deltas SET delta=?,updated=? WHERE chapter_id=? AND rev=?",
        (dump(current), now(), ch["id"], ch["rev"]),
    )


def read_state(book_id, through=None):
    """读取最新 JSON 快照；指定 through 时优先从 chapter-<through>.json 读取，缺失返回空账本。"""
    if through is not None:
        path = state_dir(book_id) / f"chapter-{through}.json"
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                return empty(book_id)
    path = state_path(book_id)
    if path.is_file():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if through is not None and state.get("through_chapter", 0) > through:
                return empty(book_id)
            return state
        except ValueError:
            pass
    return empty(book_id)


# ---------------------------------------------------------------- render

def _is_confirmed(status):
    return bool(status) and any(key in status for key in _CONFIRMED)


def canonical_kind(kind, message=""):
    """把模型的近义分类归一到四类固定冲突名；其他类型保持原样。"""
    kind = _s(kind, 60)
    message = _s(message, 500) if isinstance(message, str) else ""
    if kind in CONFLICT_KINDS:
        return kind
    if any(key in kind for key in ("重复", "重演")):
        return "重复桥段"
    if any(key in kind for key in ("进度", "倒回", "回退", "状态倒退", "进度反转")):
        return "进度倒回"
    if any(key in kind for key in ("伏笔", "线索", "知情链")) and any(
        word in message + kind
        for word in ("第一次", "知情", "听见", "链", "来历", "重新", "遗忘", "登记", "重新猜", "明知")
    ):
        return "伏笔链断裂"
    if "时间" in kind and any(
        word in message + kind
        for word in ("第二天", "次日", "昨天", "当天", "当晚", "同一天", "倒回", "倒置", "顺序", "跨度", "演出前",
                     "明天", "时间线", "锚点", "天色", "入夜", "先后", "日期", "时光", "时段")
    ):
        return "时间指代错乱"
    if any(word in kind for word in ("关系", "人物状态", "进度")) and any(
        word in message for word in ("倒退", "倒回", "写回", "尚未", "还没", "准备去", "已是", "第一次", "已知")
    ):
        return "进度倒回"
    if any(word in message for word in ("第一次看见", "第一次听说", "第一次见", "第一次得知")) and any(
        word in message for word in ("已", "明明", "早已")
    ):
        return "进度倒回"
    return kind


def render(state, focus="", limit=4200):
    """把账本渲染成生成/审校提示词可直接注入的文本。

    每节按「新近/重要优先」排序：超出 limit 时先按权重把各节裁到预算，再从各节尾部
    （最旧、最不重要）继续裁。时间线锚点、受保护的新近条目与 focus 命中的伏笔不会被裁掉；
    引文不足以支撑的进度断言单独标为「待确认」，不与既成事实混在一起。
    """
    if not state or not state.get("through_chapter"):
        return ""
    focus = focus or ""
    head = [f"【故事状态账本 · 已发生事实（截至第{state['through_chapter']}章）】"]
    tl = state.get("timeline") or {}
    if tl.get("story_day"):
        line = f"当前故事日：第{tl['story_day']}天"
        if tl.get("date_label"):
            line += f"（{tl['date_label']}）"
        if tl.get("time_of_day"):
            line += f"，时段：{tl['time_of_day']}"
        if tl.get("relative_from_prev"):
            line += f"，相对上一章：{tl['relative_from_prev']}"
        head.append("一、时间线锚点：" + line)
        if tl.get("quote"):
            head.append(f"  依据：「{tl['quote'][:90]}」（第{tl.get('chapter', '')}章）")
    head.append("时间指代规则：以当前故事日为锚点；「第二天/次日/翌日/隔天」=故事日+1，「当天/同晚」=不变，「N天后」=+N；禁止无过渡倒回更早日期。")

    rels = state.get("relationships") or []
    confirmed = [r for r in rels if _is_confirmed(r.get("status", "")) and not r.get("unconfirmed")]
    pending = [r for r in rels if r.get("unconfirmed")]
    others = [r for r in rels if not _is_confirmed(r.get("status", "")) and not r.get("unconfirmed")]
    rel_rows = []
    for group, protect in ((confirmed, 4), (others, 2), (pending, 0)):
        for i, r in enumerate(reversed(group[-16:])):
            mark = "（待确认，引文不足以支撑）" if r.get("unconfirmed") else ""
            rel_rows.append(
                (
                    f"- {r['source']} → {r['target']}：{mark}{r['status']}（第{r.get('since_chapter')}章）「{(r.get('quote') or '')[:70]}」",
                    i < protect,
                )
            )
    char_rows = []
    for name, char in reversed(list((state.get("characters") or {}).items())[-8:]):
        if char.get("state"):
            char_rows.append((f"- {name}：{char['state'][:160]}", True))
        knowledge = char.get("knowledge") or []
        if knowledge:
            char_rows.append((f"  知情/看过：{'；'.join(k[:90] for k in knowledge[-4:])}", True))

    events = state.get("events") or []
    milestone = [
        e
        for e in events
        if not e.get("unconfirmed")
        and any(k in e.get("summary", "") for k in ("表白", "告白", "确认", "在一起", "演出", "结束", "完成"))
    ]
    doubtful = [e for e in events if e.get("unconfirmed")]
    recent = [e for e in events if e not in milestone and e not in doubtful]
    event_rows = [
        (f"- 第{e['chapter']}章：{e['summary']}（已完成）「{(e.get('quote') or '')[:50]}」", i < 4)
        for i, e in enumerate(reversed(milestone[-8:]))
    ]
    event_rows += [
        (f"- 第{e['chapter']}章：{e['summary']}（已完成）「{(e.get('quote') or '')[:50]}」", False)
        for e in reversed(recent[-10:])
    ]
    event_rows += [
        (f"- （待确认，引文不足以支撑）第{e['chapter']}章：{e['summary']}「{(e.get('quote') or '')[:50]}」", False)
        for e in reversed(doubtful[-6:])
    ]
    if not event_rows:
        event_rows = [("- （账本暂无结构化事件；以历章摘要与前章结尾为准，已发生的事不得重写为未发生）", True)]

    forbidden = state.get("forbidden") or []
    forbidden_rows = []
    for i, f in enumerate(reversed(forbidden[-16:])):
        mark = "（待确认）" if f.get("unconfirmed") else ""
        forbidden_rows.append(
            (f"- [{f.get('kind', '已用桥段')}] {mark}{f['summary']}（第{f.get('chapter')}章）", i < 4 and not f.get("unconfirmed"))
        )

    item_rows = []
    for i, item in enumerate(reversed((state.get("items") or [])[-14:])):
        bits = [f"{item.get('kind', '道具')}「{item['name']}」"]
        if item.get("owner"):
            bits.append(f"归属:{item['owner']}")
        if item.get("location"):
            bits.append(f"位置:{item['location']}")
        if item.get("state"):
            bits.append(f"状态:{item['state'][:90]}")
        if item.get("known_by"):
            bits.append("已知情:" + "、".join(item["known_by"]))
        item_rows.append(
            (f"- 第{item.get('chapter')}章 · " + "；".join(bits) + f" 「{(item.get('quote') or '')[:50]}」", i < 3)
        )

    threads = state.get("threads") or []
    open_threads = [t for t in threads if t.get("status") != "resolved"]
    resolved_threads = [t for t in threads if t.get("status") == "resolved"]
    open_threads.sort(key=lambda t: (0 if t.get("name", "") and t["name"] in focus else 1, -int(t.get("last_chapter", 0))))
    thread_rows = []
    for i, t in enumerate(open_threads):
        facts = t.get("facts") or []
        latest = facts[-1] if facts else {"chapter": t.get("opened_chapter"), "who": "", "what": t.get("detail", "")}
        line = f"- [{t.get('id')}] 「{t['name']}」（自第{t.get('opened_chapter')}章，未回收，最近第{t.get('last_chapter')}章）"
        if t.get("detail"):
            line += f"：{t['detail'][:130]}"
        if t.get("known_by"):
            line += f"｜已知情：{'、'.join(t['known_by'])}"
        if latest.get("what"):
            line += f"｜最近进展：第{latest.get('chapter')}章{(' ' + latest['who']) if latest.get('who') else ''}：{latest['what'][:120]}"
        hit = bool(t.get("name")) and t["name"] in focus
        thread_rows.append((line, hit or i < 6))
    if not thread_rows:
        thread_rows = [("- （暂无未回收伏笔）", True)]
    if resolved_threads:
        thread_rows.append(("已回收：" + "；".join(f"「{t['name']}」(第{t.get('last_chapter')}章)" for t in resolved_threads[-8:]), False))

    # (标题, 行, 权重, 最少保留行数)；行序为重要/新近优先，超预算从尾部裁。
    sections = [
        ("二、人物关系与知情状态（以下已是既成事实，禁止写回未发生/未确认）", rel_rows + char_rows, 22, 3),
        ("三、已完成的重大事件与进度（禁止倒回、禁止重演）", event_rows, 20, 2),
        ("四、禁止重复的桥段、动作与已完成进度（硬约束）", forbidden_rows, 14, 2),
        ("五、关键道具与线索（位置/归属/知情者）", item_rows, 12, 1),
        ("六、未回收伏笔与信息链（必须沿用，不得每章重新猜；谁在何时听见/看见什么以此为准）", thread_rows, 32, 3),
    ]
    overhead = sum(len(x) + 1 for x in head) + sum(len(title) + 1 for title, _, _, _ in sections)
    room = max(0, limit - overhead)
    weight = sum(w for _, _, w, _ in sections)
    kept = []
    for title, rows, w, minimum in sections:
        budget = room * w // weight
        size = count = 0
        for text, _ in rows:
            if count >= minimum and size + len(text) + 1 > budget:
                break
            size += len(text) + 1
            count += 1
        kept.append([title, rows[:count], len(rows) - count, minimum])

    def note(dropped):
        return f"（本节另有 {dropped} 条较早记录未列出）" if dropped else ""

    def total():
        return overhead + sum(len(t) + 1 for _, rows, _, _ in kept for t, _ in rows) + sum(
            len(note(dropped)) + 1 for _, _, dropped, _ in kept if dropped
        )

    while total() > limit:
        candidates = [k for k in kept if len(k[1]) > k[3] and k[1] and not k[1][-1][1]]
        if not candidates:
            candidates = [k for k in kept if len(k[1]) > 1 and k[1] and not k[1][-1][1]]
        if not candidates:
            break
        victim = max(candidates, key=lambda k: len(k[1]))
        victim[1].pop()
        victim[2] += 1

    out = list(head)
    for title, rows, dropped, _ in kept:
        out.append(title)
        out.extend(text for text, _ in rows)
        if dropped:
            out.append(note(dropped))
    text = "\n".join(out)
    if len(text) > limit:
        text = text[: max(100, limit - 20)] + "\n……（已截断）"
    return text


def check_conflicts(prev_state, delta, ch):
    """按账本检出确定性四类冲突：进度倒回/时间指代错乱/伏笔链断裂（重复桥段见 continuity.local）。"""
    issues = []
    idx = ch.get("idx", 0)
    content = ch.get("content", "") or ""
    delta = delta if isinstance(delta, dict) else empty_delta()
    prev_state = prev_state if isinstance(prev_state, dict) else empty()

    confirmed = [r for r in prev_state.get("relationships", []) if _is_confirmed(r.get("status", "")) and not r.get("unconfirmed")]
    progress = [f for f in prev_state.get("forbidden", []) if f.get("kind") == "已完成进度" and not f.get("unconfirmed")]
    milestones = [e for e in prev_state.get("events", []) if not e.get("unconfirmed") and any(k in e.get("summary", "") for k in ("表白", "告白", "确认", "在一起"))]
    if confirmed or progress or milestones:
        for pattern in _REGRESS:
            match = None
            for candidate in pattern.finditer(content):
                around = content[max(0, candidate.start() - 12):candidate.start()]
                if any(word in around for word in ("想起", "回忆", "回想", "当初", "以前", "当时", "那时", "之前", "曾经", "要是", "如果", "假如")):
                    continue
                match = candidate
                break
            if not match:
                continue
            quote = _sentence_at(content, match.start())
            other, evidence, why = 0, "", ""
            if confirmed:
                obj = confirmed[-1]
                other = obj.get("since_chapter", 0)
                evidence = obj.get("quote", "")
                why = f"{obj.get('source')}与{obj.get('target')}的关系已是「{obj.get('status')}」"
            elif milestones:
                obj = milestones[-1]
                other = obj.get("chapter", 0)
                evidence = obj.get("quote", "")
                why = f"第{other}章已完成「{obj.get('summary')}」"
            else:
                obj = progress[-1]
                other = obj.get("chapter", 0)
                evidence = obj.get("quote", "")
                why = f"第{other}章已登记进度「{obj.get('summary')}」"
            issues.append(
                issue(
                    "进度倒回",
                    f"已发生进度被写回未完成：{why}（第{other}章），但本章写成尚未完成/准备去做：{quote[:60]}",
                    idx,
                    quote,
                    other,
                    evidence,
                    paragraph_of(content, quote),
                )
            )
            break

    for item in prev_state.get("items", []):
        name = item.get("name", "")
        if not name or len(name) < 2:
            continue
        known = item.get("known_by") or []
        if not known:
            continue
        for para in re.split(r"\n+", content):
            if not para.strip() or name not in para or not _FIRST_TIME.search(para):
                continue
            if not any(person and person in para for person in known):
                continue
            sent = next((s for s in _sentences(para) if name in s and _FIRST_TIME.search(s)), para[:80])
            if any(word in sent.split("第一次")[0][-16:] for word in ("想起", "回忆", "回想", "记得")):
                continue
            issues.append(
                issue(
                    "进度倒回",
                    f"第{item.get('chapter')}章已登记「{name}」为{('、'.join(known))}已知/已见，本章却写成第一次见/听说：{sent[:60]}",
                    idx,
                    sent,
                    item.get("chapter", 0),
                    item.get("quote", ""),
                    paragraph_of(content, sent),
                )
            )
            break

    prev_tl = prev_state.get("timeline") or {}
    prev_day = prev_tl.get("story_day") if type(prev_tl.get("story_day")) is int else None
    raw_tl = delta.get("timeline") or {}
    if prev_day is not None:
        claimed = raw_tl.get("story_day") if type(raw_tl.get("story_day")) is int else None
        rel = _s(raw_tl.get("relative_from_prev"), 120)
        # 只采用正文中逐字出现的时间指代作为硬证据
        offset, marker, quote, forced = _detect_relative(content)
        if offset is not None and forced:
            expected = prev_day + offset
            if claimed is not None and claimed != expected:
                q = quote if quote and quote in content else (raw_tl.get("quote") if raw_tl.get("quote") in content else _sentence_at(content, 0))
                issues.append(
                    issue(
                        "时间指代错乱",
                        f"相对时间「{marker or rel or '相对指代'}」按账本应为第{expected}天（上一章为第{prev_day}天），本章时间线却记为第{claimed}天",
                        idx,
                        q,
                        prev_tl.get("chapter", 0),
                        prev_tl.get("quote") or f"第{prev_tl.get('chapter', 0)}章时间线：第{prev_day}天",
                        paragraph_of(content, q),
                    )
                )
            elif claimed is not None and claimed < prev_day and offset != 0:
                q = quote if quote and quote in content else _sentence_at(content, 0)
                issues.append(
                    issue(
                        "时间指代错乱",
                        f"本章故事日从第{prev_day}天倒回到第{claimed}天，与「{marker or rel}」矛盾",
                        idx,
                        q,
                        prev_tl.get("chapter", 0),
                        prev_tl.get("quote") or f"第{prev_tl.get('chapter', 0)}章时间线：第{prev_day}天",
                        paragraph_of(content, q),
                    )
                )
        elif claimed is not None and claimed < prev_day:
            q = raw_tl.get("quote") if raw_tl.get("quote") in content else _sentence_at(content, 0)
            issues.append(
                issue(
                    "时间指代错乱",
                    f"本章时间线记为第{claimed}天，早于上一章已发生的第{prev_day}天，无过渡倒回更早日期",
                    idx,
                    q,
                    prev_tl.get("chapter", 0),
                    prev_tl.get("quote") or f"第{prev_tl.get('chapter', 0)}章时间线：第{prev_day}天",
                    paragraph_of(content, q),
                )
            )

    for thread in prev_state.get("threads", []):
        if thread.get("status") == "resolved":
            continue
        name = thread.get("name", "")
        known = thread.get("known_by") or []
        if not name or len(name) < 2 or not known:
            continue
        for para in re.split(r"\n+", content):
            if not para.strip() or name not in para or not _FIRST_TIME.search(para):
                continue
            if not any(person and person in para for person in known):
                continue
            sent = next((s for s in _sentences(para) if name in s and _FIRST_TIME.search(s)), para[:80])
            if any(word in sent.split("第一次")[0][-16:] for word in ("想起", "回忆", "回想", "记得")):
                continue
            issues.append(
                issue(
                    "伏笔链断裂",
                    f"伏笔「{name}」自第{thread.get('opened_chapter')}章起登记{'、'.join(known)}已知情/听见，本章写成第一次得知/听说",
                    idx,
                    sent,
                    thread.get("last_chapter", thread.get("opened_chapter", 0)),
                    thread.get("quote", ""),
                    paragraph_of(content, sent),
                )
            )
            break
    return issues

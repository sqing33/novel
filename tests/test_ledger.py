"""故事状态账本与四类冲突规则的离线测试。"""

import json

from novel import ledger, repair, store
from novel.continuity import local, review


def make_state():
    state = ledger.empty("b1")
    d1 = ledger.normalize_delta(
        {
            "characters": [
                {
                    "name": "林知夏",
                    "state": "已与陈屿确认心意",
                    "knowledge": ["知道红绳来历"],
                    "relationships": [{"with": "陈屿", "status": "已确认恋人关系", "quote": "陈屿说，我喜欢你。两个人相视而笑，确定了关系。"}]
                }
            ],
            "events": [
                {"summary": "后台表白成功，两人确认关系", "participants": ["林知夏", "陈屿"], "done": True, "quote": "陈屿说，我喜欢你。两个人相视而笑，确定了关系。"}
            ],
            "items": [
                {"kind": "道具", "name": "红绳", "owner": "林知夏", "state": "系在手腕上", "known_by": ["林知夏"], "quote": "她把红绳系在手腕上。"}
            ],
            "timeline": {"story_day": 10, "date_label": "校庆次日", "time_of_day": "傍晚", "relative_from_prev": "第二天", "quote": "第二天傍晚，后台的灯还亮着。"},
            "threads_opened": [
                {"name": "红绳来历", "detail": "林知夏在排练室听见方萌提起红绳", "known_by": ["林知夏"], "quote": "她听见方萌说红绳是旧物。"}
            ],
            "do_not_repeat": [
                {"kind": "已完成进度", "summary": "后台表白已完成", "quote": "陈屿说，我喜欢你。两个人相视而笑，确定了关系。"}
            ],
        },
        "第二天傍晚，后台的灯还亮着。陈屿说，我喜欢你。两个人相视而笑，确定了关系。她把红绳系在手腕上。她听见方萌说红绳是旧物。",
    )
    return ledger.merge(state, d1, chapter=10, rev=1, title="第十章", summary="表白", content="第二天傍晚，后台的灯还亮着。陈屿说，我喜欢你。两个人相视而笑，确定了关系。她把红绳系在手腕上。她听见方萌说红绳是旧物。")


def test_progress_without_direct_quote_is_not_hard_evidence():
    """把「想说还没说」概括成「已表白」的账本条目只能作待确认，不触发进度倒回。"""
    content = "他停了停，说本来想等期末再说，但好像等不及了。"
    delta = ledger.normalize_delta(
        {
            "relationships": [{"source": "陈屿", "target": "林知夏", "status": "已表白", "quote": content}],
            "events": [{"summary": "陈屿已当面向林知夏表白", "done": True, "quote": content}],
            "do_not_repeat": [{"kind": "已完成进度", "summary": "表白已完成", "quote": content}],
        },
        content,
    )
    state = ledger.merge(ledger.empty("b"), delta, chapter=333, content=content)
    assert state["relationships"][0]["unconfirmed"]
    assert state["events"][0]["unconfirmed"]
    assert state["forbidden"][0]["unconfirmed"]
    assert ledger.check_conflicts(state, ledger.empty_delta(), {"idx": 390, "content": "陈屿说，我喜欢你。"}) == []
    assert "待确认" in ledger.render(state)

    direct = "陈屿说，我喜欢你。"
    proven = ledger.merge(
        ledger.empty("b"),
        ledger.normalize_delta(
            {"relationships": [{"source": "陈屿", "target": "林知夏", "status": "已表白", "quote": direct}]},
            direct,
        ),
        chapter=390,
        content=direct,
    )
    assert not proven["relationships"][0]["unconfirmed"]
    issues = ledger.check_conflicts(proven, ledger.empty_delta(), {"idx": 391, "content": "林知夏想，陈屿还没表白。"})
    assert [x["kind"] for x in issues] == ["进度倒回"]


def test_render_keeps_recent_and_focus_threads_within_limit():
    state = ledger.empty("b")
    for i in range(1, 61):
        body = f"第{i}章埋下线索{i:02d}。第{i}章发生事件{i:02d}。"
        state = ledger.merge(
            state,
            ledger.normalize_delta(
                {
                    "threads_opened": [
                        {"name": f"线索{i:02d}", "detail": "谁在何时听见什么" * 6, "known_by": ["甲"], "quote": f"第{i}章埋下线索{i:02d}"}
                    ],
                    "events": [{"summary": f"事件{i:02d}", "done": True, "quote": f"第{i}章发生事件{i:02d}"}],
                },
                body,
            ),
            chapter=i,
            content=body,
        )
    text = ledger.render(state, focus="线索05", limit=3000)
    assert len(text) <= 3000
    # 章纲点名的旧伏笔与最近几章必须留下，最旧的记录先被裁掉。
    assert "线索05" in text and "线索60" in text and "线索59" in text
    assert "线索01" not in text and "未列出" in text


def test_ledger_structure_render_and_invalid_quotes():
    state = make_state()
    assert state["schema"] == "novel.story_state/1"
    assert state["through_chapter"] == 10
    assert state["timeline"]["story_day"] == 10
    assert state["relationships"][0]["status"] == "已确认恋人关系"
    assert state["threads"][0]["name"] == "红绳来历"
    assert state["threads"][0]["known_by"] == ["林知夏"]
    assert state["items"][0]["known_by"] == ["林知夏"]
    assert state["forbidden"][0]["kind"] == "已完成进度"
    text = ledger.render(state, focus="红绳")
    for heading in ("时间线锚点", "人物关系", "已完成的重大事件", "禁止重复", "关键道具", "未回收伏笔"):
        assert heading in text
    assert "红绳来历" in text
    # 引文不在正文中的增量条目被丢弃
    bad = ledger.normalize_delta(
        {"events": [{"summary": "编造事件", "quote": "正文没有这句"}]}, "正文只有这一句。"
    )
    assert bad["events"] == []
    assert all(key in state for key in ledger.TOP_KEYS)


def test_detects_progress_reversal_and_first_time():
    state = make_state()
    ch = {
        "idx": 11,
        "content": "夜里，林知夏想，陈屿还没表白，她打算明天鼓起勇气让他说清楚。\n林知夏第一次看见红绳，觉得很好看。",
    }
    issues = ledger.check_conflicts(state, ledger.empty_delta(), ch)
    kinds = [x["kind"] for x in issues]
    assert kinds.count("进度倒回") >= 1
    assert any(x["paragraph"] == 1 and "还没表白" in x["quote"] for x in issues)
    assert any(x["paragraph"] == 2 and "红绳" in x["quote"] for x in issues)
    assert all(x["other"] == 10 for x in issues)


def test_detects_time_reference_conflict():
    state = make_state()
    content = "第二天一早，林知夏走进教室，把书放在桌上。"
    delta = ledger.normalize_delta(
        {"timeline": {"story_day": 10, "relative_from_prev": "第二天", "quote": "第二天一早，林知夏走进教室"}},
        content,
    )
    issues = ledger.check_conflicts(state, delta, {"idx": 11, "content": content})
    time_issues = [x for x in issues if x["kind"] == "时间指代错乱"]
    assert time_issues and time_issues[0]["paragraph"] == 1
    assert "第11天" in time_issues[0]["message"]
    good = ledger.normalize_delta(
        {"timeline": {"story_day": 11, "relative_from_prev": "第二天", "quote": "第二天一早，林知夏走进教室"}},
        content,
    )
    assert not [
        x for x in ledger.check_conflicts(state, good, {"idx": 11, "content": content}) if x["kind"] == "时间指代错乱"
    ]


def test_detects_thread_chain_break():
    state = make_state()
    ch = {"idx": 11, "content": "课间，林知夏第一次听说红绳来历，愣住了。"}
    issues = ledger.check_conflicts(state, ledger.empty_delta(), ch)
    thread_issues = [x for x in issues if x["kind"] == "伏笔链断裂"]
    assert thread_issues and thread_issues[0]["paragraph"] == 1
    assert thread_issues[0]["other"] == 10


def test_local_detects_repeated_bridge_and_paragraph():
    plan = {"volumes": [{"outline": "", "arcs": [{"outline": "", "chapters": [{"title": "1", "plan": "x", "words": 30} for _ in range(3)]}]}]}
    copied = "雨停在走廊尽头，林知夏把红绳缠在手腕上，转身看向空荡荡的操场。"
    rows = [
        {"idx": 1, "content": copied + "\n她走了。"},
        {"idx": 2, "content": "夜色很深。\n" + copied},
        {"idx": 3, "content": "清晨的风吹过窗台。\n她把伞收好。\n她把伞收好。"},
    ]
    rows[2]["content"] = "清晨的风吹过窗台。\n她把红色的雨伞慢慢收好放进书包里。\n她把红色的雨伞慢慢收好放进书包里。"
    issues = local(plan, rows, True)
    dup = [x for x in issues if x["kind"] == "重复桥段"]
    assert any(x["chapter"] == 2 and x["other"] == 1 and x["paragraph"] == 2 for x in dup)
    assert any(x["chapter"] == 3 and x["other"] == 3 and x["paragraph"] == 3 for x in dup)


def test_review_passes_ledger_state_and_locates_paragraph(monkeypatch):
    state = make_state()
    source = "无人知道来历。"
    body = "第一段无关的话。\n陈屿还没表白，林知夏等着他说出口。"
    rows = [
        {"idx": 10, "content": "两个人相视而笑，确定了关系。", "summary": "", "changes": []}
    ]
    plan = {
        "facts": [{"kind": "人物关系", "text": "未知", "quote": source}],
        "synopsis": "x",
        "ending": "y",
        "volumes": [{"outline": "", "arcs": [{"outline": "", "chapters": [{"title": str(i), "plan": "x", "words": 100} for i in range(1, 12)]}]}],
    }
    current = {"idx": 11, "content": body, "summary": "", "changes": []}
    seen = {}

    def ask(stage, instruction, material):
        seen["instructions"] = instruction
        seen["story_state"] = material["story_state"]
        return {
            "issues": [
                {
                    "kind": "进度倒回",
                    "message": "已确认关系后仍写还没表白",
                    "chapter": 11,
                    "quote": "陈屿还没表白",
                    "other": 10,
                    "evidence": "确定了关系",
                }
            ],
            "ledger": {"events": []},
        }

    issues, data = review(source, plan, rows + [current], ask, state=state)
    assert "进度倒回" in seen["instructions"] and "伏笔链断裂" in seen["instructions"]
    assert "已确认恋人关系" in seen["story_state"] and "红绳来历" in seen["story_state"]
    assert issues[0]["paragraph"] == 2 and issues[0]["other"] == 10
    assert data == {"events": []}


def test_timeline_and_merge_across_chapters():
    state = ledger.empty("b")
    c1 = "开学第一天，教室里很安静。"
    d1 = ledger.normalize_delta(
        {"timeline": {"story_day": 1, "time_of_day": "上午", "quote": "开学第一天"}}, c1
    )
    state = ledger.merge(state, d1, chapter=1, title="一", summary="开学", content=c1)
    assert state["timeline"]["story_day"] == 1
    c2 = "三天后，林知夏再次走进教室。"
    d2 = ledger.normalize_delta({"timeline": {"story_day": 99, "relative_from_prev": "三天后", "quote": "三天后"}}, c2)
    state = ledger.merge(state, d2, chapter=2, title="二", summary="", content=c2)
    assert state["timeline"]["story_day"] == 4
    assert [x["chapter"] for x in state["chapters"]] == [1, 2]


def test_persistence_tables_and_files(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    with store.db() as c:
        book = store.insert(c, "books", {"title": "测试书"})
        store.insert(
            c,
            "chapters",
            {
                "book_id": book["id"],
                "idx": 1,
                "title": "第一章",
                "content": "她在排练室第一次听见红绳的来历。",
                "summary": "听见红绳",
                "changes": store.dump(
                    [
                        {"kind": "伏笔", "name": "红绳", "field": "状态", "value": "埋下", "quote": "红绳的来历"},
                    ]
                ),
                "status": "final",
                "rev": 1,
            },
        )
        store.touch(c, book["id"])
    with store.db() as c:
        state = ledger.persist(c, book["id"])
        assert state["through_chapter"] == 1
        assert state["threads"][0]["name"] == "红绳"
        row = c.execute("SELECT data FROM story_ledgers WHERE book_id=?", (book["id"],)).fetchone()
        assert json.loads(row[0])["through_chapter"] == 1
    assert ledger.state_path(book["id"]).is_file()
    loaded = ledger.read_state(book["id"])
    assert loaded["schema"] == ledger.SCHEMA and loaded["threads"][0]["name"] == "红绳"


def test_repair_expands_within_chapter_and_patches_quote():
    calls = []

    def meter(stage, prompt, material, plain=False):
        calls.append((stage, material))
        if stage == "expand":
            return material["chapter"]["content"] + "她低头把书页压平，又补了一句：明天见。" * 12
        return "陈屿已经表白过了，她只是笑着点头。"

    ch = {
        "idx": 2,
        "title": "第二章",
        "plan": "延续",
        "content": "林知夏坐在座位上。" + "窗外很安静。" * 80,
    }
    state = make_state()
    plan = {"volumes": [{"outline": "", "arcs": [{"outline": "", "chapters": [{"title": "1", "plan": "x", "words": 300}, {"title": "2", "plan": "x", "words": 300}]}]}]}
    repair.revise(
        meter,
        plan,
        {**ch, "content": "短的正文。" + "窗外很安静。" * 1},
        100,
        state,
        [{"kind": "篇幅过短", "message": "太短", "quote": "短的正文。", "chapter": 2, "paragraph": 1, "other": 0, "evidence": ""}],
        "",
        [{**ch, "content": "短的正文。窗外很安静。"}, {"idx": 1, "content": "第一章。"}],
    )
    # 生成结果长度不足目标区间时会被拒绝重试，最终 None；这里只验证确实只调用扩写且不注入旧场景内容
    assert all(stage == "expand" for stage, _ in calls)
    assert "故事状态账本" in calls[0][1]["story_state"]
    patched = repair.revise(
        lambda stage, prompt, material, plain=False: "陈屿已经表白过了，她只是笑着点头。",
        plan,
        {**ch, "content": "第一段。\n陈屿还没表白，她等着。"},
        100,
        state,
        [{"kind": "进度倒回", "message": "进度倒回", "quote": "陈屿还没表白，她等着。", "chapter": 2, "paragraph": 2, "other": 1, "evidence": "确定了关系"}],
        "",
        [{**ch, "content": "第一段。\n陈屿还没表白，她等着。"}, {"idx": 1, "content": "第一章。"}],
    )
    assert patched == "第一段。\n陈屿已经表白过了，她只是笑着点头。"


def test_review_retries_malformed_response_then_succeeds():
    plan = {
        "facts": [{"kind": "人物关系", "text": "未知", "quote": "无人知道。"}],
        "synopsis": "x",
        "ending": "y",
        "volumes": [{"outline": "", "arcs": [{"outline": "", "chapters": [{"title": "1", "plan": "x", "words": 100}]}]}],
    }
    calls = []

    def ask(stage, instruction, material):
        calls.append(instruction)
        if len(calls) == 1:
            return {"issues": [{"kind": "进度倒回", "message": "假引文", "chapter": 1, "quote": "正文里没有", "other": 0, "evidence": "无人知道。"}],
                    "ledger": {"events": []}}
        return {"issues": [], "ledger": {"events": []}}

    rows = [{"idx": 1, "content": "雨过天晴。", "summary": "", "changes": []}]
    assert review("无人知道。", plan, rows, ask) == ([], {"events": []})
    assert len(calls) == 2 and "未通过程序校验" in calls[1]


def test_review_ignores_self_negating_non_issue():
    plan = {
        "facts": [{"kind": "人物关系", "text": "未知", "quote": "无人知道。"}],
        "synopsis": "x",
        "ending": "y",
        "volumes": [{"outline": "", "arcs": [{"outline": "", "chapters": [{"title": "1", "plan": "x", "words": 100}]}]}],
    }
    rows = [{"idx": 1, "content": "雨过天晴。", "summary": "", "changes": []}]
    answer = {"issues": [{"kind": "时间指代错乱", "message": "未发现指代错乱，属正常过渡。", "chapter": 1,
                          "quote": "雨过天晴", "other": 0, "evidence": "无人知道。"}], "ledger": {"events": []}}
    assert review("无人知道。", plan, rows, lambda *_: answer) == ([], {"events": []})

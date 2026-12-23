"""合成材料，不调用网络或本地原稿。"""

import json

import pytest

from novel.continuity import _INSTRUCTION, _open_threads, local, review


def plan(count, words=10):
    chapters = [{"title": str(i), "plan": "寻信", "words": words} for i in range(count)]
    return {
        "facts": [{"kind": "人物关系", "text": "来历未知", "quote": "无人知道来历。"}],
        "synopsis": "寻信",
        "ending": "投递",
        "volumes": [
            {"outline": "旅程", "arcs": [{"outline": "远行", "chapters": chapters}]}
        ],
    }


def chapter(i, text, *changes):
    return {"idx": i, "content": text, "summary": "", "changes": list(changes)}


def thread(value, quote):
    return {
        "kind": "伏笔",
        "name": "蓝信",
        "field": "状态",
        "value": value,
        "quote": quote,
    }


def test_local_gaps_duplicates_and_short_chapter():
    rows = [
        chapter(1, "日暮时分，灯火初上。"),
        chapter(1, "重号"),
        chapter(3, "风  起"),
    ]
    issues = local(plan(4), rows, final=False)
    assert [(row["kind"], row["chapter"]) for row in issues] == [
        ("章序", 1),
        ("缺章", 2),
        ("篇幅过短", 3),
    ]
    assert all(
        set(row) == {"kind", "message", "chapter", "paragraph", "quote", "other", "evidence"}
        for row in issues
    )
    assert [
        row["chapter"] for row in local(plan(4), rows, True) if row["kind"] == "缺章"
    ] == [2, 4]


def test_local_repetition_and_revision():
    body = "".join(f"第{i}座桥旁开满了新鲜的蓝色小花。" for i in range(40))
    rows = [
        chapter(1, body),
        chapter(2, "灯光照亮街上的水洼。"),
        chapter(3, body.replace("。", "！")),
    ]
    (issue,) = local(plan(3), rows, False)
    assert (issue["kind"], issue["chapter"], issue["other"]) == ("正文重复", 3, 1)
    rows[-1]["content"] = "拂晓，雨停了。" + body[20:]
    (issue,) = local(plan(3), rows, True)
    assert issue["kind"] == "正文高度相似"
    assert issue["quote"] in rows[-1]["content"] and issue["evidence"] in body
    rows[-1]["content"] = "一队人马越过山脊。"
    assert not local(plan(3), rows, True)


def test_open_thread_requires_real_quote_and_only_blocks_ending():
    rows = [
        chapter(1, "她把蓝信藏好。", thread("埋下", "蓝信藏好")),
        chapter(2, "他读完了蓝信。"),
    ]
    rows[1]["ledger"] = {"events": [thread("回收", "虚假证据")]}
    assert not local(plan(2), rows, False)
    (issue,) = local(plan(2), rows, True)
    assert (issue["kind"], issue["chapter"], issue["quote"]) == (
        "伏笔未回收",
        1,
        "蓝信藏好",
    )
    rows[1]["ledger"] = {"events": [thread("回收", "读完了蓝信")]}
    assert not local(plan(2), rows, True)


def test_review_recalls_distant_evidence_and_rechecks_only_current_revision():
    source = "无人知道来历。"
    old = "信封上的字是蓝色的。"
    first = chapter(1, "雨" * 4000 + old + "夜" * 4000)
    first["ledger"] = {"events": [thread("埋下", old)]}
    rows = [
        first,
        *(chapter(i, "无关往事" * 600) for i in range(2, 400)),
        chapter(400, "蓝信从来没有字。"),
    ]
    issue = {
        "kind": "事实",
        "message": "字迹冲突",
        "chapter": 400,
        "paragraph": 1,
        "quote": "蓝信从来没有字。",
        "other": 1,
        "evidence": old,
    }
    calls = []

    def ask(stage, instruction, material):
        calls.append(stage)
        assert stage == "review" and "未知" in instruction
        assert material["final"] and material["plan"]["facts"][0]["quote"] == source
        assert len(json.dumps(material, ensure_ascii=False)) < 30000
        assert any(row.get("quote") == old for row in material["history"])
        if len(calls) == 1:
            return {"lookup": [0, 400, 401, 1]}
        if len(calls) == 2:
            (original,) = material["originals"]
            assert original["idx"] == 1 and old in original["content"]
            return {"issues": [{**issue, "extra": True}], "ledger": {"events": []}}
        assert "从来没有字" not in json.dumps(material, ensure_ascii=False)
        return {"issues": [], "ledger": {"events": [thread("回收", "蓝信上有字")]}}

    assert review(source, plan(400), rows, ask) == ([issue], {"events": []})
    rows[-1].update(
        content="蓝信上有字。", ledger={"events": [thread("埋下", "从来没有字")]}
    )
    assert review(source, plan(400), rows, ask) == (
        [],
        {"events": [thread("回收", "蓝信上有字")]},
    )
    assert len(calls) == 3


@pytest.mark.parametrize(
    "bad", [{"chapter": 0}, {"quote": "伪造"}, {"other": 2}, {"evidence": "另一个人"}]
)
def test_review_verifies_both_sides_against_real_text(bad):
    issue = {
        "kind": "原作事实",
        "message": "不应断定来历",
        "chapter": 1,
        "paragraph": 1,
        "quote": "众人都知道",
        "other": 0,
        "evidence": "无人知道来历。",
    }
    rows = [chapter(1, "众人都知道他的来历。")]
    assert review("无人知道来历。", plan(1), rows, lambda *_: {"issues": [issue]})[
        0
    ] == [issue]
    with pytest.raises(ValueError, match="引文"):
        review(
            "无人知道来历。", plan(1), rows, lambda *_: {"issues": [{**issue, **bad}]}
        )


def test_review_rejects_bad_json_shape_and_unsupported_events():
    for response in (
        {},
        {"issues": "无"},
        {"issues": [], "ledger": {"events": [thread("回收", "杜撰")]}},
    ):
        with pytest.raises(ValueError, match="审校"):
            review("", plan(1), [chapter(1, "雨过天晴。")], lambda *_, r=response: r)


def test_middle_of_long_source_and_bounded_earlier_events():
    source = "朝" * 9000 + "无人知道来历。" + "暮" * 9000
    event = thread("埋下", "蓝信")
    body = "蓝信" + "星" * 5500

    def ask(stage, instruction, material):
        assert "无人知道来历。" in material["source_context"]
        if not material["chapter"]["offset"]:
            return {"issues": [], "ledger": {"events": [event]}}
        assert material["earlier_in_chapter"] == [event]
        return {"issues": []}

    assert review(source, plan(1), [chapter(1, body)], ask) == ([], {"events": [event]})


def test_long_chapter_segments_overlap_without_duplicate_events():
    text = "夜" * 4800 + "蓝信来了" + "星" * 5500
    event = thread("埋下", "蓝信来了")
    pieces = []

    def ask(stage, instruction, material):
        part = material["chapter"]["content"]
        pieces.append(part)
        return {
            "issues": [],
            "ledger": {"events": [event] if event["quote"] in part else []},
        }

    assert review("", plan(1), [chapter(1, text)], ask) == ([], {"events": [event]})
    assert pieces[0] + "".join(part[300:] for part in pieces[1:]) == text


def test_open_thread_only_opens_from_structured_changes_not_ledger_events():
    ledger_only = chapter(1, "她把蓝信藏好。")
    ledger_only["ledger"] = {"events": [thread("埋下", "蓝信藏好")]}
    assert _open_threads([ledger_only]) == {}
    ch = chapter(1, "她把蓝信藏好。", thread("埋下", "蓝信藏好"))
    assert "蓝信" in _open_threads([ch])
    # 审校台账仍可提供回收证据
    after = chapter(2, "她读完把信收了。")
    after["ledger"] = {"events": [thread("回收", "她读完把信收了")]}
    assert _open_threads([ch, after]) == {}


def test_open_thread_ignores_status_restatement_values():
    # 「未回收/待回收」是对既有伏笔的状态复述，不是新开启，不应阻断完结终检。
    for value in ("未回收；仍藏在心里", "未回收：细节待确认", "待回收：稍后揭晓"):
        restated = chapter(1, "她把蓝信藏好。", thread(value, "蓝信藏好"))
        assert _open_threads([restated]) == {}
        assert not [
            row
            for row in local(plan(2), [restated, chapter(2, "他读完了蓝信。")], True)
            if row["kind"] == "伏笔未回收"
        ]


def test_instruction_tightens_foreshadow_definition():
    from novel import ledger as ledger_mod

    assert "人物性格习惯与当前行为的差异" in _INSTRUCTION
    assert "不同人物各自持有的同类物件之间的状态差异" in _INSTRUCTION
    assert "只有作者刻意埋下" in _INSTRUCTION
    assert "伏笔只记作者刻意埋下" in ledger_mod.EXTRACT_RULES

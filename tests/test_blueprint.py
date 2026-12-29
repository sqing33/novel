"""仅用合成文本及内存回调测试规划，不连接模型。"""

import json

import pytest

from novel import blueprint as bp

SOURCE = "小安与老周同船。清晨小安还了伞。日落，船靠岸。"


def skeleton(*counts):
    plan = json.loads(bp.BLUEPRINT_JSON)
    for fact, quote in zip(
        plan["facts"],
        ["小安与老周同船", "还了伞", "清晨", "日落，船靠岸。"],
        strict=True,
    ):
        fact["quote"] = quote
    plan["ending"] = "日落，船靠岸。"
    plan["volumes"] = [
        {
            "title": f"卷{i}",
            "outline": f"卷纲{i}",
            "arcs": [{"title": f"弧{i}", "outline": f"弧纲{i}", "count": count}],
        }
        for i, count in enumerate(counts, 1)
    ]
    return plan


def outline(data):
    return {
        "chapters": [
            {"title": f"章{i}", "plan": f"场景{i}", "words": 99}
            for i in range(data["start"], data["start"] + data["count"])
        ]
    }


def chapters(plan):
    return [c for v in plan["volumes"] for a in v["arcs"] for c in a["chapters"]]


@pytest.mark.parametrize("target", [1200, 2400])
def test_cross_volume(target):
    calls, saved = [], []

    def ask(stage, instruction, data):
        calls.append(data)
        assert "扩写不续写" in instruction and "未知关系" in instruction
        if stage == "blueprint":
            assert bp.BLUEPRINT_JSON in instruction
            assert data["source"] == SOURCE and data["count"] == 4
            return skeleton(2, 2)
        assert stage == "outline" and bp.OUTLINE_JSON in instruction
        assert data["words"] == [target // 4] * 2
        assert data["ending"] == "日落，船靠岸。"
        return outline(data)

    result = bp.build("归舟", SOURCE, target, target // 4, ask, {}, saved.append)
    assert calls[1]["next_arc"] == calls[2]["arc"]
    assert calls[2]["previous"][-1]["title"] == "章2"
    assert calls[2]["next_arc"] is None and calls[2]["arc_end"] == 4
    assert [len(s["chapters"]) for s in saved] == [0, 2, 4]
    assert "chapters" not in saved[0]["blueprint"]["volumes"][0]["arcs"][0]
    assert [c["words"] for c in chapters(result)] == [target // 4] * 4
    assert result == bp.validate(result, SOURCE, target)


def test_resume_after_failure_inside_arc_and_after_last_save():
    calls, saved = [], []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            return skeleton(1, 10)
        calls.append(data["start"])
        if len(calls) == 3:
            raise RuntimeError("中断")
        return outline(data)

    def run():
        state = json.loads(json.dumps(saved[-1])) if saved else {}
        return bp.build("归舟", SOURCE, 3299, 300, ask, state, saved.append)

    with pytest.raises(RuntimeError, match="中断"):
        run()
    result = run()
    assert run() == result
    assert calls == [1, 2, 10, 10]
    assert [len(s["chapters"]) for s in saved] == [0, 1, 9, 11]
    assert sum(c["words"] for c in chapters(result)) == 3299


@pytest.mark.parametrize("difference", [-1, 1])
def test_incomplete_or_extra_batch_is_not_saved(difference):
    saved = []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            return skeleton(4)
        return outline({**data, "count": data["count"] + difference})

    with pytest.raises(ValueError, match="章纲数量"):
        bp.build("归舟", SOURCE, 1200, 300, ask, {}, saved.append)
    assert len(saved) == 1 and not saved[0]["chapters"]


def test_million_words_uses_bounded_batches_without_losing_chapters():
    sizes = []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            assert data["count"] == 400
            return skeleton(1, 1)  # 模型给出的总章数过少，按比例校正。
        assert "source" not in data and len(data["previous"]) <= 2
        assert len(json.dumps(data, ensure_ascii=False)) < 4000
        sizes.append(data["count"])
        batch = outline(data)
        for c in batch["chapters"]:
            c["plan"] = "长" * 2000
        return batch

    result = bp.build("归舟", SOURCE * 500, 1_000_000, 2500, ask, {}, lambda _: None)
    assert max(sizes) <= 8 and sum(sizes) == 400
    assert [c["title"] for c in chapters(result)] == [f"章{i}" for i in range(1, 401)]
    assert all(c["words"] == 2500 and len(c["plan"]) == 2000 for c in chapters(result))


def test_validate_adjustment_and_invalid_facts():
    plan = skeleton(2)
    arc = plan["volumes"][0]["arcs"][0]
    arc.update(outline({"start": 1, "count": 2}))
    arc["chapters"][0]["title"] = "  改题  "
    normalized = bp.validate(plan, SOURCE, 1001)
    assert [c["words"] for c in chapters(normalized)] == [501, 500]
    assert chapters(normalized)[0]["title"] == "改题"
    assert chapters(plan)[0]["words"] == 99
    assert "count" not in normalized["volumes"][0]["arcs"][0]
    assert bp.validate(normalized, SOURCE, 1001) == normalized
    plan["facts"][0]["quote"] = "小安和老周同船"
    with pytest.raises(ValueError, match="逐字"):
        bp.validate(plan, SOURCE, 1001)
    plan["facts"].pop(0)
    with pytest.raises(ValueError, match="人物关系"):
        bp.validate(plan, SOURCE, 1001)


def test_duplicate_milestone_is_retried_then_accepted_once():
    calls = []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            return skeleton(1)
        calls.append((instruction, data))
        chapters = outline(data)["chapters"]
        if len(calls) == 1:
            for chapter in chapters:
                chapter["plan"] = "陈屿向林知夏表白"
        else:
            chapters[0]["plan"] = "陈屿向林知夏表白"
        return {"chapters": chapters}

    result = bp.build("归舟", SOURCE, 600, 300, ask, {}, lambda _: None)
    assert len(calls) == 2
    assert "重复" in calls[1][0] and "表白" in calls[1][0]
    plans = [c["plan"] for c in chapters(result)]
    assert plans[0] == "陈屿向林知夏表白" and plans[1] == "场景2"


def test_duplicate_milestone_is_accepted_after_retries_instead_of_blocking_planning():
    calls = []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            return skeleton(1)
        calls.append(instruction)
        chapters = outline(data)["chapters"]
        for chapter in chapters:
            chapter["plan"] = "两人确认关系"
        return {"chapters": chapters}

    result = bp.build("归舟", SOURCE, 600, 300, ask, {}, lambda _: None)
    assert len(calls) == 3 and "重复" in calls[1]
    assert [c["plan"] for c in chapters(result)] == ["两人确认关系", "两人确认关系"]


def test_aftermath_of_a_milestone_is_not_a_duplicate():
    assert bp._beats({"title": "回应", "plan": "林知夏回应他的表白，两人并肩走远"}) == []
    assert bp._beats({"title": "表白", "plan": "陈屿向林知夏表白"}) == ["表白"]
    assert bp._beats({"title": "后来", "plan": "她想起他表白之后的事"}) == []


def test_used_beats_are_reported_to_later_batches():
    seen = []

    def ask(stage, instruction, data):
        if stage == "blueprint":
            return skeleton(1, 1)
        seen.append(data["used_beats"])
        chapters = outline(data)["chapters"]
        if data["start"] == 1:
            chapters[0]["plan"] = "陈屿向林知夏表白"
        return {"chapters": chapters}

    bp.build("归舟", SOURCE, 1200, 300, ask, {}, lambda _: None)
    assert seen[0] == {}
    assert seen[1] == {"表白": [1]}


def test_reject_oversize_before_request_and_invalid_quote_before_save():
    def unexpected(*args):
        pytest.fail("不应调用")

    with pytest.raises(ValueError, match="原作限"):
        bp.build("归舟", "水" * 50000, 1200, 300, unexpected, {}, unexpected)
    plan = skeleton(4)
    plan["facts"][0]["quote"] = "虚构引文"
    with pytest.raises(ValueError, match="逐字"):
        bp.build("归舟", SOURCE, 1200, 300, lambda *_: plan, {}, unexpected)

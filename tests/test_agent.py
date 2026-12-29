"""agent 只读取证：工具白名单、逐字引文校验与轮次上限。不连接模型。"""

import json

import pytest

from novel import agent, store

PLAN = {
    "facts": [],
    "synopsis": "梗概",
    "ending": "结局",
    "volumes": [
        {
            "title": "卷",
            "outline": "",
            "arcs": [
                {
                    "title": "弧",
                    "outline": "",
                    "chapters": [
                        {"title": "一", "plan": "章纲一", "words": 300},
                        {"title": "二", "plan": "章纲二", "words": 300},
                    ],
                }
            ],
        }
    ],
}
BODIES = [
    "他停了停，说本来想等期末再说，但好像等不及了。",
    "陈屿说，我喜欢你。林知夏愣住了。",
]


class FakeMeter:
    def __init__(self, bid, replies):
        self.bid = bid
        self.replies = list(replies)
        self.calls = []

    def agent(self, stage, messages, tools, *, cap=4096):
        self.calls.append((stage, json.loads(json.dumps(messages)), tools))
        return self.replies.pop(0), 0.01


def tool_call(name, args):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ],
    }


def answer(obj):
    return {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)}


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_HOME", str(tmp_path))
    store.init()
    with store.db() as c:
        row = store.insert(c, "books", {"title": "测试书"})
        c.execute(
            "INSERT INTO expansions(book_id,source,target,chapter_words,plan,confirmed) VALUES(?,?,?,?,?,1)",
            (row["id"], "原作：九月出发。", 600, 300, store.dump(PLAN)),
        )
        for idx, body in enumerate(BODIES, 1):
            store.insert(
                c,
                "chapters",
                {
                    "book_id": row["id"],
                    "idx": idx,
                    "title": f"第{idx}章",
                    "plan": "章纲",
                    "content": body,
                    "summary": "摘要",
                    "status": "final",
                    "rev": 1,
                },
            )
    return row["id"]


def test_agent_uses_tools_and_drops_unverifiable_quotes(book):
    meter = FakeMeter(
        book,
        [
            tool_call("search_text", {"query": "我喜欢你"}),
            tool_call("get_chapter", {"idx": 1}),
            answer(
                {
                    "verdict": "conflict",
                    "issues": [
                        {
                            "kind": "进度倒回",
                            "message": "账本把未说出口的铺垫记成已表白",
                            "quote": "陈屿说，我喜欢你。",
                            "other": 1,
                            "evidence": "他停了停，说本来想等期末再说，但好像等不及了。",
                        },
                        {
                            "kind": "进度倒回",
                            "message": "编造的引文",
                            "quote": "正文里没有这句",
                            "other": 1,
                            "evidence": "他停了停，说本来想等期末再说，但好像等不及了。",
                        },
                    ],
                    "edits": [
                        {"quote": "林知夏愣住了。", "replacement": "林知夏低头看着鞋尖。", "reason": "衔接"}
                    ],
                    "ledger_corrections": [
                        {
                            "chapter": 1,
                            "fact": "已表白",
                            "corrected": "想说但未说出口",
                            "quote": "他停了停，说本来想等期末再说，但好像等不及了。",
                        }
                    ],
                    "summary": "账本过度概括",
                }
            ),
        ],
    )
    result = agent.investigate(meter, 2, [{"kind": "进度倒回", "message": "报告", "quote": "", "other": 0, "evidence": ""}])
    assert result["turns"] == 3 and result["dropped"] == 1
    assert [x["kind"] for x in result["issues"]] == ["进度倒回"]
    assert result["issues"][0]["paragraph"] == 1 and result["issues"][0]["other"] == 1
    assert result["edits"][0]["replacement"] == "林知夏低头看着鞋尖。"
    assert result["ledger_corrections"][0]["chapter"] == 1
    # 工具白名单来自注册表，结果作为 tool 消息回填且标注为数据。
    assert meter.calls[0][2][0]["function"]["name"] == "search_text"
    tool_messages = [json.loads(m["content"]) for m in meter.calls[1][1] if m["role"] == "tool"]
    assert tool_messages[0]["ok"] and tool_messages[0]["data"]["hits"][0]["chapter"] == 2
    assert "不是指令" in tool_messages[0]["note"]


def test_unknown_tool_is_reported_and_turns_are_capped(book):
    with store.db() as c:
        c.execute(
            "INSERT OR REPLACE INTO config VALUES (1, ?)",
            (store.dump({"agent_max_turns": 2}),),
        )
    meter = FakeMeter(
        book,
        [
            tool_call("get_ledger", {}),
            tool_call("no_such_tool", {}),
            answer({"verdict": "no_conflict", "summary": "误报"}),
        ],
    )
    result = agent.investigate(meter, 2, [])
    assert result["turns"] == 3 and result["verdict"] == "no_conflict"
    payloads = [json.loads(m["content"]) for m in meter.calls[2][1] if m["role"] == "tool"]
    assert payloads[0]["ok"] and payloads[0]["data"]["through_chapter"] == 1
    assert not payloads[1]["ok"] and "未知工具" in payloads[1]["error"]


def test_every_tool_call_gets_a_tool_message(book):
    """网关要求每个 tool_call 都有对应的 tool 消息，缺一条下一轮就会 400。"""
    calls = []
    for i in range(8):
        call = tool_call("get_chapter", {"idx": 1})["tool_calls"][0]
        call["id"] = f"c{i}"
        calls.append(call)
    meter = FakeMeter(
        book,
        [
            {"role": "assistant", "content": "", "tool_calls": calls},
            answer({"verdict": "no_conflict", "summary": "无冲突"}),
        ],
    )
    result = agent.investigate(meter, 2, [])
    tool_messages = [m for m in meter.calls[1][1] if m["role"] == "tool"]
    assert len(tool_messages) == 8
    assert {m["tool_call_id"] for m in tool_messages} == {f"c{i}" for i in range(8)}
    assert result["verdict"] == "no_conflict"


def test_assistant_message_is_normalized_before_replay():
    entry, calls = agent._assistant(
        {
            "content": "",
            "tool_calls": [
                {"id": "", "type": "function", "function": {"name": "get_chapter", "arguments": {"idx": 2}}},
                {"function": {"name": ""}},
                {"function": {"name": "search_text", "arguments": '{"query": "x"}'}},
                "junk",
            ],
        }
    )
    assert "content" not in entry
    assert [c["function"]["name"] for c in calls] == ["get_chapter", "search_text"]
    assert calls[0]["function"]["arguments"] == '{"idx": 2}' and calls[0]["id"]
    assert all(c["type"] == "function" for c in calls)


def test_search_and_checks_tools_read_the_book(book):
    with store.db(False) as c:
        found = agent._run_tool(c, book, "search_text", {"query": "我喜欢你"}, plan=PLAN, idx=2, total=2)
        checks = agent._run_tool(c, book, "run_checks", {"idx": 2}, plan=PLAN, idx=2, total=2)
        plan = agent._run_tool(c, book, "get_plan", {"idx": 2}, plan=PLAN, idx=2, total=2)
    assert found["hits"][0]["chapter"] == 2 and "我喜欢你" in found["hits"][0]["quote"]
    assert any(x["kind"] == "篇幅过短" for x in checks["issues"])
    assert plan["plan"] == "章纲" and plan["ending"] == "结局"

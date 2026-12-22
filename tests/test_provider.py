import json
import os

import httpx
import pytest

from novel import provider

SETTINGS = {
    "base_url": "http://localhost:7777/v1/",
    "key": "test-key-only",
    "model": "本地模型",
}
CHAPTER = {
    "idx": 3,
    "title": "回城",
    "plan": "夜归",
    "content": "旧城下雪。\n阿宁进了城。",
    "summary": "",
    "changes": [],
}
CHANGE = {
    "kind": "人物",
    "name": "阿宁",
    "field": "位置",
    "value": "城里",
    "quote": "阿宁进了城。",
}


def reply(text, **kwargs):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            **kwargs,
        },
    )


def event(frame):
    return "data: " + json.dumps(frame, ensure_ascii=False) + "\n\n"


def delta(text):
    return event({"choices": [{"delta": {"content": text}}]})


@pytest.fixture
def run(monkeypatch):
    client = httpx.Client
    emitted, costs = [], []

    def call(handler, kind="plan", **kwargs):
        monkeypatch.setattr(
            provider.httpx,
            "Client",
            lambda **opts: client(transport=httpx.MockTransport(handler), **opts),
        )
        args = {
            "settings": SETTINGS,
            "kind": kind,
            "context": "北城，白描",
            "chapter": CHAPTER,
            "selection": "下雪",
            "instruction": "写得简练些",
            "emit": emitted.append,
            "cancelled": lambda: False,
            "usage": lambda a, b: costs.append((a, b)),
        }
        return provider.generate(**(args | kwargs))

    return call, emitted, costs


def test_stream_draft_split_escapes_and_usage(run):
    call, emitted, costs = run
    body = '他说："走吧。"\n雪落在\\门前。🌨\n阿宁进了城。'
    change = CHANGE | {"value": "城门"}
    data = {"content": body, "summary": "入城", "changes": [change, CHANGE]}

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "http://localhost:7777/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key-only"
        payload = json.loads(request.content)
        assert payload["model"] == SETTINGS["model"]
        assert payload["stream"] and payload["stream_options"] == {
            "include_usage": True
        }
        system, user = payload["messages"]
        assert system["content"].startswith("任务：draft\n")
        context = json.loads(user["content"])
        assert (
            context["context"] == "北城，白描" and context["chapter"]["plan"] == "夜归"
        )
        assert "content" not in context["chapter"]
        events = ": heartbeat\n\n" + event(
            {"choices": [{"delta": {"role": "assistant"}}]}
        )
        events += "".join(delta(char) for char in json.dumps(data))
        events += event({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        events += event(
            {"choices": [], "usage": {"prompt_tokens": 201, "completion_tokens": 73}}
        )
        return httpx.Response(
            200,
            text=events + "data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    assert call(handler, "draft") == data | {"changes": [CHANGE]}
    assert len(emitted) > 1 and "".join(emitted) == body
    assert costs == [(201, 73)]


def test_fallback_without_key_and_estimation(run):
    call, emitted, costs = run
    streams = []

    def handler(request):
        assert "authorization" not in request.headers
        payload = json.loads(request.content)
        streams.append(payload["stream"])
        if payload["stream"]:
            return httpx.Response(400, text="stream unsupported")
        assert "stream_options" not in payload
        return reply('```json\n{"plan":"风雪夜归"}\n```')

    assert call(handler, settings=SETTINGS | {"key": ""}) == {"plan": "风雪夜归"}
    assert streams == [True, False] and emitted == ["风雪夜归"]
    assert len(costs) == 1 and min(costs[0]) > 0


@pytest.mark.skipif(os.name == "nt", reason="仅非 Windows 生效")
def test_env_key_wins_over_settings(run, monkeypatch):
    call, _, _ = run
    monkeypatch.setenv("NOVEL_API_KEY", " env-only-key ")
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return reply('{"plan":"雪停"}')

    assert call(handler, settings=SETTINGS | {"key": ""}) == {"plan": "雪停"}
    assert call(handler) == {"plan": "雪停"}
    assert seen == ["Bearer env-only-key", "Bearer env-only-key"]


def test_reasoning_effort_is_forwarded_when_configured(run):
    call, _, _ = run
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply('{"plan":"雪停"}')

    assert call(handler, settings=SETTINGS | {"reasoning_effort": "none"}) == {
        "plan": "雪停"
    }
    assert seen[0]["reasoning_effort"] == "none"
    assert call(handler, settings=SETTINGS | {"reasoning_effort": ""}) == {"plan": "雪停"}
    assert "reasoning_effort" not in seen[1]


def test_ignored_stream_extract_includes_whole_chapter(run):
    call, emitted, costs = run
    data = {
        "changes": [
            CHANGE,
            CHANGE | {"kind": "信息差"},
            CHANGE | {"kind": "伏笔", "field": "状态"},
        ],
        "summary": "抵达",
    }

    def handler(request):
        messages = json.loads(request.content)["messages"]
        assert messages[0]["content"].startswith("任务：extract\n")
        assert (
            json.loads(messages[1]["content"])["chapter"]["content"]
            == CHAPTER["content"]
        )
        return reply(json.dumps(data), usage={"prompt_tokens": 67})

    assert call(handler, "extract") == data
    assert (
        emitted == ["抵达"]
        and len(costs) == 1
        and costs[0][0] == 67
        and costs[0][1] > 0
    )


def test_polish(run):
    call, emitted, _ = run

    def handler(request):
        messages = json.loads(request.content)["messages"]
        assert messages[0]["content"].startswith("任务：polish\n")
        user = json.loads(messages[1]["content"])
        assert (user["selection"], user["instruction"]) == ("下雪", "写得简练些")
        return reply('{"output":"飞雪"}')

    assert call(handler, "polish") == {"output": "飞雪"}
    assert emitted == ["飞雪"]


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "地点"},
        {"kind": "伏笔"},
        {"quote": "阿宁回城。"},
        {"name": " "},
        {"value": 1},
    ],
)
def test_invalid_changes(run, bad):
    call, _, _ = run
    with pytest.raises(ValueError):
        call(
            lambda _: reply(json.dumps({"summary": "回城", "changes": [CHANGE | bad]})),
            "extract",
        )


def test_draft_cannot_cite_previous_text(run):
    call, _, _ = run
    with pytest.raises(ValueError, match="证据"):
        call(
            lambda _: reply(
                json.dumps(
                    {
                        "content": "阿宁留在原地。",
                        "summary": "停留",
                        "changes": [CHANGE],
                    }
                )
            ),
            "draft",
        )


def test_cancel_before_request_and_between_deltas(run):
    call, emitted, costs = run
    with pytest.raises(InterruptedError):
        call(lambda _: pytest.fail("不应发出请求"), cancelled=lambda: True)
    stream = delta('{"plan":"一') + delta('二"}') + "data: [DONE]\n\n"
    with pytest.raises(InterruptedError):
        call(
            lambda _: httpx.Response(200, text=stream), cancelled=lambda: bool(emitted)
        )
    assert emitted == ["一"] and len(costs) == 1


@pytest.mark.parametrize(
    "failure, message",
    [
        (httpx.ReadTimeout("test-key-only"), "超时"),
        (httpx.ConnectError("test-key-only"), "连接"),
        (httpx.Response(401, text="test-key-only"), "401"),
        (
            httpx.Response(200, text=event({"error": {"message": "test-key-only"}})),
            "错误",
        ),
        (httpx.Response(200, text=delta('{"plan":"一"}')), "中断"),
        (httpx.Response(200, json={"choices": [{"finish_reason": "length"}]}), "长度"),
        (
            httpx.Response(
                200, json={"choices": [{"message": {"refusal": "test-key-only"}}]}
            ),
            "消息",
        ),
        (reply("test-key-only"), "JSON"),
        (reply('{"plan":""}'), "文本"),
    ],
)
def test_safe_errors_without_retry(run, failure, message):
    call, _, _ = run
    requests = []

    def handler(request):
        requests.append(request)
        if isinstance(failure, Exception):
            raise failure
        return failure

    with pytest.raises(ValueError, match=message) as exc:
        call(handler)
    assert len(requests) == 1 and SETTINGS["key"] not in str(exc.value)


def test_metered_cancel_before_transport_releases_reservation(monkeypatch):
    client = httpx.Client
    attempts = []
    costs = []
    monkeypatch.setattr(
        provider.httpx,
        "Client",
        lambda **opts: client(transport=httpx.MockTransport(attempts.append), **opts),
    )
    with pytest.raises(InterruptedError):
        provider.completion(
            SETTINGS,
            [{"content": "合成"}],
            lambda: True,
            lambda *args: costs.append(args),
            lambda _: None,
            metered=True,
        )
    assert not attempts and costs == [(0, 0, False)]

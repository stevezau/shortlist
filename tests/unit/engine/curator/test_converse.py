"""`Curator.converse`: one turn of a tool-using conversation, per provider.

The replies are hand-written (``tests/fixtures/README.md``: the providers are metered and have no test
credentials) and travel through each SDK's real transport, so what is asserted is what goes over the wire.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import httpx
import pytest
import respx

from shortlist.engine.curator import NullCurator, make_curator
from shortlist.engine.curator.base import (
    AgentTurn,
    CuratorError,
    ToolResult,
    ToolSpec,
    ToolsUnsupported,
    UserText,
)
from shortlist.engine.provider_calls import ProviderCall, ProviderCallRefused
from tests.log_support import captured_messages

KEY = "sk-secret-key"
SYSTEM = "secret system prompt"
ASK = "secret user prompt"
TOOLS = [ToolSpec("search_library", "Search the library.", {"type": "object", "properties": {"q": {"type": "string"}}})]

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
OPENAI_URL = "https://api.openai.com/v1/responses"
LOCAL_URL = "http://llama:8080/v1/chat/completions"
GOOGLE_URL = r"https://generativelanguage\.googleapis\.com/.*:generateContent"


def _curator(provider: str, guard=None):
    kwargs: dict = {"api_key": KEY, "max_retries": 0, "call_guard": guard}
    if provider == "openai_compatible":
        kwargs |= {"base_url": "http://llama:8080/v1", "model": "local-model"}
    return make_curator(provider, **kwargs)


def _claude(content: list, stop_reason: str = "tool_use", **usage) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-4-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5, **usage},
    }


THINKING = {"type": "thinking", "thinking": "let me look", "signature": "c2lnbmF0dXJl"}


def _tool_use(call_id: str, q: str) -> dict:
    return {"type": "tool_use", "id": call_id, "name": "search_library", "input": {"q": q}}


def _chat(message: dict, finish_reason: str = "tool_calls") -> dict:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": {"role": "assistant", **message}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _function_call(call_id: str, arguments: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": "search_library", "arguments": arguments}}


def _response(output: list, status: str = "completed", reason: str | None = None) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-6-luna",
        "status": status,
        "incomplete_details": {"reason": reason} if reason else None,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 5,
            "output_tokens_details": {"reasoning_tokens": 2},
            "total_tokens": 15,
        },
    }


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAAB-opaque"}


def _item_call(call_id: str, arguments: str) -> dict:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": "search_library",
        "arguments": arguments,
        "status": "completed",
    }


def _message(part: dict) -> dict:
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [part]}


def _said(text: str) -> dict:
    return _message({"type": "output_text", "text": text, "annotations": []})


def _gemini(parts: list, finish_reason: str = "STOP") -> dict:
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish_reason}],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 3,
            "thoughtsTokenCount": 2,
            "totalTokenCount": 15,
        },
    }


def _gemini_call(q: str, **extra) -> dict:
    return {"functionCall": {"name": "search_library", "args": {"q": q}, **extra}}


def _results(turn: AgentTurn) -> list[ToolResult]:
    first, second = turn.calls
    return [ToolResult(first.id, first.name, "Heat (1995)"), ToolResult(second.id, second.name, "no match", True)]


def _two_turns(curator, route, first: dict, second: dict) -> tuple[AgentTurn, dict]:
    """A turn with two calls, then the turn answering them. Returns the first turn and the second request."""
    route.side_effect = [httpx.Response(200, json=first), httpx.Response(200, json=second)]
    conversation: list = [UserText(ASK)]
    turn = curator.converse(SYSTEM, conversation, TOOLS)
    conversation += [turn, _results(turn)]
    before = list(conversation)
    curator.converse(SYSTEM, conversation, TOOLS)
    assert conversation == before
    return turn, json.loads(route.calls[1].request.content)


class TestAnthropic:
    @respx.mock
    def test_the_reply_goes_back_unchanged_and_both_results_share_one_message(self):
        curator = _curator("anthropic")
        content = [THINKING, {"type": "text", "text": "Looking."}, _tool_use("t1", "a"), _tool_use("t2", "b")]
        usage = {"cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}

        turn, sent = _two_turns(
            curator,
            respx.post(ANTHROPIC_URL),
            _claude(content, **usage),
            _claude([{"type": "text", "text": "Done."}], "end_turn", **usage),
        )

        assert (turn.stop, turn.text) == ("tools", "Looking.")
        assert [(c.id, c.arguments, c.error) for c in turn.calls] == [
            ("t1", {"q": "a"}, None),
            ("t2", {"q": "b"}, None),
        ]
        assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]
        assert sent["messages"][1]["content"] == content
        assert sent["messages"][2]["content"] == [
            {"type": "tool_result", "tool_use_id": "t1", "content": "Heat (1995)", "is_error": False},
            {
                "type": "tool_result",
                "tool_use_id": "t2",
                "content": "no match",
                "is_error": True,
                "cache_control": {"type": "ephemeral"},
            },
        ]
        assert "cache_control" not in sent["messages"][0]["content"][0]
        assert sent["system"][-1]["cache_control"] == {"type": "ephemeral"}
        assert sent["tools"][0]["input_schema"] == TOOLS[0].schema
        assert sent["max_tokens"] == 8000
        assert not {"thinking", "output_config", "temperature"} & sent.keys()
        assert (curator.last_tokens, curator.last_output_tokens) == (135, 5)

    @respx.mock
    @pytest.mark.parametrize(
        ("stop_reason", "content", "stop"),
        [
            ("end_turn", [{"type": "text", "text": "ok"}], "done"),
            ("pause_turn", [{"type": "text", "text": "ok"}], "done"),
            ("refusal", [_tool_use("t", "a")], "refused"),
            ("max_tokens", [_tool_use("t", "a")], "cut_off"),
            ("model_context_window_exceeded", [_tool_use("t", "a")], "cut_off"),
            ("end_turn", [THINKING], "empty"),
            ("tool_use", [{"type": "text", "text": "ok"}], "empty"),
            ("end_turn", [{"type": "brand_new_block"}, {"type": "text", "text": "ok"}], "done"),
        ],
    )
    def test_only_a_tool_use_stop_hands_out_calls(self, stop_reason, content, stop):
        respx.post(ANTHROPIC_URL).respond(json=_claude(content, stop_reason))

        turn = _curator("anthropic").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert (turn.stop, turn.calls) == (stop, ())


class TestOpenAICompatible:
    @respx.mock
    def test_the_assistant_message_goes_back_and_each_result_is_a_tool_message(self):
        curator = _curator("openai_compatible")
        message = {"content": None, "tool_calls": [_function_call("a", '{"q":"a"}'), _function_call("b", '{"q": "b"}')]}

        turn, sent = _two_turns(curator, respx.post(LOCAL_URL), _chat(message), _chat({"content": "Done."}, "stop"))

        assert turn.stop == "tools"
        assert sent["messages"][2] == {"role": "assistant", **message}
        assert sent["messages"][3:] == [
            {"role": "tool", "tool_call_id": "a", "content": "Heat (1995)"},
            {"role": "tool", "tool_call_id": "b", "content": "Error: no match"},
        ]
        assert sent["tools"][0]["function"]["parameters"] == TOOLS[0].schema
        assert sent["max_completion_tokens"] == 8000
        assert not {"reasoning_effort", "temperature"} & sent.keys()
        assert (curator.last_tokens, curator.last_output_tokens) == (15, 5)

    @respx.mock
    @pytest.mark.parametrize("arguments", ['{"q": ', "[1]", '"a"', ""])
    def test_bad_arguments_are_an_error_on_the_call(self, arguments):
        respx.post(LOCAL_URL).respond(json=_chat({"tool_calls": [_function_call("a", arguments)]}))

        turn = _curator("openai_compatible").converse(SYSTEM, [UserText(ASK)], TOOLS)

        (call,) = turn.calls
        assert call.arguments is None
        assert call.error

    @respx.mock
    @pytest.mark.parametrize(
        ("message", "finish_reason", "stop"),
        [
            ({"content": "ok"}, "stop", "done"),
            ({"content": None}, "stop", "empty"),
            ({"tool_calls": [_function_call("a", "{}")]}, "length", "cut_off"),
            ({"tool_calls": [_function_call("a", "{}")]}, "content_filter", "refused"),
            ({"content": None, "refusal": "no"}, "stop", "refused"),
        ],
    )
    def test_only_a_complete_tool_reply_hands_out_calls(self, message, finish_reason, stop):
        respx.post(LOCAL_URL).respond(json=_chat(message, finish_reason))

        turn = _curator("openai_compatible").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert (turn.stop, turn.calls) == (stop, ())

    @respx.mock
    def test_a_server_that_takes_no_tools_says_so_in_our_words(self):
        respx.post(LOCAL_URL).respond(400, json={"error": {"message": f"model does not support tools {ASK}"}})

        with pytest.raises(ToolsUnsupported) as raised:
            _curator("openai_compatible").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert "does not accept tools" in str(raised.value)
        assert ASK not in str(raised.value)


class TestOpenAI:
    @respx.mock
    def test_the_output_items_go_back_unchanged_and_both_calls_are_answered(self):
        curator = _curator("openai")
        output = [REASONING, _said("Looking."), _item_call("a", '{"q":"a"}'), _item_call("b", '{"q": "b"}')]

        turn, sent = _two_turns(curator, respx.post(OPENAI_URL), _response(output), _response([_said("Done.")]))

        assert (turn.stop, turn.text) == ("tools", "Looking.")
        assert [(c.id, c.arguments) for c in turn.calls] == [("a", {"q": "a"}), ("b", {"q": "b"})]
        assert sent["input"][0] == {"role": "user", "content": ASK}
        assert sent["input"][1:5] == output
        assert sent["input"][5:] == [
            {"type": "function_call_output", "call_id": "a", "output": "Heat (1995)"},
            {"type": "function_call_output", "call_id": "b", "output": "Error: no match"},
        ]
        assert sent["instructions"] == SYSTEM
        assert sent["tools"] == [
            {
                "type": "function",
                "name": TOOLS[0].name,
                "description": TOOLS[0].description,
                "parameters": TOOLS[0].schema,
                "strict": False,
            }
        ]
        assert (sent["store"], sent["max_output_tokens"]) == (False, 8000)
        assert sent["include"] == ["reasoning.encrypted_content"]
        assert not {"reasoning", "temperature"} & sent.keys()
        assert (curator.last_tokens, curator.last_output_tokens) == (15, 5)

    @respx.mock
    @pytest.mark.parametrize(
        ("model", "included"),
        [("gpt-6-luna", True), ("o3-mini", True), ("gpt-4o-mini", False), ("gpt-5-chat-latest", False)],
    )
    def test_only_a_model_that_reasons_is_asked_for_its_reasoning(self, model, included):
        route = respx.post(OPENAI_URL).respond(json=_response([_said("ok")]))

        make_curator("openai", api_key=KEY, model=model).converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert ("include" in json.loads(route.calls[0].request.content)) is included

    @respx.mock
    @pytest.mark.parametrize("arguments", ['{"q": ', "[1]", '"a"', ""])
    def test_bad_arguments_are_an_error_on_the_call(self, arguments):
        respx.post(OPENAI_URL).respond(json=_response([_item_call("a", arguments)]))

        (call,) = _curator("openai").converse(SYSTEM, [UserText(ASK)], TOOLS).calls

        assert call.arguments is None
        assert call.error

    @respx.mock
    @pytest.mark.parametrize(
        ("output", "status", "reason", "stop"),
        [
            ([_said("ok")], "completed", None, "done"),
            ([REASONING], "completed", None, "empty"),
            ([{"type": "brand_new_item"}, _said("ok")], "completed", None, "done"),
            ([_item_call("a", "{}")], "incomplete", "max_output_tokens", "cut_off"),
            ([_item_call("a", "{}")], "incomplete", "content_filter", "refused"),
            ([_message({"type": "refusal", "refusal": "no"}), _item_call("a", "{}")], "completed", None, "refused"),
            ([_item_call("a", "{}")], "cancelled", None, "empty"),
        ],
    )
    def test_only_a_completed_tool_reply_hands_out_calls(self, output, status, reason, stop):
        respx.post(OPENAI_URL).respond(json=_response(output, status, reason))

        turn = _curator("openai").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert (turn.stop, turn.calls) == (stop, ())

    @respx.mock
    def test_a_failed_response_raises_without_its_message(self):
        failed = _response([], "failed") | {"error": {"code": "server_error", "message": ASK}}
        respx.post(OPENAI_URL).respond(json=failed)

        with captured_messages("DEBUG") as lines, pytest.raises(CuratorError) as raised:
            _curator("openai").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert str(raised.value) == "ResponseFailed"
        assert not any(ASK in line for line in lines)


class TestGoogle:
    @respx.mock
    def test_the_content_goes_back_whole_and_both_results_share_one_content(self):
        curator = _curator("google")
        parts = [
            {"text": "thinking it over", "thought": True},
            {**_gemini_call("a", id="g1"), "thoughtSignature": "c2lnbmF0dXJl"},
            _gemini_call("b"),
        ]

        turn, sent = _two_turns(
            curator, respx.post(url__regex=GOOGLE_URL), _gemini(parts), _gemini([{"text": "Done."}])
        )

        assert (turn.stop, turn.text) == ("tools", "")
        assert turn.calls[0].id == "g1"
        assert [c["role"] for c in sent["contents"]] == ["user", "model", "user"]
        assert sent["contents"][1]["parts"] == parts
        first, second = (p["functionResponse"] for p in sent["contents"][2]["parts"])
        assert first == {"id": "g1", "name": "search_library", "response": {"output": "Heat (1995)"}}
        # Gemini sent no id for the second call, so none goes back.
        assert second == {"name": "search_library", "response": {"error": "no match"}}
        declaration = sent["tools"][0]["functionDeclarations"][0]
        assert declaration["parameters_json_schema"] == TOOLS[0].schema
        assert sent["generationConfig"] == {"maxOutputTokens": 8000}
        assert (curator.last_tokens, curator.last_output_tokens) == (15, 5)

    @respx.mock
    @pytest.mark.parametrize(
        ("parts", "finish_reason", "stop"),
        [
            ([{"text": "ok"}], "STOP", "done"),
            ([], "STOP", "empty"),
            ([_gemini_call("a")], "SAFETY", "refused"),
            ([_gemini_call("a")], "MAX_TOKENS", "cut_off"),
            ([], "MALFORMED_FUNCTION_CALL", "empty"),
        ],
    )
    def test_only_a_stop_hands_out_calls(self, parts, finish_reason, stop):
        respx.post(url__regex=GOOGLE_URL).respond(json=_gemini(parts, finish_reason))

        turn = _curator("google").converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert (turn.stop, turn.calls) == (stop, ())

    @respx.mock
    def test_a_blocked_prompt_is_a_refusal(self):
        respx.post(url__regex=GOOGLE_URL).respond(json={"promptFeedback": {"blockReason": "SAFETY"}})

        assert _curator("google").converse(SYSTEM, [UserText(ASK)], TOOLS).stop == "refused"


PROVIDERS = [
    ("anthropic", {"url": ANTHROPIC_URL}),
    ("openai", {"url": OPENAI_URL}),
    ("openai_compatible", {"url": LOCAL_URL}),
    ("google", {"url__regex": GOOGLE_URL}),
]


@pytest.mark.parametrize(("provider", "route"), PROVIDERS)
class TestEveryProvider:
    @respx.mock
    def test_a_failure_is_the_class_name_and_nothing_secret_is_logged(self, provider, route):
        respx.post(**route).respond(401, json={"error": {"message": f"bad key {KEY} for {ASK}"}})

        with captured_messages("DEBUG") as lines, pytest.raises(CuratorError) as raised:
            _curator(provider).converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert str(raised.value).isidentifier()
        assert lines
        assert not any(secret in line for line in lines for secret in (KEY, ASK, SYSTEM))

    @respx.mock
    def test_a_refusing_guard_passes_through_and_nothing_is_sent(self, provider, route):
        sent = respx.post(**route)

        @contextmanager
        def refuse(_call: ProviderCall):
            raise ProviderCallRefused("not approved")
            yield

        with pytest.raises(ProviderCallRefused):
            _curator(provider, refuse).converse(SYSTEM, [UserText(ASK)], TOOLS)

        assert not sent.called

    @respx.mock
    def test_the_guard_sees_an_agent_turn(self, provider, route):
        respx.post(**route).respond(500)
        calls: list[ProviderCall] = []

        @contextmanager
        def record(call: ProviderCall):
            calls.append(call)
            yield

        with pytest.raises(CuratorError):
            _curator(provider, record).converse(SYSTEM, [UserText(ASK)], TOOLS, max_tokens=123)

        assert [(c.kind, c.provider, c.output_tokens) for c in calls] == [("agent_turn", provider, 123)]


@pytest.mark.parametrize(
    ("provider", "route", "reply", "seconds"),
    [
        ("anthropic", {"url": ANTHROPIC_URL}, _claude([], "end_turn"), 180),
        ("openai", {"url": OPENAI_URL}, _response([]), 180),
        ("openai_compatible", {"url": LOCAL_URL}, _chat({"content": "ok"}, "stop"), 300),
        ("google", {"url__regex": GOOGLE_URL}, _gemini([]), 180),
    ],
)
@respx.mock
def test_an_agent_turn_waits_longer_than_a_single_call(provider, route, reply, seconds):
    sent = respx.post(**route).respond(json=reply)

    _curator(provider).converse(SYSTEM, [UserText(ASK)], TOOLS)

    assert sent.calls[0].request.extensions["timeout"]["read"] == seconds


def test_no_provider_has_no_tools():
    assert NullCurator.supports_tools is False
    with pytest.raises(CuratorError):
        NullCurator().converse(SYSTEM, [UserText(ASK)], TOOLS)

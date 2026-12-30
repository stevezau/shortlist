"""The ChatGPT plan's curator: what goes over the wire, and what each failure says.

The replies are hand-written from OpenAI's documentation and travel through the SDK's real transport.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from shortlist.engine.curator.base import PlanError, PlanStopped, ToolSpec, UserText, advice_for
from shortlist.engine.curator.chatgpt import (
    CUT_OFF,
    NO_ANSWER,
    REFUSED,
    SIGN_IN_AGAIN,
    USAGE_URL,
    ChatGPTCurator,
)

RESPONSES_URL = "https://api.openai.com/v1/responses"
MODELS_URL = "https://api.openai.com/v1/models"
TOOLS = [ToolSpec("search_library", "Search the library.", {"type": "object", "properties": {}})]
CALL = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "search_library",
    "namespace": "shortlist",
    "arguments": '{"words": "heist"}',
    "status": "completed",
}


def _curator(model: str = "gpt-test", asked: list | None = None) -> ChatGPTCurator:
    def token(forced: bool) -> str:
        if asked is not None:
            asked.append(forced)
        return "token-two" if forced else "token-one"

    return ChatGPTCurator(token, model)


def _response(status: str = "completed", **extra) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-test",
        "status": status,
        "output": [],
        "usage": {
            "input_tokens": 7,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 3,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 10,
        },
        **extra,
    }


def _stream(*events: dict) -> httpx.Response:
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def _done(item: dict) -> dict:
    return {"type": "response.output_item.done", "output_index": 0, "sequence_number": 1, "item": item}


def _completed() -> dict:
    return {"type": "response.completed", "sequence_number": 2, "response": _response()}


@respx.mock
def test_a_turn_sends_only_what_the_plan_takes_and_reads_the_stream():
    route = respx.post(RESPONSES_URL).mock(return_value=_stream(_done(CALL), _completed()))
    curator = _curator()

    turn = curator.converse("system words", [UserText("find one")], TOOLS, max_tokens=500)

    sent = json.loads(route.calls[0].request.content)
    assert set(sent) == {"model", "instructions", "input", "store", "stream", "include", "tools"}
    assert sent["input"] == [{"role": "user", "content": "find one"}]
    assert (sent["store"], sent["stream"]) == (False, True)
    assert sent["include"] == ["reasoning.encrypted_content"]
    assert [(t["type"], t["name"]) for t in sent["tools"]] == [("namespace", "shortlist")]
    assert sent["tools"][0]["tools"][0]["name"] == "search_library"
    assert sent["tools"][0]["tools"][0]["strict"] is False
    assert route.calls[0].request.headers["authorization"] == "Bearer token-one"
    assert (turn.stop, turn.calls[0].name, turn.calls[0].arguments) == ("tools", "search_library", {"words": "heist"})
    assert (curator.last_tokens, curator.last_output_tokens) == (10, 3)


@respx.mock
def test_complete_has_no_reply_cap_and_a_blank_model_takes_the_first_listed():
    respx.get(MODELS_URL).respond(
        200,
        json={
            "models": [
                {"slug": "hidden", "visibility": "hide"},
                {"slug": "gpt-first", "display_name": "First", "visibility": "list"},
                {"slug": "gpt-second", "display_name": "Second", "visibility": "list"},
            ]
        },
    )
    message = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "ready", "annotations": []}],
    }
    route = respx.post(RESPONSES_URL).mock(return_value=_stream(_done(message), _completed()))
    curator = _curator(model="")

    assert curator.complete("system words", "say ready", max_tokens=100) == "ready"
    sent = json.loads(route.calls[0].request.content)
    assert set(sent) == {"model", "instructions", "input", "store", "stream"}
    assert sent["model"] == "gpt-first"
    assert curator.list_models() == ["gpt-first", "gpt-second"]


@respx.mock
def test_a_401_refreshes_the_token_once():
    asked: list[bool] = []
    route = respx.post(RESPONSES_URL).mock(
        side_effect=[httpx.Response(401, json={"detail": "no"}), _stream(_completed())]
    )

    _curator(asked=asked).complete("s", "u")

    assert asked == [False, True]
    assert route.calls[1].request.headers["authorization"] == "Bearer token-two"


@pytest.mark.parametrize(
    ("status", "body", "says"),
    [
        (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}, USAGE_URL),
        (403, {"error": {"code": "subscription_sharing_user_not_eligible"}}, "use its plan"),
        (503, {"error": {"code": "subscription_sharing_usage_unavailable"}}, "check your plan's usage"),
        (400, {"error": {"code": "subscription_sharing_unsupported_capability"}}, "Pick another model"),
        (401, {"detail": "secret detail"}, SIGN_IN_AGAIN),
        (403, {"detail": "secret detail"}, REFUSED),
        (500, {"error": {"code": "something", "message": "secret detail"}}, NO_ANSWER),
    ],
)
@respx.mock
def test_each_refusal_has_our_own_words(status, body, says):
    respx.post(RESPONSES_URL).respond(status, json=body)

    with pytest.raises(PlanError) as failed:
        _curator().complete("s", "u")

    assert says in str(failed.value)
    assert advice_for(failed.value) == str(failed.value)
    assert "secret detail" not in str(failed.value)


@respx.mock
def test_a_usage_limit_can_arrive_after_the_stream_has_opened():
    error = {"code": "subscription_sharing_usage_limit_exceeded", "message": "secret detail"}
    failed_event = {"type": "response.failed", "sequence_number": 1, "response": _response("failed", error=error)}
    respx.post(RESPONSES_URL).mock(return_value=_stream(failed_event))

    with pytest.raises(PlanError, match="usage limit"):
        _curator().complete("s", "u")


@pytest.mark.parametrize(
    ("status", "code"),
    [(429, "subscription_sharing_usage_limit_exceeded"), (401, "")],
    ids=["limit", "signed-out"],
)
@respx.mock
def test_a_plan_that_stopped_is_not_asked_again_by_the_same_client(status, code):
    route = respx.post(RESPONSES_URL).respond(status, json={"error": {"code": code}})
    curator = _curator()

    for _ in range(3):
        with pytest.raises(PlanStopped):
            curator.complete("s", "u")

    # A 401 is sent once more with a new token, and that is all.
    assert route.call_count == (2 if status == 401 else 1)
    assert curator.stopped


@respx.mock
def test_a_cut_stream_is_not_a_reply():
    respx.post(RESPONSES_URL).mock(return_value=_stream(_done(CALL)))

    with pytest.raises(PlanError) as failed:
        _curator().converse("s", [UserText("u")], TOOLS)

    assert str(failed.value) == CUT_OFF


@respx.mock
def test_an_incomplete_reply_is_cut_off_and_runs_no_tool():
    incomplete = _response("incomplete", incomplete_details={"reason": "max_output_tokens"})
    event = {"type": "response.incomplete", "sequence_number": 2, "response": incomplete}
    respx.post(RESPONSES_URL).mock(return_value=_stream(_done(CALL), event))

    turn = _curator().converse("s", [UserText("u")], TOOLS)

    assert (turn.stop, turn.calls) == ("cut_off", ())


def test_web_search_is_never_the_plans():
    curator = _curator()

    assert curator.supports_native_web_search is False
    with pytest.raises(PlanError):
        curator.recommend_web(None, [], 5)

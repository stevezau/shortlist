"""What the owner is told when a provider call fails. The errors are the SDKs' own, built from replies of that shape."""

import anthropic
import httpx
import openai
import pytest
from google.genai import errors as google

from shortlist.engine.curator.base import (
    KEY_REFUSED,
    LIMIT_REACHED,
    NO_ANSWER,
    NO_CREDIT,
    NO_SUCH_MODEL,
    TOO_SLOW,
    advice_for,
    call_failed,
)
from shortlist.engine.curator.openai_compatible import OpenAICompatibleCurator

REQUEST = httpx.Request("POST", "https://ai.test/v1")
SECRET = "sk-secret"


def refused(sdk, status: int, said: str, code: str | None = None) -> Exception:
    body = {"message": said, "code": code}
    response = httpx.Response(status, request=REQUEST, json={"error": body})
    return sdk.APIStatusError(f"Error code: {status} - {{'error': {body}}}", response=response, body=body)


def google_refused(status: int, reason: str, said: str) -> Exception:
    return google.ClientError(status, {"error": {"code": status, "status": reason, "message": said}})


@pytest.mark.parametrize(
    ("error", "advice"),
    [
        (refused(anthropic, 401, f"invalid x-api-key {SECRET}"), KEY_REFUSED),
        (refused(anthropic, 400, "Your credit balance is too low"), NO_CREDIT),
        (refused(anthropic, 402, "Payment required"), NO_CREDIT),
        (refused(anthropic, 429, "Too many requests"), LIMIT_REACHED),
        (refused(anthropic, 404, "model: nope"), NO_SUCH_MODEL),
        (refused(openai, 429, "You exceeded your current quota", "insufficient_quota"), NO_CREDIT),
        (refused(openai, 429, "Rate limit reached", "rate_limit_exceeded"), LIMIT_REACHED),
        (refused(openai, 404, "page not found"), NO_ANSWER),
        (openai.APITimeoutError(request=REQUEST), TOO_SLOW),
        (google_refused(400, "INVALID_ARGUMENT", "API key not valid. reason: API_KEY_INVALID"), KEY_REFUSED),
        (google_refused(429, "RESOURCE_EXHAUSTED", "Quota exceeded"), LIMIT_REACHED),
        (google_refused(404, "NOT_FOUND", "models/nope is not found"), NO_SUCH_MODEL),
        (httpx.ReadTimeout("slow"), TOO_SLOW),
        (httpx.ConnectError("no route"), NO_ANSWER),
    ],
)
def test_a_failed_call_says_what_to_do_and_never_the_providers_words(error, advice):
    failed = call_failed(error)

    assert (advice_for(error), failed.advice) == (advice, advice)
    assert str(failed) == type(error).__name__
    assert SECRET not in failed.advice


@pytest.mark.parametrize(
    ("base_url", "retries"),
    [
        ("http://ollama:11434/v1", 0),
        ("http://192.168.1.5:8080/v1", 0),
        ("http://ai.local/v1", 0),
        ("https://openrouter.ai/api/v1", 1),
    ],
)
def test_a_server_at_home_is_not_sent_a_slow_request_twice(base_url, retries):
    assert OpenAICompatibleCurator(base_url, model="m")._client.max_retries == retries

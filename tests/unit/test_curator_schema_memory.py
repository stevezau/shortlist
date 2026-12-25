"""A model that rejects the response schema rejects it every time. Learning that once per process is the
difference between one wasted request and one per user per night, seen only at DEBUG."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import openai
from google.genai import errors as gerrors

from shortlist.engine.curator import make_curator
from tests.conftest import make_profile

_REPLY = '[{"title": "Silo", "year": 2023, "media": "show"}]'


def test_openai_never_sends_a_rejected_schema_again():
    curator = make_curator("openai", api_key="sk-test", model="gpt-4o-mini")
    curator._client = MagicMock()
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    answer = MagicMock(output_text=_REPLY, usage=None)
    curator._client.responses.create.side_effect = [
        openai.BadRequestError(
            "text.format is not supported", response=httpx.Response(400, request=request), body=None
        ),
        answer,
        answer,
    ]

    for _ in range(2):
        assert curator.recommend_web(make_profile(), [], k=5)[0]["title"] == "Silo"

    sent = curator._client.responses.create.call_args_list
    assert ["text" in call.kwargs for call in sent] == [True, False, False]


def test_google_never_sends_a_rejected_schema_again():
    curator = make_curator("google", api_key="AIzaTest")
    curator._client = MagicMock()
    answer = MagicMock(text=_REPLY, usage_metadata=None)
    curator._client.models.generate_content.side_effect = [
        gerrors.ClientError(400, {"error": {"status": "INVALID_ARGUMENT"}}),
        answer,
        answer,
    ]

    for _ in range(2):
        assert curator.recommend_web(make_profile(), [], k=5)[0]["title"] == "Silo"

    sent = curator._client.models.generate_content.call_args_list
    assert [call.kwargs["config"].response_schema is not None for call in sent] == [True, False, False]

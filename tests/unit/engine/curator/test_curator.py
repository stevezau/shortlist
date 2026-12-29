"""Tests for shortlist.engine.curator: the provider dispatch table and each adapter's parsing.

The provider SDKs are metered, keyed services with no test credentials, so their fixtures are hand-written
(``tests/fixtures/README.md``). Each one is validated through the SDK's own pydantic response model before
it reaches the curator, so a fixture that does not match the API's schema fails at load time.
"""

from __future__ import annotations

import contextlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.curator import NullCurator, make_curator, provider_configured, supports_native_web_search
from shortlist.engine.curator import openai_compatible as openai_compatible_module
from shortlist.engine.curator.anthropic import AnthropicCurator
from shortlist.engine.curator.base import CuratorError, parse_web_titles
from shortlist.engine.curator.google import GoogleCurator
from shortlist.engine.curator.openai import DEFAULT_MODEL as OPENAI_DEFAULT_MODEL
from shortlist.engine.curator.openai import OpenAICurator
from shortlist.engine.curator.openai_compatible import OpenAICompatibleCurator, normalize_base_url
from shortlist.engine.models import MediaType, Seed
from shortlist.engine.picking.web_guidance import Guidance
from shortlist.server.services.settings.connection_choices import read_curator_models
from shortlist.server.services.themes.theme_author import ThemeAuthorError, author_theme
from tests.conftest import make_profile
from tests.log_support import captured_logs

FIXTURES = Path(__file__).parent.parent.parent.parent / "fixtures"


class _LazyModule:
    """Import a provider SDK on first use: google.genai, anthropic and openai cost ~3 s to import, and
    every xdist worker would pay it just to collect this file."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str):
        return getattr(importlib.import_module(self._name), attr)


anthropic = _LazyModule("anthropic")
openai = _LazyModule("openai")
openai_responses = _LazyModule("openai.types.responses")
gerrors = _LazyModule("google.genai.errors")
gtypes = _LazyModule("google.genai.types")


def _load(name: str) -> dict | list:
    return json.loads((FIXTURES / name).read_text())


class TestMakeCuratorDispatch:
    """`make_curator` is the whole subject here — table-tested across every accepted provider name."""

    @pytest.mark.parametrize(
        ("provider", "kwargs", "expected_type"),
        [
            ("anthropic", {"api_key": "sk-ant-test"}, AnthropicCurator),
            ("openai", {"api_key": "sk-test"}, OpenAICurator),
            ("openai_compatible", {"base_url": "http://localhost:11434/v1"}, OpenAICompatibleCurator),
            ("openai-compatible", {"base_url": "http://localhost:11434/v1"}, OpenAICompatibleCurator),
            ("local", {"base_url": "http://localhost:11434/v1"}, OpenAICompatibleCurator),
            ("google", {"api_key": "AIzaTest"}, GoogleCurator),
            ("none", {}, NullCurator),
            ("null", {}, NullCurator),
            ("", {}, NullCurator),
        ],
    )
    def test_resolves_every_accepted_provider_name(self, provider, kwargs, expected_type):
        curator = make_curator(provider, **kwargs)

        assert isinstance(curator, expected_type)

    def test_provider_name_is_case_insensitive(self):
        assert isinstance(make_curator("ANTHROPIC", api_key="sk-ant-test"), AnthropicCurator)
        assert isinstance(
            make_curator("OpenAI_Compatible", base_url="http://localhost:11434/v1"), OpenAICompatibleCurator
        )

    def test_unknown_provider_raises_value_error(self):
        with pytest.raises(ValueError, match="unknown curator provider"):
            make_curator("bogus")


class TestListModels:
    """The model picker's list, per hosted provider. A failed read must reach the caller, which reports the
    provider as unavailable."""

    def test_anthropic_lists_the_ids_the_key_returns(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.models.list.return_value = SimpleNamespace(data=[SimpleNamespace(id="claude-haiku-4-5")])

        assert curator.list_models() == ["claude-haiku-4-5"]

    def test_a_failed_anthropic_listing_raises(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.models.list.side_effect = anthropic.APIConnectionError(
            request=httpx.Request("GET", "https://api.anthropic.com/v1/models")
        )

        with pytest.raises(anthropic.APIConnectionError):
            curator.list_models()

    def test_a_failed_anthropic_listing_reads_as_unavailable(self, monkeypatch):
        client = MagicMock()
        client.models.list.side_effect = RuntimeError("no route")
        monkeypatch.setattr(importlib.import_module("anthropic"), "Anthropic", MagicMock(return_value=client))

        choices = read_curator_models("anthropic", {"api_key": "sk-ant-test"})

        assert (choices.availability, choices.models) == ("unavailable", [])

    @pytest.mark.parametrize(
        ("ids", "expected"),
        [
            (["whisper-1", "gpt-6-luna", "o3", "text-embedding-3-small"], ["gpt-6-luna", "o3"]),
            (["house-model", "another-model"], ["another-model", "house-model"]),
        ],
        ids=["keeps the chat families", "falls back to everything when none match"],
    )
    def test_openai_filters_to_chat_models(self, ids, expected):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator._client.models.list.return_value = SimpleNamespace(data=[SimpleNamespace(id=i) for i in ids])

        assert curator.list_models() == expected

    def test_google_keeps_models_that_generate_content_and_strips_the_prefix(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.list.return_value = [
            gtypes.Model(name="models/gemini-flash-latest", supported_actions=["generateContent"]),
            gtypes.Model(name="models/text-embedding-004", supported_actions=["embedContent"]),
            gtypes.Model(name="models/gemini-pro-latest"),
        ]

        assert curator.list_models() == ["gemini-flash-latest", "gemini-pro-latest"]


class TestNullCurator:
    def test_complete_returns_empty_string_with_no_llm_call(self):
        curator = make_curator("none")

        assert curator.complete("system", "user") == ""
        assert curator.last_tokens == 0
        assert curator.supports_native_web_search is False


class TestAnthropicCurator:
    def test_recommend_web_parses_titles_and_records_tokens(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.messages.create.return_value = anthropic.types.Message.model_validate(
            _load("curator_anthropic_recommend_web.json")
        )
        seeds = [Seed(tmdb_id=1, title="Arrival", media_type=MediaType.MOVIE, weight=1.0)]

        titles = curator.recommend_web(make_profile(), seeds, k=5)

        assert titles == [
            {"title": "The Wild Robot", "year": 2024, "media": "movie"},
            {"title": "Severance", "year": 2022, "media": "show"},
        ]
        assert curator.last_tokens == 612 + 143
        assert curator.last_output_tokens == 143

    def test_recommend_web_sends_the_rows_guidance_in_its_system_prompt(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.messages.create.return_value = anthropic.types.Message.model_validate(
            _load("curator_anthropic_recommend_web.json")
        )

        curator.recommend_web(make_profile(), [], k=5, guidance=Guidance(extra="Nothing aimed at kids."))

        system = curator._client.messages.create.call_args.kwargs["system"]
        assert "The server owner adds, for this row: Nothing aimed at kids." in system

    def test_recommend_web_raises_curator_error_on_api_error(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator.last_tokens = 4242  # an earlier call's count, which a failed call must not report as its own
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        curator._client.messages.create.side_effect = anthropic.APIConnectionError(request=request)

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)
        assert curator.last_tokens == 0

    def test_complete_returns_joined_text_and_records_tokens(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.messages.create.return_value = anthropic.types.Message.model_validate(
            _load("curator_anthropic_complete.json")
        )

        text = curator.complete("system", "user")

        assert text == "Based on the articles, I'd recommend The Wild Robot and Severance for their next watch."
        assert curator.last_tokens == 340 + 27
        assert curator.last_output_tokens == 27

    def test_complete_passes_max_tokens_when_given_and_keeps_2048_otherwise(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator._client.messages.create.return_value = anthropic.types.Message.model_validate(
            _load("curator_anthropic_complete.json")
        )

        curator.complete("system", "user")
        assert curator._client.messages.create.call_args.kwargs["max_tokens"] == 2048
        curator.complete("system", "user", max_tokens=8000)
        assert curator._client.messages.create.call_args.kwargs["max_tokens"] == 8000

    def test_complete_raises_curator_error_on_api_error(self):
        curator = make_curator("anthropic", api_key="sk-ant-test")
        curator._client = MagicMock()
        curator.last_tokens = 4242
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        curator._client.messages.create.side_effect = anthropic.APIConnectionError(request=request)

        with pytest.raises(CuratorError):
            curator.complete("system", "user")
        assert curator.last_tokens == 0

    def test_missing_extra_raises_import_error_naming_it(self, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name == "anthropic":
                raise ImportError("no module named anthropic")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", blocked)

        with pytest.raises(ImportError, match=r"shortlist\[anthropic\]"):
            AnthropicCurator(api_key="sk-ant-test")


class TestOpenAIReasoningEffort:
    """Every gpt from 5 on reasons at `medium` by default; the nightly path turns it down."""

    @staticmethod
    def _curator(model: str):
        curator = make_curator("openai", api_key="sk-test", model=model)
        curator._client = MagicMock()
        curator._client.responses.create.return_value = openai_responses.Response.model_validate(
            _load("curator_openai_responses_web_search.json")
        )
        curator._client.chat.completions.create.return_value = openai.types.chat.ChatCompletion.model_validate(
            _load("curator_openai_chat_completion.json")
        )
        return curator

    @pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.2-sol", "gpt-5.4-mini", "gpt-5.6-terra", "gpt-10-luna"])
    def test_web_search_runs_at_effort_low_because_at_none_it_never_stops_searching(self, model: str):
        # Measured live for #198: effort "none" with the web_search tool loops until the request times out.
        curator = self._curator(model)
        curator.recommend_web(make_profile(), [], k=5)
        assert curator._client.responses.create.call_args.kwargs["reasoning"] == {"effort": "low"}

    @pytest.mark.parametrize(
        ("model", "effort"),
        [
            ("gpt-6-luna", "none"),
            ("gpt-6.1-terra", "none"),
            ("gpt-5.4-mini-2026-03-17", "none"),
            ("gpt-5.5", "none"),
            # These answer "none" with a 400, and a bounded run never retries.
            ("gpt-6-astra", "low"),
            ("gpt-6.2-sol", "low"),
            ("gpt-5.3-codex", "low"),
            ("gpt-5-mini", "low"),
        ],
    )
    def test_a_plain_completion_sends_the_lowest_effort_the_model_takes(self, model: str, effort: str):
        curator = self._curator(model)
        curator.complete("system", "user")
        assert curator._client.chat.completions.create.call_args.kwargs["reasoning_effort"] == effort
        curator.ping()
        assert curator._client.chat.completions.create.call_args.kwargs["reasoning_effort"] == effort

    @pytest.mark.parametrize(
        "model",
        ["gpt-4o-mini", "gpt-4.1-mini", "gpt-5.2-pro", "gpt-5.2-chat-latest", "gpt-5-search-api", "chatgpt-4o-latest"],
    )
    def test_other_models_send_no_reasoning_parameter(self, model: str):
        curator = self._curator(model)
        curator.recommend_web(make_profile(), [], k=5)
        curator.complete("system", "user")
        assert "reasoning" not in curator._client.responses.create.call_args.kwargs
        assert "reasoning_effort" not in curator._client.chat.completions.create.call_args.kwargs

    def test_a_400_naming_reasoning_is_remembered_and_the_call_is_retried_without_it(self):
        curator = self._curator("gpt-6-luna")
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        rejected = openai.BadRequestError(
            "Unsupported parameter: 'reasoning.effort'",
            response=httpx.Response(400, request=request),
            body=None,
        )
        ok = curator._client.responses.create.return_value
        curator._client.responses.create.side_effect = [rejected, ok, ok]

        assert curator.recommend_web(make_profile(), [], k=5)
        assert curator.recommend_web(make_profile(), [], k=5)

        sent = [c.kwargs for c in curator._client.responses.create.call_args_list]
        assert ["reasoning" in kw for kw in sent] == [True, False, False]

    @staticmethod
    def _bad_request(message: str) -> openai.BadRequestError:
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        return openai.BadRequestError(message, response=httpx.Response(400, request=request), body=None)

    def test_complete_retries_once_without_reasoning_effort_and_logs_a_warning(self):
        curator = self._curator("gpt-6-luna")
        ok = curator._client.chat.completions.create.return_value
        curator._client.chat.completions.create.side_effect = [
            self._bad_request("Unsupported parameter: 'reasoning_effort' is not supported with this model"),
            ok,
        ]
        with captured_logs("WARNING") as records:
            assert curator.complete("system", "user")

        sent = [c.kwargs for c in curator._client.chat.completions.create.call_args_list]
        assert ["reasoning_effort" in kw for kw in sent] == [True, False]
        assert curator._reasoning_supported is False
        assert any("gpt-6-luna" in r["message"] and "default effort" in r["message"] for r in records)

    def test_ping_retries_once_without_reasoning_effort(self):
        curator = self._curator("gpt-6-luna")
        ok = curator._client.chat.completions.create.return_value
        curator._client.chat.completions.create.side_effect = [
            self._bad_request("Invalid value for 'reasoning_effort': 'none'"),
            ok,
        ]

        curator.ping()

        sent = [c.kwargs for c in curator._client.chat.completions.create.call_args_list]
        assert ["reasoning_effort" in kw for kw in sent] == [True, False]
        assert curator._reasoning_supported is False

    def test_a_400_that_does_not_name_the_parameter_raises_and_keeps_sending_it(self):
        curator = self._curator("gpt-6-luna")
        curator._client.chat.completions.create.side_effect = self._bad_request(
            "Your request was rejected because the reasoning in the prompt violates our content policy"
        )

        with pytest.raises(openai.BadRequestError):
            curator.ping()

        assert curator._reasoning_supported is True
        assert curator._client.chat.completions.create.call_count == 1

    def test_a_guarded_call_never_retries_without_reasoning(self):
        curator = OpenAICurator(
            api_key="sk-test",
            model="gpt-6-luna",
            call_guard=lambda _call: contextlib.nullcontext(),
        )
        curator._client = MagicMock()
        curator._client.responses.create.side_effect = openai.BadRequestError(
            "Unsupported parameter: 'reasoning.effort'",
            response=httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
            body=None,
        )

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.responses.create.call_count == 1
        assert curator._reasoning_supported is True

    def test_openai_compatible_serving_a_gpt_6_name_gets_no_reasoning_parameter(self):
        curator = make_curator(
            "openai_compatible", api_key="sk-test", model="gpt-6-something", base_url="http://localhost:8080/v1"
        )
        curator._client = MagicMock()
        curator._client.chat.completions.create.return_value = openai.types.chat.ChatCompletion.model_validate(
            _load("curator_openai_chat_completion.json")
        )

        curator.complete("system", "user")
        curator.ping()

        for call in curator._client.chat.completions.create.call_args_list:
            assert "reasoning_effort" not in call.kwargs


class TestOpenAISearchCap:
    """Nothing else bounds what a web search costs, so every gpt from version 5 on carries a cap (#198)."""

    _curator = staticmethod(TestOpenAIReasoningEffort._curator)

    @pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-5.4-mini", "gpt-6-pro", "gpt-6-chat-latest"])
    def test_a_reasoning_model_is_capped_at_three_searches(self, model: str):
        curator = self._curator(model)
        curator.recommend_web(make_profile(), [], k=5)
        assert curator._client.responses.create.call_args.kwargs["max_tool_calls"] == 3

    def test_the_cap_stays_once_reasoning_effort_was_rejected(self):
        curator = self._curator("gpt-6.1-terra")
        curator._reasoning_supported = False

        curator.recommend_web(make_profile(), [], k=5)

        kwargs = curator._client.responses.create.call_args.kwargs
        assert "reasoning" not in kwargs
        assert kwargs["max_tool_calls"] == 3

    @pytest.mark.parametrize("model", ["gpt-4o-mini", "gpt-4.1-mini"])
    def test_other_models_send_no_search_cap(self, model: str):
        curator = self._curator(model)
        curator.recommend_web(make_profile(), [], k=5)
        assert "max_tool_calls" not in curator._client.responses.create.call_args.kwargs


class TestOpenAICurator:
    def test_recommend_web_parses_titles_and_records_tokens(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator._client.responses.create.return_value = openai_responses.Response.model_validate(
            _load("curator_openai_responses_web_search.json")
        )

        titles = curator.recommend_web(make_profile(), [], k=5)

        assert titles == [
            {"title": "The Wild Robot", "year": 2024, "media": "movie"},
            {"title": "Severance", "year": 2022, "media": "show"},
        ]
        assert curator.last_tokens == 636
        assert curator.last_output_tokens == 96

    def test_recommend_web_sends_the_rows_guidance_in_its_system_prompt(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator._client.responses.create.return_value = openai_responses.Response.model_validate(
            _load("curator_openai_responses_web_search.json")
        )

        curator.recommend_web(make_profile(), [], k=5, guidance=Guidance(extra="Nothing aimed at kids."))

        system = curator._client.responses.create.call_args.kwargs["instructions"]
        assert "The server owner adds, for this row: Nothing aimed at kids." in system

    def test_recommend_web_raises_curator_error_on_api_error(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator.last_tokens = 4242
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        curator._client.responses.create.side_effect = openai.APIConnectionError(request=request)

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)
        assert curator.last_tokens == 0

    @staticmethod
    def _no_answer(kind: str) -> Exception:
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        if kind == "timeout":
            return openai.APITimeoutError(request=request)
        if kind == "connection":
            return openai.APIConnectionError(request=request)
        status = {"rate limit": 429, "server error": 503}[kind]
        error = openai.RateLimitError if status == 429 else openai.InternalServerError
        return error(kind, response=httpx.Response(status, request=request), body=None)

    @pytest.mark.parametrize("kind", ["timeout", "connection", "rate limit", "server error"])
    def test_a_request_that_got_no_answer_is_not_read_as_a_rejected_schema(self, kind: str):
        """It was: each one was retried without the schema, which doubled a timeout's requests (and
        the searches they pay for) and left the schema off for the rest of the run (#198)."""
        curator = make_curator("openai", api_key="sk-test", model="gpt-4o-mini")
        curator._client = MagicMock()
        curator._client.responses.create.side_effect = self._no_answer(kind)

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.responses.create.call_count == 1
        assert curator._schema_supported is True

    @pytest.mark.parametrize(
        ("error_name", "status"),
        [("AuthenticationError", 401), ("PermissionDeniedError", 403), ("NotFoundError", 404)],
    )
    def test_a_refused_key_or_unknown_model_is_not_read_as_a_rejected_schema(self, error_name: str, status: int):
        curator = make_curator("openai", api_key="sk-test", model="gpt-4o-mini")
        curator._client = MagicMock()
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        curator._client.responses.create.side_effect = getattr(openai, error_name)(
            "refused", response=httpx.Response(status, request=request), body=None
        )

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.responses.create.call_count == 1
        assert curator._schema_supported is True

    def test_a_request_rejected_both_ways_leaves_the_schema_on(self):
        """A 400 about one person's request must not turn the schema off for everyone after them."""
        curator = make_curator("openai", api_key="sk-test", model="gpt-4o-mini")
        curator._client = MagicMock()
        curator._client.responses.create.side_effect = TestOpenAIReasoningEffort._bad_request("prompt is too long")

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.responses.create.call_count == 2
        assert curator._schema_supported is True

    def test_a_rejected_request_is_still_retried_without_the_schema(self):
        curator = make_curator("openai", api_key="sk-test", model="gpt-4o-mini")
        curator._client = MagicMock()
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        curator._client.responses.create.side_effect = [
            openai.BadRequestError(
                "Invalid parameter: 'text.format' is not supported with this model",
                response=httpx.Response(400, request=request),
                body=None,
            ),
            openai_responses.Response.model_validate(_load("curator_openai_responses_web_search.json")),
        ]

        assert curator.recommend_web(make_profile(), [], k=5)

        sent = [call.kwargs for call in curator._client.responses.create.call_args_list]
        assert ["text" in kwargs for kwargs in sent] == [True, False]
        assert curator._schema_supported is False

    def test_complete_returns_message_content_and_records_tokens(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator._client.chat.completions.create.return_value = openai.types.chat.ChatCompletion.model_validate(
            _load("curator_openai_chat_completion.json")
        )

        text = curator.complete("system", "user")

        assert text == "Based on the articles, I'd recommend The Wild Robot and Severance."
        assert curator.last_tokens == 228
        assert curator.last_output_tokens == 18
        call_kwargs = curator._client.chat.completions.create.call_args.kwargs
        assert call_kwargs["model"] == OPENAI_DEFAULT_MODEL

    def test_complete_sends_max_completion_tokens_only_when_given(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator._client.chat.completions.create.return_value = openai.types.chat.ChatCompletion.model_validate(
            _load("curator_openai_chat_completion.json")
        )

        curator.complete("system", "user")
        sent = curator._client.chat.completions.create.call_args.kwargs
        assert "max_completion_tokens" not in sent and "max_tokens" not in sent
        curator.complete("system", "user", max_tokens=8000)
        sent = curator._client.chat.completions.create.call_args.kwargs
        assert sent["max_completion_tokens"] == 8000
        assert "max_tokens" not in sent

    def test_complete_raises_curator_error_on_api_error(self):
        curator = make_curator("openai", api_key="sk-test")
        curator._client = MagicMock()
        curator.last_tokens = 4242
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        curator._client.chat.completions.create.side_effect = openai.APIConnectionError(request=request)

        with pytest.raises(CuratorError):
            curator.complete("system", "user")
        assert curator.last_tokens == 0


class TestOpenAICompatibleCurator:
    """The back-compat home for ollama/local/openai-compatible — see make_curator's alias comment."""

    def test_requires_base_url(self):
        with pytest.raises(ValueError, match="base URL"):
            OpenAICompatibleCurator(base_url="")

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("http://localhost:11434", "http://localhost:11434/v1"),
            ("http://localhost:11434/", "http://localhost:11434/v1"),
            ("http://localhost:8080/v1", "http://localhost:8080/v1"),
            ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1"),
        ],
    )
    def test_normalize_base_url(self, raw, expected):
        assert normalize_base_url(raw) == expected

    @staticmethod
    def _models_client(fixture: str = "curator_openai_compatible_models.json") -> MagicMock:
        client = MagicMock()
        client.models.list.return_value = SimpleNamespace(
            data=[openai.types.Model.model_validate(m) for m in _load(fixture)]
        )
        return client

    def test_send_model_skips_embedding_models_and_resolves_the_first_chat_model(self):
        curator = make_curator("openai_compatible", base_url="http://localhost:11434/v1")
        curator._client = self._models_client()

        resolved = curator._send_model()

        assert resolved == "llama3.3"
        assert curator._model == "llama3.3"  # remembered — not re-resolved on the next call

    def test_list_models_is_unfiltered_unlike_the_openai_parent(self):
        # The inherited OpenAICurator.list_models() keeps only gpt-/o1-/o3-/o4-/chatgpt families,
        # which would hide every model on a local server. The compatible override must not filter.
        curator = make_curator("openai_compatible", base_url="http://localhost:11434/v1")
        curator._client = self._models_client()

        assert curator.list_models() == ["bge-m3", "llama3.3", "nomic-embed-text"]

    def test_complete_sends_the_resolved_model_and_records_tokens(self):
        curator = make_curator("openai_compatible", base_url="http://localhost:11434/v1")
        curator._client = self._models_client()
        curator._client.chat.completions.create.return_value = openai.types.chat.ChatCompletion.model_validate(
            _load("curator_openai_chat_completion.json")
        )

        text = curator.complete("system", "user")

        assert text == "Based on the articles, I'd recommend The Wild Robot and Severance."
        assert curator.last_tokens == 228
        assert curator.last_output_tokens == 18
        call_kwargs = curator._client.chat.completions.create.call_args.kwargs
        assert call_kwargs["model"] == "llama3.3"  # resolved off the server's model list, not OpenAI's default

    @pytest.mark.parametrize(
        ("account", "says"),
        [
            ({"is_free_tier": False}, "OpenRouter is connected."),
            (
                {"is_free_tier": True},
                "OpenRouter is connected, but the account has no credit yet. Add some on openrouter.ai to use it.",
            ),
        ],
    )
    @respx.mock
    def test_ping_asks_openrouter_about_the_key(self, account: dict, says: str):
        asked = respx.get("https://openrouter.ai/api/v1/key").respond(200, json={"data": account})
        curator = make_curator("openai_compatible", api_key="sk-or-v1-x", base_url="https://openrouter.ai/api/v1")

        assert curator.ping() == says
        assert asked.calls.last.request.headers["Authorization"] == "Bearer sk-or-v1-x"

    @respx.mock
    def test_ping_fails_for_a_key_openrouter_refuses_though_it_lists_models_to_anybody(self):
        respx.get("https://openrouter.ai/api/v1/models").respond(200, json={"data": []})
        respx.get("https://openrouter.ai/api/v1/key").respond(
            401, json={"error": {"message": "User not found.", "code": 401}}
        )
        curator = make_curator("openai_compatible", api_key="sk-or-v1-x", base_url="https://openrouter.ai/api/v1")

        with pytest.raises(openai.AuthenticationError):
            curator.ping()

    def test_ping_checks_the_context_window_of_the_model_it_would_send_when_none_is_chosen(self, monkeypatch):
        seen: list[str] = []
        monkeypatch.setattr(
            openai_compatible_module, "ollama_context_warning", lambda _url, model: seen.append(model) or None
        )
        curator = make_curator("openai_compatible", base_url="http://localhost:11434/v1")
        curator._client = self._models_client()

        curator.ping()

        assert seen == ["llama3.3"]

    def test_a_configured_model_that_is_openais_default_name_is_sent_as_chosen(self):
        curator = make_curator("openai_compatible", base_url="http://llm.test/v1", model=OPENAI_DEFAULT_MODEL)
        curator._client = self._models_client()

        assert curator._send_model() == OPENAI_DEFAULT_MODEL
        curator._client.models.list.assert_not_called()

    def test_no_model_is_named_when_none_is_chosen_and_the_server_cannot_be_listed(self):
        curator = make_curator("openai_compatible", base_url="http://llm.test/v1")
        curator._client = MagicMock()
        curator._client.models.list.side_effect = openai.APIConnectionError(
            request=httpx.Request("GET", "http://llm.test/v1/models")
        )

        assert curator._send_model() == ""

    def test_send_model_falls_back_to_the_only_model_when_nothing_chat_capable_is_available(self):
        curator = make_curator("openai_compatible", base_url="http://localhost:11434/v1")
        curator._client = MagicMock()
        curator._client.models.list.return_value = SimpleNamespace(
            data=[
                openai.types.Model.model_validate(
                    {"id": "nomic-embed-text", "created": 1, "object": "model", "owned_by": "x"}
                )
            ]
        )

        resolved = curator._send_model()

        assert resolved == "nomic-embed-text"  # nothing chat-capable — sends the only model there is

    @respx.mock
    @pytest.mark.parametrize(("window", "warns"), [(8192, True), (16384, False)])
    def test_ollama_warns_for_any_window_below_the_size_it_tells_the_owner_to_set(self, window, warns):
        # The largest AI web search prompt plus its reply is about 10,000 tokens, so 8,192 does not fit it.
        root = "http://ollama.test:11434"
        running = _load("ollama_api_ps.json")
        running["models"][0]["context_length"] = window
        respx.get(f"{root}/api/version").respond(json=_load("ollama_api_version.json"))
        respx.get(f"{root}/api/ps").respond(json=running)

        warning = openai_compatible_module.ollama_context_warning(f"{root}/v1", running["models"][0]["name"])

        assert (warning is not None) is warns
        if warns:
            assert "8,192" in warning and "about 10,000" in warning and "OLLAMA_CONTEXT_LENGTH=16384" in warning


@pytest.mark.parametrize(
    ("provider", "kwargs"),
    [
        ("openai", {"api_key": "sk-test"}),
        ("anthropic", {"api_key": "sk-ant-test"}),
        ("openai_compatible", {"base_url": "https://openrouter.ai/api/v1"}),
    ],
)
def test_a_stalled_paid_request_is_sent_twice_at_most(provider, kwargs):
    # The SDKs re-send a timed-out request, so each retry is another full wait and maybe another bill.
    assert make_curator(provider, **kwargs)._client.max_retries == 1


class TestGoogleCurator:
    def test_recommend_web_parses_titles_and_records_tokens(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(
            _load("curator_google_generate_content_web.json")
        )

        titles = curator.recommend_web(make_profile(), [], k=5)

        assert titles == [
            {"title": "The Wild Robot", "year": 2024, "media": "movie"},
            {"title": "Severance", "year": 2022, "media": "show"},
        ]
        assert curator.last_tokens == 380
        assert curator.last_output_tokens == 80

    def test_recommend_web_sends_the_rows_guidance_in_its_system_prompt(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(
            _load("curator_google_generate_content_web.json")
        )

        curator.recommend_web(make_profile(), [], k=5, guidance=Guidance(extra="Nothing aimed at kids."))

        system = curator._client.models.generate_content.call_args.kwargs["config"].system_instruction
        assert "The server owner adds, for this row: Nothing aimed at kids." in system

    @pytest.mark.parametrize(("queries", "says_from_memory"), [(["what to watch next"], False), ([], True)])
    def test_says_so_when_gemini_answered_without_searching(self, queries, says_from_memory):
        payload = _load("curator_google_generate_content_web.json")
        payload["candidates"][0]["grounding_metadata"] = {"web_search_queries": queries}
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(payload)

        with captured_logs("INFO") as records:
            curator.recommend_web(make_profile(), [], k=5)

        assert any("from its own knowledge" in r["message"] for r in records) is says_from_memory

    @pytest.mark.parametrize(
        "make_error",
        [
            lambda: httpx.ReadTimeout("timed out"),
            lambda: httpx.ConnectError("connection refused"),
            lambda: gerrors.ClientError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}}),
            lambda: gerrors.ServerError(503, {"error": {"status": "UNAVAILABLE"}}),
        ],
        ids=["timeout", "connection", "rate limit", "server error"],
    )
    def test_a_request_that_got_no_answer_is_not_read_as_a_rejected_schema(self, make_error):
        """The same misreading as OpenAI's (#198): a second full call, and the schema off for the run."""
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.side_effect = make_error()

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.models.generate_content.call_count == 1
        assert curator._schema_supported is True

    @pytest.mark.parametrize("code", [401, 403, 404])
    def test_a_refused_key_or_unknown_model_is_not_read_as_a_rejected_schema(self, code: int):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.side_effect = gerrors.ClientError(code, {"error": {"status": "DENIED"}})

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.models.generate_content.call_count == 1
        assert curator._schema_supported is True

    def test_a_request_rejected_both_ways_leaves_the_schema_on(self):
        """A 400 about one person's request must not turn the schema off for everyone after them."""
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.side_effect = gerrors.ClientError(
            400, {"error": {"status": "INVALID_ARGUMENT"}}
        )

        with pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)

        assert curator._client.models.generate_content.call_count == 2
        assert curator._schema_supported is True

    def test_a_rejected_request_is_still_retried_without_the_schema(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.side_effect = [
            gerrors.ClientError(400, {"error": {"status": "INVALID_ARGUMENT"}}),
            MagicMock(text='[{"title": "Silo", "year": 2023, "media": "show"}]', usage_metadata=None),
        ]

        assert curator.recommend_web(make_profile(), [], k=5)[0]["title"] == "Silo"

        configs = [call.kwargs["config"] for call in curator._client.models.generate_content.call_args_list]
        assert [config.response_schema is not None for config in configs] == [True, False]
        assert curator._schema_supported is False

    def test_recommend_web_logs_only_the_exception_type_never_the_message(self):
        """google.py's comment: the google-genai error text can carry the API key (`?key=AIza...`),
        so only `type(e).__name__` may be logged — never `e` itself."""
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator.last_tokens = 4242
        curator._client.models.generate_content.side_effect = RuntimeError("boom ?key=AIzaSyDSECRETVALUE")
        with captured_logs("WARNING") as records, pytest.raises(CuratorError):
            curator.recommend_web(make_profile(), [], k=5)
        captured = "".join(r["message"] for r in records)
        assert curator.last_tokens == 0
        assert "AIzaSyDSECRETVALUE" not in captured
        assert "RuntimeError" in captured

    def test_complete_returns_text_and_records_tokens(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(
            _load("curator_google_generate_content_complete.json")
        )

        text = curator.complete("system", "user")

        assert text == "Based on the articles, I'd recommend The Wild Robot and Severance."
        assert curator.last_tokens == 164
        assert curator.last_output_tokens == 14

    def test_complete_sets_max_output_tokens_only_when_given(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(
            _load("curator_google_generate_content_complete.json")
        )

        curator.complete("system", "user")
        config = curator._client.models.generate_content.call_args.kwargs["config"]
        assert config == {"system_instruction": "system"}
        curator.complete("system", "user", max_tokens=8000)
        config = curator._client.models.generate_content.call_args.kwargs["config"]
        assert config["max_output_tokens"] == 8000
        assert config["system_instruction"] == "system"

    def test_thinking_tokens_count_as_output(self):
        # The default `gemini-flash-latest` is a thinking model: Google bills its thinking at the output rate
        # but reports it in `thoughts_token_count`, apart from the reply's `candidates_token_count`. The
        # hand-written fixture above has no thinking count, so one is added here.
        payload = _load("curator_google_generate_content_complete.json")
        payload["usage_metadata"] = {
            "prompt_token_count": 150,
            "candidates_token_count": 14,
            "thoughts_token_count": 200,
            "total_token_count": 364,
        }
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator._client.models.generate_content.return_value = gtypes.GenerateContentResponse.model_validate(payload)

        curator.complete("system", "user")

        assert curator.last_tokens == 364
        assert curator.last_output_tokens == 14 + 200

    def test_complete_logs_only_the_exception_type_never_the_message(self):
        curator = make_curator("google", api_key="AIzaTest")
        curator._client = MagicMock()
        curator.last_tokens = 4242
        curator._client.models.generate_content.side_effect = RuntimeError("boom ?key=AIzaSyDSECRETVALUE")
        with captured_logs("WARNING") as records, pytest.raises(CuratorError):
            curator.complete("system", "user")
        captured = "".join(r["message"] for r in records)
        assert curator.last_tokens == 0
        assert "AIzaSyDSECRETVALUE" not in captured
        assert "RuntimeError" in captured


def _failing_call(provider: str, method: str):
    """A curator of ``provider`` whose SDK raises on ``method``'s request, and the call that makes it."""
    curator = make_curator(provider, api_key="sk-test")
    curator._client = MagicMock()
    for request in (
        curator._client.messages.create,
        curator._client.responses.create,
        curator._client.chat.completions.create,
        curator._client.models.generate_content,
    ):
        if provider == "google":
            request.side_effect = httpx.ConnectError("refused")
        else:
            sdk = importlib.import_module(provider)
            request.side_effect = sdk.APIConnectionError(request=httpx.Request("POST", "https://provider.test"))
    if method == "complete":
        return curator, lambda: curator.complete("system", "user")
    return curator, lambda: curator.recommend_web(make_profile(), [], k=5)


@pytest.mark.parametrize("method", ["complete", "recommend_web"])
@pytest.mark.parametrize("provider", ["anthropic", "openai", "google"])
def test_a_failed_call_leaves_neither_count_of_an_earlier_call(provider: str, method: str):
    curator, call = _failing_call(provider, method)
    curator.last_tokens = 4242
    curator.last_output_tokens = 42

    with pytest.raises(CuratorError):
        call()

    assert (curator.last_tokens, curator.last_output_tokens) == (0, 0)


def test_a_theme_call_that_fails_after_one_that_answered_is_not_counted_as_answered():
    """The count is kept per thread, so a second curator in the same job reads what the first one left."""
    earlier = make_curator("anthropic", api_key="sk-ant-test")
    earlier._client = MagicMock()
    earlier._client.messages.create.return_value = anthropic.types.Message.model_validate(
        _load("curator_anthropic_complete.json")
    )
    earlier.complete("system", "user")
    assert earlier.last_tokens > 0
    failing, _ = _failing_call("anthropic", "complete")

    with pytest.raises(ThemeAuthorError) as failure:
        author_theme(
            brief="cosy mysteries",
            media=MediaType.MOVIE,
            curator=failing,
            tmdb=MagicMock(),
            plex=MagicMock(),
            library_index={},
        )

    assert (failure.value.answered, failure.value.tokens) == (False, 0)


def test_a_string_because_is_kept_and_anything_else_is_dropped():
    """The optional "because" field a native or snippet web search may return (#152)."""
    reply = (
        '[{"title": "A", "year": 2020, "media": "movie", "because": "Silo"},'
        ' {"title": "B", "year": 2020, "media": "movie", "because": 7},'
        ' {"title": "C", "year": 2020, "media": "movie", "because": null},'
        ' {"title": "D", "year": 2020, "media": "movie"}]'
    )
    parsed = parse_web_titles(reply, 10)
    assert parsed[0]["because"] == "Silo"
    assert all("because" not in rec for rec in parsed[1:])


@pytest.mark.parametrize(
    ("value", "configured"),
    [(None, False), ("", False), ("none", False), ("None", False), ("NULL", False), ("openai", True), ("local", True)],
)
def test_provider_configured_knows_every_spelling_of_no_provider(value, configured):
    assert provider_configured(value) is configured


@pytest.mark.parametrize(
    ("provider", "searches"),
    [
        ("anthropic", True),
        ("OpenAI", True),
        ("google", True),
        ("openai_compatible", False),
        (None, False),
        ("made-up", False),
    ],
)
def test_supports_native_web_search_reads_the_curator_class(provider, searches):
    assert supports_native_web_search(provider) is searches

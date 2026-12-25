"""Focused boundary tests for bounded provider calls.

These tests deliberately assert the request fields owned by Shortlist and that a denied call never
reaches an SDK or HTTP transport.
"""

from __future__ import annotations

import base64
import importlib
import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.clients.search import (
    EXA_SEARCH_URL,
    KEENABLE_PUBLIC_SEARCH_URL,
    KEENABLE_SEARCH_URL,
    ExaClient,
    KeenableClient,
    SearxngClient,
)
from shortlist.engine.curator import make_curator
from shortlist.engine.curator.base import CuratorError
from shortlist.engine.provider_calls import ProviderCall, ProviderCallControls, ProviderCallRefused, provider_call
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.poster_service import PosterStudio, _GoogleArtist, _OpenAIArtist
from tests.conftest import make_profile
from tests.db_helpers import disposing_engine


class Denied(ProviderCallRefused):
    """Raised by the test guard before a paid call is allowed to leave the process."""


def _controls(*, allow_provider_managed_search: bool = False, guard=None) -> ProviderCallControls:
    if guard is None:

        @contextmanager
        def guard(_call: ProviderCall):
            yield

    return ProviderCallControls(
        guard=guard,
        max_output_tokens=123,
        max_native_tool_uses=2,
        allow_provider_managed_search=allow_provider_managed_search,
    )


def _recording_guard(calls: list[ProviderCall]):
    @contextmanager
    def guard(call: ProviderCall) -> None:
        calls.append(call)
        yield

    return guard


def _denying_guard(error: Exception):
    """A guard that refuses every call by raising ``error`` before the request can start."""

    @contextmanager
    def guard(_call: ProviderCall):
        raise error
        yield

    return guard


@pytest.fixture
def sessions(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        factory = make_session_factory(engine)
        yield factory


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_guard_only_controls_keep_normal_configured_request_defaults(provider):
    from shortlist.engine.curator.anthropic import AnthropicCurator
    from shortlist.engine.curator.google import GoogleCurator
    from shortlist.engine.curator.openai import OpenAICurator

    calls: list[ProviderCall] = []
    controls = ProviderCallControls(guard=_recording_guard(calls), allow_provider_managed_search=True)
    constructors = {"openai": OpenAICurator, "anthropic": AnthropicCurator, "google": GoogleCurator}
    curator = constructors[provider](api_key="fake-key", model="configured-test-model", provider_controls=controls)
    curator._client = MagicMock()
    answer = '[{"title":"Silo","year":2023,"media":"show"}]'
    if provider == "openai":
        curator._client.base_url = "https://api.openai.com/v1"
        request = curator._client.responses.create
        request.return_value = SimpleNamespace(output_text=answer, usage=None)
    elif provider == "anthropic":
        curator._client.base_url = "https://api.anthropic.com"
        request = curator._client.messages.create
        request.return_value = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=answer)],
            usage=SimpleNamespace(input_tokens=1, output_tokens=2),
        )
    else:
        request = curator._client.models.generate_content
        request.return_value = SimpleNamespace(text=answer, usage_metadata=None)

    titles = curator.recommend_web(make_profile(), [], k=1)
    assert len(titles) == 1 and titles[0]["title"] == "Silo"
    request.assert_called_once()
    kwargs = request.call_args.kwargs
    assert kwargs["model"] == "configured-test-model"
    if provider == "openai":
        assert "max_output_tokens" not in kwargs and "max_tool_calls" not in kwargs
        assert kwargs["tools"] == [{"type": "web_search", "search_context_size": "high"}]
    elif provider == "anthropic":
        assert kwargs["max_tokens"] == 2048
        assert kwargs["tools"][0]["max_uses"] == 5
    else:
        assert kwargs["config"].max_output_tokens is None
        assert any(tool.google_search is not None for tool in kwargs["config"].tools)
    assert len(calls) == 1
    assert (calls[0].kind, calls[0].provider, calls[0].model) == ("native_search", provider, "configured-test-model")
    assert (
        calls[0].destination
        == {
            "openai": "https://api.openai.com/v1",
            "anthropic": "https://api.anthropic.com",
            "google": "https://generativelanguage.googleapis.com",
        }[provider]
    )
    assert calls[0].output_tokens == (2048 if provider == "anthropic" else None)
    assert calls[0].native_tool_uses == (5 if provider == "anthropic" else None)


def test_openai_native_call_is_capped_and_guarded():
    from shortlist.engine.curator.openai import OpenAICurator

    calls: list[ProviderCall] = []
    curator = OpenAICurator(api_key="sk-test", provider_controls=_controls(guard=_recording_guard(calls)))
    curator._client = MagicMock()
    curator._client.base_url = "https://api.openai.com/v1"
    curator._client.responses.create.return_value = SimpleNamespace(
        output_text='[{"title":"Silo","year":2023,"media":"show"}]',
        usage=SimpleNamespace(total_tokens=10, output_tokens=4),
    )

    assert curator.recommend_web(make_profile(), [], k=1)
    kwargs = curator._client.responses.create.call_args.kwargs
    assert kwargs["max_output_tokens"] == 123
    assert kwargs["max_tool_calls"] == 2
    assert calls[0].kind == "native_search"
    assert calls[0].provider == "openai"
    assert calls[0].model == curator._model
    assert calls[0].destination == "https://api.openai.com/v1"


def test_anthropic_native_uses_the_lower_of_provider_and_control_limits():
    from shortlist.engine.curator.anthropic import AnthropicCurator

    calls: list[ProviderCall] = []
    curator = AnthropicCurator(api_key="sk-ant-test", provider_controls=_controls(guard=_recording_guard(calls)))
    curator._client = MagicMock()
    curator._client.base_url = "https://api.anthropic.com"
    curator._client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text='[{"title":"Silo","year":2023,"media":"show"}]')],
        usage=SimpleNamespace(input_tokens=1, output_tokens=2),
    )

    assert curator.recommend_web(make_profile(), [], k=1)
    kwargs = curator._client.messages.create.call_args.kwargs
    assert kwargs["max_tokens"] == 123
    assert kwargs["tools"][0]["max_uses"] == 2
    assert calls[0].kind == "native_search"
    assert calls[0].destination == "https://api.anthropic.com"


def test_google_native_is_denied_before_network_when_provider_search_is_not_allowed():
    from shortlist.engine.curator.google import GoogleCurator

    calls: list[ProviderCall] = []
    curator = GoogleCurator(api_key="AIzaTest", provider_controls=_controls(guard=_recording_guard(calls)))
    curator._client = MagicMock()

    with pytest.raises(ProviderCallRefused, match="provider-managed search"):
        curator.recommend_web(make_profile(), [], k=1)
    curator._client.models.generate_content.assert_not_called()
    assert calls == []


def test_google_native_can_be_explicitly_allowed_and_output_is_capped():
    from google.genai import types

    from shortlist.engine.curator.google import GoogleCurator

    calls: list[ProviderCall] = []
    curator = GoogleCurator(
        api_key="AIzaTest",
        provider_controls=_controls(allow_provider_managed_search=True, guard=_recording_guard(calls)),
    )
    curator._client = MagicMock()
    curator._client.models.generate_content.return_value = MagicMock(text="[]", usage_metadata=None)

    curator.recommend_web(make_profile(), [], k=1)
    kwargs = curator._client.models.generate_content.call_args.kwargs
    config = kwargs["config"]
    assert isinstance(config, types.GenerateContentConfig)
    assert config.max_output_tokens == 123
    assert calls[0].kind == "native_search"
    assert calls[0].native_tool_uses is None


@respx.mock
def test_exa_control_disables_retry_redirects_and_describes_destination():
    calls: list[ProviderCall] = []
    route = respx.post(EXA_SEARCH_URL).mock(
        return_value=httpx.Response(302, headers={"Location": "https://example.test/redirected"})
    )
    redirected = respx.post("https://example.test/redirected").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    with pytest.raises(httpx.HTTPStatusError):
        ExaClient("exa-key", provider_controls=_controls(guard=_recording_guard(calls))).search("q")

    assert len(route.calls) == 1
    assert len(redirected.calls) == 0
    assert calls[0].kind == "external_search"
    assert calls[0].provider == "exa"
    assert calls[0].destination == "https://api.exa.ai"


@respx.mock
def test_exa_control_disables_status_retries():
    calls: list[ProviderCall] = []
    route = respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        ExaClient("exa-key", provider_controls=_controls(guard=_recording_guard(calls))).search("q")
    assert len(route.calls) == 1


@respx.mock
@pytest.mark.parametrize("status", [302, 503])
def test_searxng_control_sends_one_request_and_refuses_a_redirect(status):
    calls: list[ProviderCall] = []
    url = "http://searx.local:8080"
    route = respx.get(f"{url}/search").mock(
        return_value=httpx.Response(status, headers={"Location": "https://example.test/x"})
    )
    redirected = respx.get("https://example.test/x").mock(return_value=httpx.Response(200, json={"results": []}))
    with pytest.raises(RuntimeError):
        SearxngClient(url, provider_controls=_controls(guard=_recording_guard(calls))).search("q")

    assert len(route.calls) == 1
    assert len(redirected.calls) == 0
    assert calls[0].kind == "external_search"
    assert calls[0].destination == url


@respx.mock
@pytest.mark.parametrize("key, url", [("", KEENABLE_PUBLIC_SEARCH_URL), ("kn-key", KEENABLE_SEARCH_URL)])
def test_keenable_control_disables_retries_and_redirects_and_describes_destination(key, url):
    calls: list[ProviderCall] = []
    route = respx.post(url).mock(return_value=httpx.Response(302, headers={"Location": "https://example.test/x"}))
    redirected = respx.post("https://example.test/x").mock(return_value=httpx.Response(200, json={"results": []}))
    with pytest.raises(RuntimeError):
        KeenableClient(key, provider_controls=_controls(guard=_recording_guard(calls))).search("q")

    assert len(route.calls) == 1
    assert len(redirected.calls) == 0
    assert calls[0].kind == "external_search"
    assert calls[0].provider == "keenable"
    assert calls[0].destination == "https://api.keenable.ai"


@respx.mock
def test_keenable_control_disables_status_retries():
    calls: list[ProviderCall] = []
    route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(RuntimeError):
        KeenableClient(provider_controls=_controls(guard=_recording_guard(calls))).search("q")
    assert len(route.calls) == 1


@respx.mock
def test_keenable_control_caps_the_result_count():
    calls: list[ProviderCall] = []
    route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": []}))
    KeenableClient(provider_controls=_controls(guard=_recording_guard(calls))).search("q", num_results=40)
    assert json.loads(route.calls.last.request.content)["max_results"] == 10


_SEARCH_CLIENTS = {
    "exa": (lambda controls: ExaClient("exa-key", provider_controls=controls), "POST", EXA_SEARCH_URL),
    "searxng": (
        lambda controls: SearxngClient("http://searx.local:8080", provider_controls=controls),
        "GET",
        "http://searx.local:8080/search",
    ),
    "keenable": (
        lambda controls: KeenableClient(provider_controls=controls),
        "POST",
        KEENABLE_PUBLIC_SEARCH_URL,
    ),
}


@respx.mock
@pytest.mark.parametrize("client", sorted(_SEARCH_CLIENTS))
def test_a_bounded_search_that_times_out_is_not_sent_again(client):
    """One admission is one request: a second attempt after a timeout could be billed twice."""
    build, method, url = _SEARCH_CLIENTS[client]
    calls: list[ProviderCall] = []
    route = respx.route(method=method, url__startswith=url).mock(side_effect=httpx.ReadTimeout("no reply"))

    with pytest.raises(httpx.ReadTimeout):
        build(_controls(guard=_recording_guard(calls))).search("q")

    assert len(route.calls) == 1
    assert len(calls) == 1


def test_openai_artist_is_one_image_call_and_guarded(monkeypatch):
    fake_openai = MagicMock()
    fake_openai.OpenAI.return_value.images.generate.return_value = MagicMock(
        data=[MagicMock(b64_json=base64.b64encode(b"IMAGE").decode())]
    )
    monkeypatch.setitem(sys.modules, "openai", fake_openai)
    calls: list[ProviderCall] = []

    assert (
        _OpenAIArtist("sk-test", provider_controls=_controls(guard=_recording_guard(calls))).render(
            title="T", subtitle="", style="", engine="ai"
        )
        == b"IMAGE"
    )
    kwargs = fake_openai.OpenAI.return_value.images.generate.call_args.kwargs
    assert kwargs["n"] == 1
    client_kwargs = fake_openai.OpenAI.call_args.kwargs
    assert client_kwargs["max_retries"] == 0
    assert client_kwargs["base_url"] == "https://api.openai.com/v1"
    assert client_kwargs["http_client"] is fake_openai.DefaultHttpxClient.return_value
    assert fake_openai.DefaultHttpxClient.call_args.kwargs == {"follow_redirects": False}
    assert calls[0].kind == "image"
    assert calls[0].destination == "https://api.openai.com/v1"


def test_google_artist_is_one_image_call_and_guarded(monkeypatch):
    fake_genai = MagicMock()
    image = MagicMock(data=base64.b64encode(b"IMAGE").decode())
    fake_genai.Client.return_value.interactions.create.return_value = MagicMock(output_image=image)
    google_pkg = MagicMock(genai=fake_genai)
    monkeypatch.setitem(sys.modules, "google", google_pkg)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    calls: list[ProviderCall] = []

    assert (
        _GoogleArtist("g-key", provider_controls=_controls(guard=_recording_guard(calls))).render(
            title="T", subtitle="", style="", engine="ai"
        )
        == b"IMAGE"
    )
    client_kwargs = fake_genai.Client.call_args.kwargs
    assert client_kwargs["vertexai"] is False
    http_options = client_kwargs["http_options"]
    assert http_options["base_url"] == "https://generativelanguage.googleapis.com"
    assert fake_genai.Client.return_value.interactions.sdk_configuration.retry_config.max_retries == 0
    assert http_options["client_args"] == {"follow_redirects": False}
    assert http_options["async_client_args"] == {"follow_redirects": False}
    assert calls[0].kind == "image"
    assert calls[0].destination == "https://generativelanguage.googleapis.com"


def test_openai_completion_uses_caller_cap_then_control_cap_then_control_default():
    from shortlist.engine.curator.openai import OpenAICurator

    curator = OpenAICurator(api_key="sk-test", provider_controls=_controls())
    curator._client = MagicMock()
    curator._client.base_url = "https://api.openai.com/v1"
    curator._client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))],
        usage=SimpleNamespace(total_tokens=1, completion_tokens=1),
    )

    curator.complete("system", "user", max_tokens=50)
    assert curator._client.chat.completions.create.call_args.kwargs["max_completion_tokens"] == 50
    curator.complete("system", "user", max_tokens=800)
    assert curator._client.chat.completions.create.call_args.kwargs["max_completion_tokens"] == 123
    curator.complete("system", "user")
    assert curator._client.chat.completions.create.call_args.kwargs["max_completion_tokens"] == 123


def test_anthropic_completion_uses_control_cap_when_caller_omits_or_exceeds_it():
    from shortlist.engine.curator.anthropic import AnthropicCurator

    curator = AnthropicCurator(api_key="sk-ant-test", provider_controls=_controls())
    curator._client = MagicMock()
    curator._client.base_url = "https://api.anthropic.com"
    curator._client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="[]")], usage=SimpleNamespace(input_tokens=1, output_tokens=1)
    )

    curator.complete("system", "user")
    assert curator._client.messages.create.call_args.kwargs["max_tokens"] == 123
    curator.complete("system", "user", max_tokens=800)
    assert curator._client.messages.create.call_args.kwargs["max_tokens"] == 123
    curator.complete("system", "user", max_tokens=50)
    assert curator._client.messages.create.call_args.kwargs["max_tokens"] == 50


def test_google_completion_always_has_control_output_cap():
    from shortlist.engine.curator.google import GoogleCurator

    curator = GoogleCurator(api_key="AIzaTest", provider_controls=_controls())
    curator._client = MagicMock()
    curator._client.models.generate_content.return_value = SimpleNamespace(text="", usage_metadata=None)

    curator.complete("system", "user")
    assert curator._client.models.generate_content.call_args.kwargs["config"]["max_output_tokens"] == 123
    curator.complete("system", "user", max_tokens=800)
    assert curator._client.models.generate_content.call_args.kwargs["config"]["max_output_tokens"] == 123
    curator.complete("system", "user", max_tokens=50)
    assert curator._client.models.generate_content.call_args.kwargs["config"]["max_output_tokens"] == 50


@pytest.mark.parametrize("provider, sdk_class", [("openai", "OpenAI"), ("anthropic", "Anthropic")])
def test_controlled_sdk_constructor_disables_retries_and_redirects(provider, sdk_class, monkeypatch):
    sdk = importlib.import_module(provider)
    monkeypatch.setattr(sdk, sdk_class, MagicMock())
    monkeypatch.setattr(sdk, "DefaultHttpxClient", MagicMock())

    make_curator(provider, api_key="fake-key", provider_controls=_controls())

    kwargs = getattr(sdk, sdk_class).call_args.kwargs
    assert kwargs["max_retries"] == 0
    assert kwargs["http_client"] is sdk.DefaultHttpxClient.return_value
    assert sdk.DefaultHttpxClient.call_args.kwargs["follow_redirects"] is False


def test_controlled_google_constructor_uses_one_attempt_and_no_redirects(monkeypatch):
    from google import genai

    from shortlist.engine.curator.google import GoogleCurator

    client = MagicMock()
    monkeypatch.setattr(genai, "Client", MagicMock(return_value=client))
    GoogleCurator(api_key="AIzaTest", provider_controls=_controls())
    http_options = genai.Client.call_args.kwargs["http_options"]
    assert http_options["retry_options"]["attempts"] == 1
    assert http_options["client_args"]["follow_redirects"] is False
    assert http_options["async_client_args"]["follow_redirects"] is False


def test_controlled_openai_native_schema_failure_does_not_make_a_second_paid_call():
    import openai

    from shortlist.engine.curator.openai import OpenAICurator

    calls: list[ProviderCall] = []
    curator = OpenAICurator(api_key="sk-test", provider_controls=_controls(guard=_recording_guard(calls)))
    curator._client = MagicMock()
    curator._client.base_url = "https://api.openai.com/v1"
    curator._client.responses.create.side_effect = openai.OpenAIError("schema rejected")

    with pytest.raises(CuratorError):
        curator.recommend_web(make_profile(), [], k=1)
    assert curator._client.responses.create.call_count == 1
    assert len(calls) == 1


def test_controlled_google_native_failure_does_not_make_a_second_paid_call():
    from shortlist.engine.curator.google import GoogleCurator

    calls: list[ProviderCall] = []
    curator = GoogleCurator(
        api_key="AIzaTest",
        provider_controls=_controls(allow_provider_managed_search=True, guard=_recording_guard(calls)),
    )
    curator._client = MagicMock()
    curator._client.models.generate_content.side_effect = RuntimeError("schema rejected")

    with pytest.raises(CuratorError):
        curator.recommend_web(make_profile(), [], k=1)
    assert curator._client.models.generate_content.call_count == 1
    assert len(calls) == 1


@pytest.mark.parametrize("method", ["complete", "recommend_web"])
@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_a_refused_call_reaches_the_caller_of_every_curator(provider: str, method: str):
    """A refusal must never read as an empty answer: the run would record the source as fine. The server's
    guard raises its own error types (a ``ValueError`` here), which arrive as the engine's refusal."""

    curator = make_curator(
        provider,
        api_key="fake-key",
        provider_controls=_controls(
            allow_provider_managed_search=True, guard=_denying_guard(ValueError("over budget"))
        ),
    )
    curator._client = MagicMock()

    with pytest.raises(ProviderCallRefused, match="over budget") as refusal:
        if method == "complete":
            curator.complete("system", "user")
        else:
            curator.recommend_web(make_profile(), [], k=1)

    assert isinstance(refusal.value.__cause__, ValueError)
    for request in (
        curator._client.responses.create,
        curator._client.chat.completions.create,
        curator._client.messages.create,
        curator._client.models.generate_content,
    ):
        request.assert_not_called()


def test_an_error_from_the_request_itself_passes_through_the_guard_unchanged():
    seen: list[BaseException] = []

    @contextmanager
    def guard(_call: ProviderCall):
        try:
            yield
        except BaseException as exc:
            seen.append(exc)
            raise

    with (
        pytest.raises(TimeoutError) as raised,
        provider_call(_controls(guard=guard), ProviderCall("completion", "openai", "https://api.openai.com/v1")),
    ):
        raise TimeoutError("no reply")

    assert seen == [raised.value]


@respx.mock
@pytest.mark.parametrize("client", sorted(_SEARCH_CLIENTS))
def test_denied_guard_prevents_external_search_http_call(client):
    build, method, url = _SEARCH_CLIENTS[client]
    route = respx.route(method=method, url__startswith=url).mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(Denied):
        build(_controls(guard=_denying_guard(Denied()))).search("q")
    assert route.calls == []


@pytest.mark.parametrize("artist", [_OpenAIArtist, _GoogleArtist])
def test_denied_guard_prevents_the_image_call(artist, monkeypatch):
    fake_openai, fake_genai = MagicMock(), MagicMock()
    monkeypatch.setitem(sys.modules, "openai", fake_openai)
    monkeypatch.setitem(sys.modules, "google", MagicMock(genai=fake_genai))
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    with pytest.raises(Denied):
        artist("fake-key", provider_controls=_controls(guard=_denying_guard(Denied()))).render(
            title="T", subtitle="", style="", engine="ai"
        )

    fake_openai.OpenAI.return_value.images.generate.assert_not_called()
    fake_genai.Client.return_value.interactions.create.assert_not_called()


def test_poster_cache_hit_does_not_invoke_the_guarded_artist_again(sessions):
    ai = MagicMock()
    ai.render.return_value = b"IMAGE"
    studio = PosterStudio(sessions, ai=ai)

    assert studio.render(title="T", subtitle="", style="", engine="ai") == b"IMAGE"
    assert studio.render(title="T", subtitle="", style="", engine="ai") == b"IMAGE"
    ai.render.assert_called_once_with(title="T", subtitle="", style="", engine="ai")


# provider -> (API key, configured base URL as an owner might type it, the URL httpx actually requests)
_REAL_SDK = {
    "openai": ("sk-test", "HTTPS://API.OPENAI.TEST:443/v1/", r"https://api\.openai\.test/v1/chat/completions"),
    "anthropic": ("sk-ant-test", "HTTPS://API.ANTHROPIC.TEST:443/", r"https://api\.anthropic\.test/v1/messages"),
    "google": ("AIzaTest", "HTTPS://API.GOOGLE.TEST:443/", r"https://api\.google\.test/.+generateContent"),
}


@respx.mock
@pytest.mark.parametrize("status", [302, 500])
@pytest.mark.parametrize("provider", sorted(_REAL_SDK))
def test_real_sdk_controlled_completion_sends_one_request_to_the_configured_destination(provider, status):
    """Through the real SDK: no retry, no redirect, and the guard is told the address as configured."""
    api_key, configured, requested = _REAL_SDK[provider]
    calls: list[ProviderCall] = []
    route = respx.post(url__regex=requested).mock(
        return_value=httpx.Response(status, headers={"Location": "https://example.test/target"})
    )
    target = respx.route(url="https://example.test/target").mock(return_value=httpx.Response(200, json={}))
    curator = make_curator(
        provider, api_key=api_key, base_url=configured, provider_controls=_controls(guard=_recording_guard(calls))
    )

    with pytest.raises(CuratorError):
        curator.complete("system", "user")
    assert len(route.calls) == 1
    assert target.calls == []
    assert calls[0].destination == configured.rstrip("/")


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_completion_describes_the_whole_call_to_the_guard(provider):
    """The spend guard admits a call only when its full identity matches what was approved."""
    calls: list[ProviderCall] = []
    curator = make_curator(
        provider,
        api_key="fake-key",
        model="configured-test-model",
        provider_controls=_controls(guard=_recording_guard(calls)),
    )
    curator._client = MagicMock()

    curator.complete("system", "user")

    destination = {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com",
        "google": "https://generativelanguage.googleapis.com",
    }[provider]
    assert calls == [
        ProviderCall(
            kind="completion",
            provider=provider,
            destination=destination,
            model="configured-test-model",
            output_tokens=123,
        )
    ]


@respx.mock
def test_controlled_searxng_preserves_configured_destination_but_httpx_normalizes_request():
    calls: list[ProviderCall] = []
    configured = "HTTP://SEARX.LOCAL:80/"
    route = respx.get("http://searx.local/search").mock(return_value=httpx.Response(503))
    with pytest.raises(RuntimeError):
        SearxngClient(configured, provider_controls=_controls(guard=_recording_guard(calls))).search("q")

    assert len(route.calls) == 1
    assert calls[0].destination == configured.rstrip("/")


def test_context_builder_forwards_controls_and_uses_reviewed_native_endpoints():
    from shortlist.engine.curator import make_curator
    from shortlist.server.services.context_builder import curator_kwargs

    controls = _controls()
    values = {"curator.provider": "openai", "curator.api_key": "sk-test", "curator.model": "gpt-test"}
    kwargs = curator_kwargs(values.get, provider_controls=controls)
    assert kwargs["provider_controls"] is controls

    # The curator, not this layer, pins the address, one attempt and no redirects for a bounded run.
    client = make_curator("openai", **kwargs)._client
    assert str(client.base_url).rstrip("/") == "https://api.openai.com/v1"
    assert client.max_retries == 0
    assert client._client.follow_redirects is False

    compatible = {
        "curator.provider": "openai_compatible",
        "curator.openai_base_url": "http://local.test:8080/v1",
        "curator.api_key": "",
        "curator.model": "local-reviewed-model",
    }
    compatible_kwargs = curator_kwargs(compatible.get, provider_controls=controls)
    assert compatible_kwargs["base_url"] == "http://local.test:8080/v1"
    assert compatible_kwargs["model"] == "local-reviewed-model"


def test_context_builder_forwards_controls_to_external_search_and_studio(sessions):
    from shortlist.server.services.context_builder import make_search_client
    from shortlist.server.services.poster_service import make_studio

    controls = _controls()
    values = {"llm_web.search_provider": "exa", "exa.apikey": "k", "exa.search_type": "deep-lite"}
    search = make_search_client(values.get, provider_controls=controls)
    assert search is not None and search._provider_controls is controls

    store = MagicMock()
    store.get.side_effect = lambda key: {"curator.provider": "openai", "curator.api_key": "sk-test"}.get(key, "")
    studio = make_studio(store, sessions, provider_controls=controls)
    assert studio._ai is not None and studio._ai._provider_controls is controls


def test_controlled_provider_endpoints_override_supported_sdk_environment_overrides(monkeypatch):
    import anthropic
    import openai
    from google import genai

    from shortlist.engine.curator.anthropic import AnthropicCurator
    from shortlist.engine.curator.google import GoogleCurator
    from shortlist.engine.curator.openai import OpenAICurator

    monkeypatch.setenv("OPENAI_BASE_URL", "https://env.openai.test/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://env.anthropic.test")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_API_KEY", "env-google-key")
    openai_client = MagicMock()
    anthropic_client = MagicMock()
    google_client = MagicMock()
    monkeypatch.setattr(openai, "OpenAI", MagicMock(return_value=openai_client))
    monkeypatch.setattr(anthropic, "Anthropic", MagicMock(return_value=anthropic_client))
    monkeypatch.setattr(genai, "Client", MagicMock(return_value=google_client))
    monkeypatch.setattr(openai, "DefaultHttpxClient", MagicMock())
    monkeypatch.setattr(anthropic, "DefaultHttpxClient", MagicMock())

    controls = _controls()
    OpenAICurator(api_key="sk-test", provider_controls=controls)
    AnthropicCurator(api_key="sk-ant-test", provider_controls=controls)
    GoogleCurator(api_key="AIzaTest", provider_controls=controls)

    assert openai.OpenAI.call_args.kwargs["base_url"] == "https://api.openai.com/v1"
    assert anthropic.Anthropic.call_args.kwargs["base_url"] == "https://api.anthropic.com"
    assert genai.Client.call_args.kwargs["vertexai"] is False
    assert genai.Client.call_args.kwargs["http_options"]["base_url"] == "https://generativelanguage.googleapis.com"

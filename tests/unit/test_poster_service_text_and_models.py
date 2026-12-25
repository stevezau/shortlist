"""Long words stay on a text poster, and a missing image model is named in the log."""

from __future__ import annotations

import base64
import contextlib
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from google.genai import interactions
from google.genai._gaos.lib.compat_errors import APIStatusError
from google.genai._gaos.utils import retries
from loguru import logger
from PIL import Image, ImageDraw, ImageFont

from shortlist.engine.provider_calls import PROVIDER_MAX_RETRIES, ProviderCallControls
from shortlist.server.services import poster_service


def test_a_word_wider_than_the_poster_is_broken_to_fit():
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = ImageFont.load_default(size=96)
    word = "Supercalifragilisticexpialidocious"

    lines = poster_service._wrap(draw, f"The {word} Club", font, 820)

    assert all(draw.textlength(line, font=font) <= 820 for line in lines)
    assert "".join(lines).replace(" ", "") == f"The{word}Club"


class _ProviderError(Exception):
    def __init__(self, **attrs):
        super().__init__("secret provider text")
        self.__dict__.update(attrs)


@pytest.fixture
def warnings():
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING", format="{message}")
    yield seen
    logger.remove(sink)


def _fake_openai(monkeypatch, error: Exception) -> None:
    client = MagicMock()
    client.images.generate.side_effect = error
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=MagicMock(return_value=client)))


@pytest.mark.parametrize(("status", "named"), [(404, True), (500, False)])
def test_only_a_missing_openai_model_is_named_and_the_error_still_raises(monkeypatch, warnings, status, named):
    _fake_openai(monkeypatch, _ProviderError(status_code=status))

    with pytest.raises(_ProviderError):
        poster_service._OpenAIArtist("k").render(title="t", subtitle="", style="", engine="ai")

    assert any(poster_service.OPENAI_IMAGE_MODEL in line for line in warnings) is named
    assert not any("secret provider text" in line for line in warnings)


# The replies below follow the SDK's own types and the providers' image guides. Neither is a recording of a
# real call. A real `genai.Client` sends the request, so what is asserted is what would go over the wire.
_INTERACTIONS = r"https://generativelanguage\.googleapis\.com/v1beta/interactions$"


def _google_reply(*content) -> httpx.Response:
    steps = [interactions.ModelOutputStep(content=list(content))]
    reply = interactions.Interaction(id="i1", status="completed", steps=steps)
    return httpx.Response(200, json=reply.model_dump(mode="json", by_alias=True, exclude_unset=True))


def _controls() -> ProviderCallControls:
    return ProviderCallControls(guard=lambda _call: nullcontext(), max_output_tokens=100, max_native_tool_uses=1)


@pytest.fixture
def no_retry_wait(monkeypatch):
    monkeypatch.setattr(retries.time, "sleep", lambda _seconds: None)


@respx.mock
def test_the_google_artist_asks_for_one_portrait_image_and_does_not_let_google_keep_it():
    image = interactions.ImageContent(data=base64.b64encode(b"GIMG").decode(), mime_type="image/jpeg")
    route = respx.post(url__regex=_INTERACTIONS).mock(return_value=_google_reply(image))

    out = poster_service._GoogleArtist("g-key").render(title="Picks", subtitle="", style="noir", engine="ai")

    assert out == b"GIMG"
    request = route.calls.last.request
    assert request.headers["x-goog-api-key"] == "g-key"
    sent = json.loads(request.content)
    assert sent["model"] == "gemini-nano-banana-3"
    assert sent["response_format"] == {"type": "image", "aspect_ratio": "2:3", "mime_type": "image/jpeg"}
    assert sent["store"] is False
    assert "Picks" in sent["input"] and "noir" in sent["input"]


@respx.mock
def test_a_google_reply_without_an_image_draws_nothing():
    respx.post(url__regex=_INTERACTIONS).mock(return_value=_google_reply(interactions.TextContent(text="no")))

    assert poster_service._GoogleArtist("k").render(title="t", subtitle="", style="", engine="ai") is None


@pytest.mark.parametrize(("controlled", "requests"), [(False, PROVIDER_MAX_RETRIES + 1), (True, 1)])
@respx.mock
def test_a_google_image_is_retried_only_outside_a_controlled_run(no_retry_wait, controlled, requests):
    route = respx.post(url__regex=_INTERACTIONS).mock(return_value=httpx.Response(500, json={}))
    artist = poster_service._GoogleArtist("k", provider_controls=_controls() if controlled else None)

    with pytest.raises(APIStatusError):
        artist.render(title="t", subtitle="", style="", engine="ai")

    assert route.call_count == requests


@respx.mock
def test_a_controlled_google_image_call_does_not_follow_a_redirect():
    respx.post(url__regex=_INTERACTIONS).mock(
        return_value=httpx.Response(307, headers={"location": "https://elsewhere.example/x"})
    )
    elsewhere = respx.post("https://elsewhere.example/x").mock(return_value=_google_reply())

    with contextlib.suppress(Exception):
        poster_service._GoogleArtist("k", provider_controls=_controls()).render(
            title="t", subtitle="", style="", engine="ai"
        )

    assert not elsewhere.called


@respx.mock
def test_a_missing_google_model_is_named_with_what_to_clear(warnings):
    respx.post(url__regex=_INTERACTIONS).mock(return_value=httpx.Response(404, json={}))

    with pytest.raises(APIStatusError):
        poster_service._GoogleArtist("k", model="imagen-3.0-generate-002").render(
            title="t", subtitle="", style="", engine="ai"
        )

    assert any("'imagen-3.0-generate-002'" in line and "clear it" in line for line in warnings)


def test_a_stored_ai_poster_is_not_redrawn_when_the_model_changes(sessions, monkeypatch):
    saved = {"curator.provider": "openai", "curator.api_key": "k", "curator.image_model": "an-older-model"}
    store = SimpleNamespace(get=saved.get)
    draw = MagicMock(return_value=b"FIRST")
    monkeypatch.setattr(poster_service._OpenAIArtist, "render", draw)
    poster_service.make_studio(store, sessions).render(title="t", subtitle="", style="", engine="ai")

    saved["curator.image_model"] = ""
    again = poster_service.make_studio(store, sessions).render(title="t", subtitle="", style="", engine="ai")

    assert again == b"FIRST"
    draw.assert_called_once()


@pytest.mark.parametrize(
    ("provider", "saved", "expected"),
    [
        ("openai", "", poster_service.OPENAI_IMAGE_MODEL),
        ("google", "", poster_service.GOOGLE_IMAGE_MODEL),
        ("openai", " next-image-model ", "next-image-model"),
    ],
)
def test_the_owners_image_model_replaces_the_built_in_one(provider: str, saved: str, expected: str):
    store = SimpleNamespace(get=lambda key: {"curator.image_model": saved}[key])

    assert poster_service.image_model(store, provider) == expected

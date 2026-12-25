"""Long words stay on a text poster, and a missing image model is named in the log."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from loguru import logger
from PIL import Image, ImageDraw, ImageFont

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


def test_a_missing_google_model_is_named(monkeypatch, warnings):
    from google import genai

    client = MagicMock()
    client.models.generate_images.side_effect = _ProviderError(code=404)
    monkeypatch.setattr(genai, "Client", MagicMock(return_value=client))

    with pytest.raises(_ProviderError):
        poster_service._GoogleArtist("k").render(title="t", subtitle="", style="", engine="ai")

    assert any(poster_service.GOOGLE_IMAGE_MODEL in line for line in warnings)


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

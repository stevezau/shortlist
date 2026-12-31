"""Row-poster service: text/AI rendering, image storage, and provider capability checks.

A poster is cosmetic — it only ever changes the artwork of a collection Shortlist owns, never a share
filter or promotion. Two render engines share one ``PosterStudio``:

- **text** — a built-in Pillow renderer (title/subtitle over a gradient). No API key, works for every
  provider, instant and free. The default.
- **ai** — an image model (OpenAI GPT Image / Google Gemini) reusing the AI curator's provider/key. An
  optional upgrade; unavailable providers (Anthropic, Ollama) fall back to nothing (the caller then
  leaves Plex's own artwork).

Uploaded originals and rendered images live in the ``poster_assets`` table (under /config) so they
survive a container recreate and a config backup carries them. Rendered images are cached by
(engine, text, style) so an identical poster is produced once, not every night per person.
"""

from __future__ import annotations

import base64
import colorsys
import hashlib
import io
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.poster import PosterArtist
from shortlist.engine.curator.google import BASE_URL as GOOGLE_API
from shortlist.engine.curator.openai import BASE_URL as OPENAI_API
from shortlist.engine.provider_calls import (
    PROVIDER_MAX_RETRIES,
    ProviderCall,
    ProviderCallGuard,
    provider_call,
)
from shortlist.engine.rows.placeholders import names_a_person
from shortlist.server.db.models import Collection, PosterAsset, utcnow
from shortlist.server.services.rows.models import POSTER_TITLE_MAX
from shortlist.server.settings_store import PLAN_PROVIDER, SettingsStore
from shortlist.server.text import without_emoji

if TYPE_CHECKING:
    from PIL import Image

# Curator providers that can generate images (so ai-engine posters reuse the curator key).
IMAGE_PROVIDERS = ("openai", "google")
OPENAI_IMAGE_MODEL = "gpt-image-2.5-flare"
GOOGLE_IMAGE_MODEL = "gemini-nano-banana-3"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # a poster is a poster; reject anything absurd before it hits the DB
# A poster is portrait (Plex artwork is 2:3). OpenAI takes an explicit pixel size; Gemini an aspect ratio.
_OPENAI_SIZE = "1024x1536"
_GOOGLE_ASPECT = "2:3"
_POSTER_W, _POSTER_H = 1000, 1500  # 2:3 portrait for the built-in text renderer
# 2: a word wider than the poster is broken. 3: drawn in Noto Sans. 4: the bar is centred, and a line the font can't
# draw is left out.
_TEXT_RENDERER_VERSION = 4
# Shipped (SIL OFL, licence beside it) because Pillow's own font has no accented letters. It covers Latin, Greek
# and Cyrillic.
_FONT_PATH = Path(__file__).resolve().parent.parent.parent / "fonts" / "NotoSans-Regular.ttf"
# Days a cached render survives unused. Text redraws for free; an AI image costs money to draw again, so it is
# kept for over a year, long enough for a yearly season's poster to come round.
TEXT_POSTER_KEEP_DAYS = 30
AI_POSTER_KEEP_DAYS = 400
_TEXT_KEY_PREFIX = "gen:text:"


def image_model(store: SettingsStore, provider: str) -> str:
    """The model that draws AI posters: the owner's `curator.image_model`, or the provider's built-in one."""
    default = OPENAI_IMAGE_MODEL if provider == "openai" else GOOGLE_IMAGE_MODEL
    return str(store.get("curator.image_model") or "").strip() or default


def image_provider_status(store: SettingsStore) -> dict:
    """Whether the configured AI curator provider can generate poster images, and why not if it can't.

    Returns ``{"capable": bool, "provider": str, "reason": str}``. Only relevant to the *AI* engine —
    the built-in text engine always works. ``reason`` is a plain-English, user-facing sentence saying
    what is wrong and where to fix it. It deliberately does NOT suggest the text poster: the surface
    that shows it (``poster-field.tsx``, from ``GET /api/system/image-provider``) appends that advice
    itself, next to the Text control the reader would actually click, and saying it on both sides
    rendered it twice in one paragraph. The poster-preview 422 (``api/collections.py``) returns this
    same sentence bare, but the button that reaches it is disabled whenever ``capable`` is false.
    """
    provider = (store.get("curator.provider") or "").strip()
    if provider == PLAN_PROVIDER:
        return {
            "capable": False,
            "provider": provider,
            "reason": (
                "Your AI plan can't create images. Connect an OpenAI or Gemini API key in Settings → "
                "Connections to use AI artwork."
            ),
        }
    if provider not in IMAGE_PROVIDERS:
        label = provider or "none"
        return {
            "capable": False,
            "provider": provider,
            "reason": (
                f"Your AI provider ({label}) can't create images. Connect an OpenAI or Gemini "
                "API key in Settings → Connections to use AI artwork."
            ),
        }
    if not store.get("curator.api_key"):
        return {
            "capable": False,
            "provider": provider,
            "reason": f"Add your {provider} API key in Settings → Connections to use AI artwork.",
        }
    return {"capable": True, "provider": provider, "reason": ""}


def is_missing_model(error: Exception) -> bool:
    """Whether a provider refused because it has no such model for this key.

    OpenAI's errors carry ``status_code``, google-genai's carry ``code``.
    """
    return 404 in (getattr(error, "status_code", None), getattr(error, "code", None))


def missing_model_message(store: SettingsStore) -> str:
    """What to tell the owner when `is_missing_model`: names the model, never the provider's own error text."""
    provider = (store.get("curator.provider") or "").strip()
    model = image_model(store, provider)
    fix = (
        "Clear the curator.image_model setting to use the built-in model."
        if str(store.get("curator.image_model") or "").strip()
        else "Update Shortlist, or set curator.image_model to a model that exists."
    )
    return f"{provider} has no image model '{model}', or your API key can't use it. {fix}"


@contextmanager
def _naming_a_missing_model(provider: str, model: str) -> Iterator[None]:
    """Log which image model was not found, then let the error carry on.

    Callers log only the exception's type (its message can quote the key), which does not say that a
    retired model is what failed.
    """
    try:
        yield
    except Exception as e:
        if is_missing_model(e):
            logger.warning(
                "{} has no image model '{}', or this API key cannot use it: AI posters cannot be drawn. "
                "If you set curator.image_model, clear it to use the built-in model.",
                provider,
                model,
            )
        raise


def make_studio(
    store: SettingsStore, sessions: sessionmaker[Session], *, call_guard: ProviderCallGuard | None = None
) -> PosterStudio:
    """Build the poster studio: the built-in text renderer always, plus the AI engine when the curator
    provider can generate images. Rendered images are cached in the DB by (engine, text, style)."""
    ai: PosterArtist | None = None
    if image_provider_status(store)["capable"]:
        key = store.get("curator.api_key")
        provider = str(store.get("curator.provider")).strip()
        artist = _OpenAIArtist if provider == "openai" else _GoogleArtist
        ai = artist(key, model=image_model(store, provider), call_guard=call_guard)
    return PosterStudio(sessions, ai)


class PosterStudio:
    """Renders a poster by ``engine`` ("text" | "ai"), caching each result by its (engine, text, style)."""

    def __init__(self, sessions: sessionmaker[Session], ai: PosterArtist | None):
        self._sessions = sessions
        self._ai = ai
        self._drawing: dict[str, threading.Lock] = {}
        self._drawing_guard = threading.Lock()
        #: AI images this studio paid the provider to draw, and asked for and did not get.
        self.images_generated = 0
        self.images_failed = 0
        self._count_guard = threading.Lock()

    def _count(self, *, drawn: bool) -> None:
        with self._count_guard:
            if drawn:
                self.images_generated += 1
            else:
                self.images_failed += 1

    def render(self, *, title: str, subtitle: str, style: str, engine: str, personal: bool = False) -> bytes | None:
        if engine == "ai" and personal:
            # The words stay here: one artwork per style, and each person's text drawn onto it.
            artwork = self._render_once(_artwork_seed(style), "", "", style, engine)
            return render_text_poster(title, subtitle, style, artwork=artwork) if artwork else None
        seed = poster_seed(engine if engine == "ai" else "text", title, subtitle, style)
        return self._render_once(seed, title, subtitle, style, engine)

    def _render_once(self, seed: str, title: str, subtitle: str, style: str, engine: str) -> bytes | None:
        with self._drawing_guard:
            drawing = self._drawing.setdefault(seed, threading.Lock())
        # People are drawn for side by side, and a title naming nobody is the same image for all of them: one
        # draws it and the rest take it from the cache, rather than each paying for their own.
        with drawing:
            return self._render(seed, title, subtitle, style, engine)

    def _render(self, seed: str, title: str, subtitle: str, style: str, engine: str) -> bytes | None:
        with self._sessions() as session:
            cached = load_generated(session, seed)
            if cached is not None:
                return cached
        if engine == "ai":
            if self._ai is None:
                return None
            try:
                image = self._ai.render(title=title, subtitle=subtitle, style=style, engine="ai")
            except Exception:
                self._count(drawn=False)
                raise
            self._count(drawn=bool(image))
        else:
            image = render_text_poster(title, subtitle, style)
        if image:
            with self._sessions() as session:
                _put_asset(session, _gen_key(seed), image, "image/png")
                session.commit()
        return image


def ai_image_prompt(title: str, subtitle: str, style: str) -> str:
    """Compose the text-to-image prompt the AI engine sends from the (already-rendered) poster text."""
    parts = ["A vertical movie/TV streaming collection poster, 2:3 portrait, cinematic, high quality."]
    if title.strip():
        parts.append(f'Show the title text exactly: "{title.strip()}".')
    if subtitle.strip():
        parts.append(f'Show smaller subtitle text exactly: "{subtitle.strip()}".')
    if style.strip():
        parts.append(f"Art style: {style.strip()}.")
    if title.strip() or subtitle.strip():
        parts.append("Any text must be spelled correctly and clearly legible. No watermarks, no borders.")
    else:
        # Words the model invented would sit under the ones drawn onto it afterwards.
        parts.append("No text, letters or numbers anywhere. No watermarks, no borders.")
    return " ".join(parts)


class _OpenAIArtist:
    """OpenAI Images (GPT Image models). Always returns base64 in ``data[0].b64_json``."""

    def __init__(self, api_key: str, *, model: str = OPENAI_IMAGE_MODEL, call_guard: ProviderCallGuard | None = None):
        self._api_key = api_key
        self._model = model
        self._call_guard = call_guard

    def render(self, *, title: str, subtitle: str, style: str, engine: str) -> bytes | None:
        try:
            import openai
        except ImportError as exc:  # pragma: no cover - image extra missing from the runtime
            raise ImportError("OpenAI image generation needs `pip install shortlist[openai]`") from exc
        guard = self._call_guard
        client = openai.OpenAI(
            api_key=self._api_key,
            timeout=120.0,
            max_retries=0 if guard is not None else PROVIDER_MAX_RETRIES,
            **(
                {
                    "base_url": OPENAI_API,
                    "http_client": openai.DefaultHttpxClient(follow_redirects=False),
                }
                if guard is not None
                else {}
            ),
        )
        with (
            _naming_a_missing_model("OpenAI", self._model),
            provider_call(
                guard,
                ProviderCall(
                    kind="image",
                    provider="openai",
                    destination=OPENAI_API,
                    model=self._model,
                ),
            ),
        ):
            resp = client.images.generate(
                model=self._model, prompt=ai_image_prompt(title, subtitle, style), n=1, size=_OPENAI_SIZE
            )
        b64 = resp.data[0].b64_json if resp.data else None
        return base64.b64decode(b64) if b64 else None


class _GoogleArtist:
    """Google's Gemini image models, over google-genai's Interactions API.

    The reply's last image is ``output_image``, whose ``data`` is base64.
    """

    def __init__(self, api_key: str, *, model: str = GOOGLE_IMAGE_MODEL, call_guard: ProviderCallGuard | None = None):
        self._api_key = api_key
        self._model = model
        self._call_guard = call_guard

    def render(self, *, title: str, subtitle: str, style: str, engine: str) -> bytes | None:
        try:
            from google import genai
        except ImportError as exc:  # pragma: no cover - image extra missing from the runtime
            raise ImportError("Google image generation needs `pip install shortlist[google]`") from exc
        guard = self._call_guard
        # Always set: the SDK's default is no timeout at all, and a stalled image call would hold the run for ever.
        # The value is the OpenAI artist's (120s).
        http_options: dict = {"timeout": 120000}
        if guard is not None:
            http_options.update(
                base_url=GOOGLE_API,
                client_args={"follow_redirects": False},
                async_client_args={"follow_redirects": False},
            )
        client = genai.Client(
            api_key=self._api_key,
            http_options=http_options,
            **({"vertexai": False} if guard is not None else {}),
        )
        # The OpenAI artist's retries, and none in a controlled run. Set here because the client's
        # `retry_options` cannot ask the Interactions API for none: it turns 0 attempts into 1, which this API
        # reads as one retry.
        client.interactions.sdk_configuration.retry_config.max_retries = PROVIDER_MAX_RETRIES if guard is None else 0
        with (
            _naming_a_missing_model("Google", self._model),
            provider_call(
                guard,
                ProviderCall(
                    kind="image",
                    provider="google",
                    destination=GOOGLE_API,
                    model=self._model,
                ),
            ),
        ):
            interaction = client.interactions.create(
                model=self._model,
                input=ai_image_prompt(title, subtitle, style),
                response_format={"type": "image", "aspect_ratio": _GOOGLE_ASPECT, "mime_type": "image/jpeg"},
                # Google keeps an interaction unless told not to.
                store=False,
            )
        image = interaction.output_image
        return base64.b64decode(image.data) if image is not None and image.data else None


def poster_font(size: int):
    """The shipped poster font at ``size`` pixels."""
    from PIL import ImageFont

    return ImageFont.truetype(str(_FONT_PATH), size)


@lru_cache(maxsize=1024)
def _font_can_draw(text: str) -> bool:
    """Whether the poster font has a glyph for every character of ``text``."""
    font = poster_font(48)

    def drawn(char: str) -> tuple[tuple[int, int], bytes]:
        mask = font.getmask(char)
        return mask.size, bytes(mask)

    # Pillow draws a character the font lacks as the font's "missing" box, which is what U+FFFF gives.
    missing = drawn("\uffff")
    return all(drawn(char) != missing for char in set(text) if not char.isspace())


def title_unreadable(title: str) -> bool:
    """Whether a row's text poster can't be drawn because of its title, with the preview's sample values filled in."""
    try:
        return not _font_can_draw(without_emoji(_sample_text(title)))
    except (ImportError, OSError):  # no Pillow, or no readable font: nothing is drawn, whatever the title says
        return False


def follow_name(collection: Collection, old: str, new: str) -> None:
    """Rename the row on its poster too, while the poster's title is still the row's old name."""
    cfg = collection.poster or {}
    if old and cfg.get("title") == old[:POSTER_TITLE_MAX]:
        collection.poster = {**cfg, "title": new[:POSTER_TITLE_MAX]}


def render_text_poster(title: str, subtitle: str, style: str, *, artwork: bytes | None = None) -> bytes | None:
    """Draw title and subtitle over a gradient, or over ``artwork``, with Pillow.

    A gradient's colours are derived deterministically from the text + style, so a given poster looks the same
    every time and different posters look different. Over artwork, a blank title draws nothing in its place.
    A line with a character the font lacks is left out.

    Returns:
        PNG bytes, or None if Pillow is absent, or if the title can't be drawn and there is no artwork.
    """
    try:
        from PIL import ImageDraw
    except ImportError:  # pragma: no cover - posters extra missing from the runtime
        logger.warning("Pillow not installed — cannot render a text poster (install shortlist[posters])")
        return None

    title, subtitle = without_emoji(title), without_emoji(subtitle)
    if not _font_can_draw(subtitle):
        logger.info("the poster font can't draw this subtitle, so the poster goes without it")
        subtitle = ""
    if not _font_can_draw(title):
        if not artwork:
            logger.info("the poster font can't draw this title, so the row keeps the picture it has")
            return None
        logger.info("the poster font can't draw this title, so the artwork goes without it")
        title = ""
    if not artwork:
        title = title or "Picked for You"
    if artwork:
        image = _backdrop(artwork, darken=bool(title or subtitle))
    else:
        top, bottom = _palette(f"{title}|{subtitle}|{style}")
        image = _gradient(_POSTER_W, _POSTER_H, top, bottom)
    draw = ImageDraw.Draw(image)
    margin = 90
    max_w = _POSTER_W - 2 * margin

    title_font, subtitle_font = poster_font(96), poster_font(46)
    title_lines = wrap_text(draw, title, title_font, max_w)
    subtitle_lines = wrap_text(draw, subtitle, subtitle_font, max_w)

    def _line_h(font) -> int:
        box = draw.textbbox((0, 0), "Ag", font=font)
        return int((box[3] - box[1]) * 1.35)

    title_h, sub_h = _line_h(title_font), _line_h(subtitle_font)
    block_h = len(title_lines) * title_h + (len(subtitle_lines) * sub_h + 30 if subtitle_lines else 0)
    y = int(_POSTER_H * 0.62) - block_h // 2  # sit the text in the lower-middle, like a movie poster

    if title_lines or subtitle_lines:  # a subtle accent bar above the title
        left = (_POSTER_W - 120) // 2
        draw.rectangle([left, y - 34, left + 119, y - 26], fill=(255, 255, 255))
    for line in title_lines:
        _centered_line(draw, line, title_font, y, _POSTER_W, (245, 245, 250))
        y += title_h
    if subtitle_lines:
        y += 30
        for line in subtitle_lines:
            _centered_line(draw, line, subtitle_font, y, _POSTER_W, (205, 205, 215))
            y += sub_h

    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _backdrop(artwork: bytes, *, darken: bool):
    """``artwork`` cut to the poster's size, with its lower part shaded so drawn text reads on any picture."""
    from PIL import Image, ImageOps

    image = ImageOps.fit(Image.open(io.BytesIO(artwork)).convert("RGB"), (_POSTER_W, _POSTER_H))
    if not darken:
        return image
    fade_from = _POSTER_H * 0.35
    shade = Image.new("L", (1, _POSTER_H))
    for y in range(_POSTER_H):
        shade.putpixel((0, y), int(200 * max(0.0, min(1.0, (y - fade_from) / (_POSTER_H * 0.25)))))
    image.paste((0, 0, 0), (0, 0), shade.resize((_POSTER_W, _POSTER_H)))
    return image


def _palette(seed: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Two dark, cinematic gradient colours derived deterministically from ``seed``."""
    hue = int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16) % 360
    top = tuple(int(c * 255) for c in colorsys.hls_to_rgb(hue / 360, 0.24, 0.55))
    bottom = tuple(int(c * 255) for c in colorsys.hls_to_rgb(((hue + 35) % 360) / 360, 0.07, 0.5))
    return top, bottom


def _gradient(w: int, h: int, top: tuple, bottom: tuple):
    from PIL import Image

    strip = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        strip.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return strip.resize((w, h))


def wrap_text(draw, text: str, font, max_w: int) -> list[str]:
    """``text`` as lines that each fit ``max_w`` pixels."""
    lines, current = [], ""
    for word in (piece for raw in text.split() for piece in _break_word(draw, raw, font, max_w)):
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _break_word(draw, word: str, font, max_w: int) -> list[str]:
    """``word`` cut into pieces that each fit ``max_w``, so one long word cannot run off both sides."""
    pieces = [""]
    for char in word:
        if pieces[-1] and draw.textlength(pieces[-1] + char, font=font) > max_w:
            pieces.append(char)
        else:
            pieces[-1] += char
    return pieces


def _centered_line(draw, text: str, font, y: int, width: int, fill: tuple) -> None:
    x = (width - draw.textlength(text, font=font)) / 2
    draw.text((x + 2, y + 2), text, font=font, fill=(0, 0, 0))  # shadow for legibility
    draw.text((x, y), text, font=font, fill=fill)


def poster_seed(engine: str, title: str, subtitle: str, style: str) -> str:
    """The cache seed for a rendered poster — same inputs, same image, across users and runs.

    The text renderer's version is part of it, so a change to how it draws replaces what is cached.
    """
    if engine == "text":
        engine = f"text{_TEXT_RENDERER_VERSION}"
        title, subtitle = without_emoji(title), without_emoji(subtitle)
    return f"{engine}|{title}|{subtitle}|{style}"


def _artwork_seed(style: str) -> str:
    """The cache seed for the artwork under a personal poster's text: the style is all the provider is sent."""
    return f"ai-art|{style}"


def _gen_key(seed: str) -> str:
    # Text renders are told apart by key so retention can give them a shorter window. An AI key is unchanged,
    # so no paid image is drawn again.
    prefix = _TEXT_KEY_PREFIX if seed.startswith("text") else "gen:"
    return prefix + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:40]


def _upload_key(collection_id: int) -> str:
    return f"upload:{collection_id}"


def _put_asset(session: Session, key: str, image: bytes, content_type: str) -> None:
    """Insert-or-update an asset atomically. Two concurrent requests can both cache-miss the same
    generated poster and both try to store it (row card thumbnail + editor image, or parallel GETs);
    a plain get-then-add races into a UNIQUE-constraint 500, so use an ON CONFLICT upsert. The bytes
    are deterministic for a given key, so last-writer-wins is harmless."""
    stmt = sqlite_insert(PosterAsset).values(key=key, image=image, content_type=content_type, updated_at=utcnow())
    stmt = stmt.on_conflict_do_update(
        index_elements=["key"], set_={"image": image, "content_type": content_type, "updated_at": utcnow()}
    )
    session.execute(stmt)


def store_upload(session: Session, collection_id: int, image: bytes, content_type: str) -> None:
    """Persist a user-uploaded poster image for a row (caller commits)."""
    _put_asset(session, _upload_key(collection_id), image, content_type)


def load_upload(session: Session, collection_id: int) -> tuple[bytes, str] | None:
    """The stored uploaded image for a row as (bytes, content_type), or None if none was uploaded."""
    asset = session.get(PosterAsset, _upload_key(collection_id))
    return (asset.image, asset.content_type) if asset is not None else None


def _has_asset(session: Session, key: str) -> bool:
    """Whether an image is stored under ``key``, without reading the image itself."""
    return session.query(PosterAsset.key).filter(PosterAsset.key == key).first() is not None


def upload_version(session: Session, collection_id: int) -> str | None:
    """When a row's uploaded image was stored, or None without one. It changes on every replace."""
    stored = session.query(PosterAsset.updated_at).filter(PosterAsset.key == _upload_key(collection_id)).scalar()
    return stored.isoformat() if stored else None


def has_upload(session: Session, collection_id: int) -> bool:
    """Whether a row has an uploaded image."""
    return _has_asset(session, _upload_key(collection_id))


def load_generated(session: Session, seed: str) -> bytes | None:
    """The cached rendered image for a (engine, text, style) ``seed`` (prior render), or None.

    A hit is recorded as a use and COMMITTED on ``session``, so retention never takes an image still in use.
    """
    asset = session.get(PosterAsset, _gen_key(seed))
    if asset is None:
        return None
    image = asset.image
    asset.updated_at = utcnow()
    session.commit()
    return image


def prune_generated(session: Session) -> int:
    """Delete cached renders unused past their window, returning how many went (caller commits).

    Uploads are never deleted: the owner's file is not something a later render can bring back.
    """
    now = utcnow()
    is_text = PosterAsset.key.startswith(_TEXT_KEY_PREFIX)
    pruned = 0
    for kind, days in (
        (is_text, TEXT_POSTER_KEEP_DAYS),
        (PosterAsset.key.startswith("gen:") & ~is_text, AI_POSTER_KEEP_DAYS),
    ):
        pruned += (
            session.query(PosterAsset)
            .filter(kind, PosterAsset.updated_at < now - timedelta(days=days))
            .delete(synchronize_session=False)
        )
    return pruned


def clear_assets(session: Session, collection_id: int) -> None:
    """Drop a row's uploaded image (caller commits). Generated images are shared by seed, so left."""
    asset = session.get(PosterAsset, _upload_key(collection_id))
    if asset is not None:
        session.delete(asset)


_MAX_UPLOAD_PIXELS = 64_000_000


def open_upload(raw: bytes) -> Image.Image:
    """An uploaded image, decoded and turned the way the camera held it.

    Raises:
        ValueError: The bytes are not an image that can be decoded, or it has too many pixels, or Pillow is not
            installed. The message is for the owner.
    """
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:  # pragma: no cover - posters extra missing from the runtime
        raise ValueError("This install can't read images.") from exc
    # A decompression bomb — a 100,000 x 100,000 PNG is a few hundred KB on the wire and gigabytes
    # once decoded, comfortably inside MAX_UPLOAD_BYTES. `Image.open` is lazy and reads only the header,
    # so the size is checked before anything is decoded. Pillow's own global limit is left alone:
    # assigning it would race with another upload running in a parallel thread. The ceiling is generous
    # for real artwork (a 4K poster is ~35 MP).
    try:
        image = Image.open(io.BytesIO(raw))
        if image.width * image.height > _MAX_UPLOAD_PIXELS:
            raise ValueError("That image is too large to process. Use a smaller one.")
        # Turn the pixels as the camera said to: saving it again drops the tag that says so.
        image = ImageOps.exif_transpose(image)
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("That file isn't an image we can read. Use a JPG or PNG.") from exc
    except Image.DecompressionBombError as exc:
        raise ValueError("That image is too large to process. Use a smaller one.") from exc
    return image


def normalize_upload(raw: bytes) -> tuple[bytes, str]:
    """Validate + downscale an uploaded image to a sane portrait poster (JPEG).

    Uses Pillow when available: rejects non-images, applies the camera's rotation tag, flattens to RGB
    (transparent areas become black), and caps the longest side so a
    40-megapixel phone photo doesn't bloat the DB. If Pillow is missing it stores the bytes as-is —
    a poster is cosmetic, so a best-effort store beats a hard failure.

    Raises:
        ValueError: the bytes aren't a decodable image (only when Pillow is available to tell).
    """
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - posters extra missing from the runtime
        return raw, "image/png"
    image = open_upload(raw)
    if "A" in image.getbands() or "transparency" in image.info:
        # JPEG has no alpha, and a plain convert shows whatever colour happens to be stored under it.
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "black"), image)
    image = image.convert("RGB")
    image.thumbnail((1000, 1500))  # keep aspect; poster-sized ceiling
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=88)
    logger.debug("normalized uploaded poster to {} bytes JPEG", out.tell())
    return out.getvalue(), "image/jpeg"


# Sample values the editor preview substitutes for {user}/{library_name} so the owner sees a real poster.
_SAMPLE_USER = "Alex"
_SAMPLE_LIBRARY = "Movies"


def _sample_text(field_value: str) -> str:
    from shortlist.engine.models import UserProfile, UserType
    from shortlist.engine.rows.posters import render_poster_text

    who = UserProfile(username=_SAMPLE_USER, plex_account_id=0, user_type=UserType.SHARED)
    return render_poster_text(field_value, who, [], _SAMPLE_LIBRARY)


def preview_engine(mode: str) -> str:
    """The render engine ("text" | "ai") a preview of this poster mode uses."""
    return "ai" if mode == "ai" else "text"


def preview_poster(studio: PosterStudio, mode: str, title: str, subtitle: str, style: str) -> bytes | None:
    """Render (or serve cached) a preview for the editor, with sample placeholder values filled in."""
    return studio.render(
        title=_sample_text(title),
        subtitle=_sample_text(subtitle),
        style=style,
        engine=preview_engine(mode),
        personal=_names_a_person(title, subtitle),
    )


def _names_a_person(title: str, subtitle: str) -> bool:
    return names_a_person(title) or names_a_person(subtitle)


def _preview_seed(mode: str, title: str, subtitle: str, style: str) -> str:
    if preview_engine(mode) == "ai" and _names_a_person(title, subtitle):
        return _artwork_seed(style)
    return poster_seed(preview_engine(mode), _sample_text(title), _sample_text(subtitle), style)


def load_preview(session: Session, mode: str, title: str, subtitle: str, style: str) -> bytes | None:
    """The preview for a text/AI-mode row from what is cached (a prior preview or run), or None."""
    seed = _preview_seed(mode, title, subtitle, style)
    cached = load_generated(session, seed)
    if cached is None or seed != _artwork_seed(style):
        return cached
    return render_text_poster(_sample_text(title), _sample_text(subtitle), style, artwork=cached)


def has_preview(session: Session, mode: str, title: str, subtitle: str, style: str) -> bool:
    """Whether a preview image is cached for a text/AI-mode row, without reading it."""
    return _has_asset(session, _gen_key(_preview_seed(mode, title, subtitle, style)))

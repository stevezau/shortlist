"""Row-poster tests: the engine's cosmetic apply step, text-field rendering, and the server-side
service (provider capability, the text/AI studio, image storage, generation cache)."""

from __future__ import annotations

import io
import sys
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from shortlist.engine.models import LABEL_PREFIX, PosterSpec, RowSpec, UserProfile, UserType
from shortlist.engine.plex.delivery import apply_poster
from shortlist.engine.rows import delivery as row_delivery
from shortlist.engine.rows.posters import draw_posters, poster_request, render_poster_text, season_poster
from shortlist.server.db.models import PosterAsset, utcnow
from shortlist.server.services.rows import poster_service
from shortlist.server.services.rows.poster_service import (
    PosterStudio,
    ai_image_prompt,
    clear_assets,
    has_preview,
    has_upload,
    image_provider_status,
    load_generated,
    load_preview,
    load_upload,
    poster_font,
    poster_seed,
    preview_poster,
    prune_generated,
    render_text_poster,
    store_upload,
    title_unreadable,
)
from tests.conftest import make_profile
from tests.unit.engine.plex.delivery_support import _labelling_plex_mock, _section, picks


def _profile(name: str = "Alex") -> UserProfile:
    return UserProfile(username=name, plex_account_id=1, user_type=UserType.SHARED)


class TestBuildPosterSpec:
    """ContextBuilder._build_poster turns a row's stored poster config into the spec delivery applies.

    Regression (2026-07-21): the 'text'/'ai' modes fell through to None and no poster was ever applied to the
    collection.
    """

    def _spec(self, poster: dict, session=None):
        from types import SimpleNamespace

        from shortlist.server.services.runs.context_builder import ContextBuilder

        return ContextBuilder._build_poster(session, SimpleNamespace(id=1, poster=poster))

    def test_text_mode_builds_a_spec(self):
        spec = self._spec({"mode": "text", "title": "Hi", "subtitle": "Sub", "style": ""})
        assert spec is not None and spec.mode == "text" and spec.title == "Hi" and spec.subtitle == "Sub"

    def test_ai_mode_builds_a_spec(self):
        spec = self._spec({"mode": "ai", "title": "Hi", "subtitle": "", "style": "neon"})
        assert spec is not None and spec.mode == "ai" and spec.style == "neon"

    def test_upload_mode_carries_this_rows_stored_bytes(self, sessions):
        with sessions() as session:
            store_upload(session, 1, b"MINE", "image/png")
            store_upload(session, 2, b"OTHER", "image/png")
            session.commit()
            spec = self._spec({"mode": "upload"}, session)
        assert spec is not None and (spec.mode, spec.image) == ("upload", b"MINE")

    def test_upload_mode_with_nothing_stored_yields_none(self, sessions):
        with sessions() as session:
            assert self._spec({"mode": "upload"}, session) is None

    def test_plex_default_or_blank_yields_none(self):
        assert self._spec({}) is None
        assert self._spec({"mode": ""}) is None


class TestApplyPoster:
    """Cosmetic apply step — must upload for real modes, skip safely otherwise, and never raise."""

    def test_upload_mode_uploads_the_stored_bytes(self):
        plex = MagicMock()
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode="upload", image=b"PNGDATA"),
            _profile(),
            [],
            library_name="Movies",
            artist=None,
            dry_run=False,
        )
        plex.upload_poster.assert_called_once_with("COLL", b"PNGDATA")

    def test_text_mode_renders_via_the_artist_then_uploads(self):
        plex = MagicMock()
        artist = MagicMock()
        artist.render.return_value = b"IMG"
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode="text", title="{user}'s picks", style="neon"),
            _profile("Sam"),
            [],
            library_name="Movies",
            artist=artist,
            dry_run=False,
        )
        # The engine renders placeholders and dispatches to the "text" engine.
        assert artist.render.call_args.kwargs == {
            "title": "Sam's picks",
            "subtitle": "",
            "style": "neon",
            "engine": "text",
        }
        plex.upload_poster.assert_called_once_with("COLL", b"IMG")

    def test_ai_mode_dispatches_to_the_ai_engine(self):
        plex = MagicMock()
        artist = MagicMock()
        artist.render.return_value = b"IMG"
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode="ai", title="Hi"),
            _profile(),
            [],
            library_name="Movies",
            artist=artist,
            dry_run=False,
        )
        assert artist.render.call_args.kwargs["engine"] == "ai"

    def test_no_artist_skips_rendering(self):
        plex = MagicMock()
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode="text", title="x"),
            _profile(),
            [],
            library_name="Movies",
            artist=None,
            dry_run=False,
        )
        plex.upload_poster.assert_not_called()

    @pytest.mark.parametrize("mode", ["upload", "text", "ai"])
    def test_dry_run_never_writes_or_renders(self, mode):
        plex, artist = MagicMock(), MagicMock()
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode=mode, image=b"x", title="Hi"),
            _profile(),
            [],
            library_name="Movies",
            artist=artist,
            dry_run=True,
        )
        plex.upload_poster.assert_not_called()
        artist.render.assert_not_called()

    @pytest.mark.parametrize("poster", [None, PosterSpec(mode="")])
    def test_no_poster_is_a_noop(self, poster):
        plex = MagicMock()
        apply_poster(plex, "COLL", poster, _profile(), [], library_name="Movies", artist=None, dry_run=False)
        plex.upload_poster.assert_not_called()

    def test_upload_failure_never_breaks_delivery(self):
        plex = MagicMock()
        plex.upload_poster.side_effect = RuntimeError("PMS down")
        apply_poster(  # must not raise — a poster is cosmetic
            plex,
            "COLL",
            PosterSpec(mode="upload", image=b"x"),
            _profile(),
            [],
            library_name="Movies",
            artist=None,
            dry_run=False,
        )
        plex.upload_poster.assert_called_once()

    def test_empty_rendered_image_leaves_plex_artwork(self):
        plex, artist = MagicMock(), MagicMock()
        artist.render.return_value = None
        apply_poster(
            plex,
            "COLL",
            PosterSpec(mode="text", title="x"),
            _profile(),
            [],
            library_name="Movies",
            artist=artist,
            dry_run=False,
        )
        plex.upload_poster.assert_not_called()


class TestRenderPosterText:
    def test_fills_user_and_library(self):
        assert render_poster_text("{user} in {library_name}", _profile("Jo"), [], "Movies") == "Jo in Movies"

    def test_blank_field_collapses_to_empty(self):
        assert render_poster_text("   ", _profile(), [], "Movies") == ""

    def test_top_seed_with_no_seed_is_dropped(self):
        assert render_poster_text("Because you watched {top_seed}", _profile(), [], "Movies") == ""


class TestImageProviderStatus:
    """Only OpenAI/Google with a key can generate AI images (the text engine always works)."""

    class _Store:
        def __init__(self, values: dict):
            self._values = values

        def get(self, key: str):
            return self._values.get(key)

    @pytest.mark.parametrize(
        ("values", "capable"),
        [
            pytest.param({"curator.provider": "anthropic", "curator.api_key": "k"}, False, id="anthropic"),
            pytest.param({"curator.provider": "openai_compatible"}, False, id="local"),
            pytest.param({"curator.provider": ""}, False, id="no-provider"),
            pytest.param({"curator.provider": "openai", "curator.api_key": ""}, False, id="openai-without-key"),
            pytest.param({"curator.provider": "google", "curator.api_key": ""}, False, id="google-without-key"),
            pytest.param({"curator.provider": "openai", "curator.api_key": "k"}, True, id="openai-with-key"),
            pytest.param({"curator.provider": "google", "curator.api_key": "k"}, True, id="google-with-key"),
        ],
    )
    def test_only_openai_or_google_with_a_key_is_capable(self, values: dict, capable: bool):
        assert image_provider_status(self._Store(values))["capable"] is capable

    def test_anthropic_says_which_providers_can(self):
        status = image_provider_status(self._Store({"curator.provider": "anthropic", "curator.api_key": "k"}))
        assert "OpenAI or Google" in status["reason"]


class TestImageStorage:
    def test_upload_roundtrip(self, sessions):
        with sessions() as session:
            store_upload(session, 5, b"IMG", "image/jpeg")
            session.commit()
        with sessions() as session:
            assert load_upload(session, 5) == (b"IMG", "image/jpeg")

    def test_missing_upload_is_none(self, sessions):
        with sessions() as session:
            assert load_upload(session, 999) is None

    def test_storing_the_same_key_twice_upserts_without_erroring(self, sessions):
        # The concurrency bug the e2e caught: two stores of the same key must not UNIQUE-violate.
        with sessions() as session:
            store_upload(session, 7, b"ONE", "image/png")
            session.commit()
        with sessions() as session:
            store_upload(session, 7, b"TWO", "image/jpeg")
            session.commit()
        with sessions() as session:
            assert load_upload(session, 7) == (b"TWO", "image/jpeg")

    def test_clear_removes_only_this_rows_upload(self, sessions):
        with sessions() as session:
            store_upload(session, 1, b"A", "image/png")
            store_upload(session, 2, b"B", "image/png")
            session.commit()
        with sessions() as session:
            clear_assets(session, 1)
            session.commit()
        with sessions() as session:
            assert load_upload(session, 1) is None
            assert load_upload(session, 2) == (b"B", "image/png")


class TestPosterStudio:
    """The studio dispatches by engine, caches by (engine, text, style), and returns None for AI with
    no provider."""

    def test_text_engine_caches_and_serves(self, sessions, monkeypatch):
        import shortlist.server.services.rows.poster_service as svc

        renders = MagicMock(side_effect=[b"TEXTIMG"])
        monkeypatch.setattr(svc, "render_text_poster", renders)
        studio = PosterStudio(sessions, ai=None)
        assert studio.render(title="Hi", subtitle="", style="", engine="text") == b"TEXTIMG"
        assert studio.render(title="Hi", subtitle="", style="", engine="text") == b"TEXTIMG"
        renders.assert_called_once()  # second call hit the DB cache
        with sessions() as session:
            assert load_generated(session, poster_seed("text", "Hi", "", "")) == b"TEXTIMG"

    def test_a_different_style_is_its_own_cache_entry(self, sessions, monkeypatch):
        import shortlist.server.services.rows.poster_service as svc

        renders = MagicMock(side_effect=[b"NEON", b"NOIR"])
        monkeypatch.setattr(svc, "render_text_poster", renders)
        studio = PosterStudio(sessions, ai=None)

        images = [
            studio.render(title="Hi", subtitle="", style=style, engine="text")
            for style in ("neon", "noir", "neon", "noir")
        ]

        assert images == [b"NEON", b"NOIR", b"NEON", b"NOIR"]
        assert renders.call_count == 2

    def test_the_ai_engine_never_gets_the_text_engines_image(self, sessions, monkeypatch):
        import shortlist.server.services.rows.poster_service as svc

        monkeypatch.setattr(svc, "render_text_poster", MagicMock(return_value=b"TEXTIMG"))
        ai = MagicMock()
        ai.render.return_value = b"AIIMG"
        studio = PosterStudio(sessions, ai=ai)

        assert studio.render(title="Hi", subtitle="", style="", engine="text") == b"TEXTIMG"
        assert studio.render(title="Hi", subtitle="", style="", engine="ai") == b"AIIMG"

    def test_ai_engine_without_provider_returns_none(self, sessions):
        studio = PosterStudio(sessions, ai=None)
        assert studio.render(title="Hi", subtitle="", style="", engine="ai") is None

    def test_ai_engine_uses_the_injected_artist(self, sessions):
        ai = MagicMock()
        ai.render.return_value = b"AIIMG"
        studio = PosterStudio(sessions, ai=ai)
        assert studio.render(title="Hi", subtitle="Sub", style="noir", engine="ai") == b"AIIMG"
        assert studio.render(title="Hi", subtitle="Sub", style="noir", engine="ai") == b"AIIMG"  # from the cache
        ai.render.assert_called_once_with(title="Hi", subtitle="Sub", style="noir", engine="ai")


class TestProviderArtists:
    """The real render clients (SDKs mocked): assert the request kwargs the SUT controls and that the
    provider-specific response shape is decoded to bytes."""

    def test_openai_artist_sends_the_right_request_and_decodes_b64(self, monkeypatch):
        import base64
        import sys

        from shortlist.server.services.rows.poster_service import OPENAI_IMAGE_MODEL, _OpenAIArtist

        fake_openai = MagicMock()
        client = fake_openai.OpenAI.return_value
        client.images.generate.return_value = MagicMock(
            data=[MagicMock(b64_json=base64.b64encode(b"IMGBYTES").decode())]
        )
        monkeypatch.setitem(sys.modules, "openai", fake_openai)

        out = _OpenAIArtist("sk-test").render(title="T", subtitle="S", style="noir", engine="ai")

        assert out == b"IMGBYTES"
        assert fake_openai.OpenAI.call_args.kwargs["api_key"] == "sk-test"
        call = client.images.generate.call_args
        assert call.kwargs["model"] == OPENAI_IMAGE_MODEL
        assert call.kwargs["size"] == "1024x1536"  # portrait 2:3
        assert call.kwargs["n"] == 1
        assert "T" in call.kwargs["prompt"] and "noir" in call.kwargs["prompt"]

    def test_openai_artist_returns_none_when_no_data(self, monkeypatch):
        import sys

        from shortlist.server.services.rows.poster_service import _OpenAIArtist

        fake_openai = MagicMock()
        fake_openai.OpenAI.return_value.images.generate.return_value = MagicMock(data=[])
        monkeypatch.setitem(sys.modules, "openai", fake_openai)
        assert _OpenAIArtist("sk").render(title="T", subtitle="", style="", engine="ai") is None


class TestPosterReset:
    """Reverting a row to Plex default — must scope to OUR labels and hand thumb control back to Plex."""

    def test_reset_row_posters_targets_only_matching_titles(self, engine_config):
        from shortlist.engine.plex.delivery import reset_row_posters

        plex = MagicMock()
        section = MagicMock()
        section.title = "Movies"
        plex.sections.return_value = [section]
        keep, target = MagicMock(), MagicMock()
        keep.title, target.title = "Other Row", "Weekend Picks"
        plex.find_owned_collections.return_value = [keep, target]

        reset = reset_row_posters(
            plex, failed=[], label=f"{LABEL_PREFIX}_alex", displays={"Weekend Picks"}, dry_run=False
        )
        plex.reset_poster.assert_called_once_with(target)  # only the targeted title, not the other row
        assert reset == ["Movies"]

    def test_reset_row_posters_refuses_a_foreign_label(self, engine_config):
        from shortlist.engine.plex.delivery import reset_row_posters

        plex = MagicMock()
        assert reset_row_posters(plex, failed=[], label="kometa_movies", displays=None, dry_run=False) == []
        plex.sections.assert_not_called()  # never even scans under a non-Shortlist label

    def test_reset_row_posters_dry_run_reports_without_writing(self, engine_config):
        from shortlist.engine.plex.delivery import reset_row_posters

        plex = MagicMock()
        section = MagicMock()
        section.title = "Movies"
        plex.sections.return_value = [section]
        coll = MagicMock()
        coll.title = "Weekend Picks"
        plex.find_owned_collections.return_value = [coll]
        reset = reset_row_posters(plex, failed=[], label=f"{LABEL_PREFIX}_alex", displays=None, dry_run=True)
        plex.reset_poster.assert_not_called()
        assert reset == ["Movies"]

    def test_a_collection_plex_will_not_reset_does_not_stop_the_rest(self):
        from shortlist.engine.plex.delivery import reset_row_posters

        section = MagicMock()
        section.title = "Movies"
        stuck, fine = MagicMock(title="Weekend Picks"), MagicMock(title="Weekend Picks")
        plex = MagicMock()
        plex.sections.return_value = [section, section]
        plex.find_owned_collections.side_effect = [[stuck], [fine]]
        plex.reset_poster.side_effect = [RuntimeError("http://pms?X-Plex-Token=secret"), None]
        failed: list[str] = []

        reset = reset_row_posters(plex, failed=failed, label=f"{LABEL_PREFIX}_alex", displays=None, dry_run=False)

        assert [c.args[0] for c in plex.reset_poster.call_args_list] == [stuck, fine]
        assert reset == ["Movies"]
        assert failed == ["Movies (RuntimeError)"]

    def test_reset_poster_selects_a_plex_default_and_unlocks(self, mock_plex):
        coll = MagicMock()
        ours, plex_default = MagicMock(), MagicMock()
        ours.provider, plex_default.provider = "upload", "gracenote"
        coll.posters.return_value = [ours, plex_default]
        mock_plex.reset_poster(coll)
        coll.setPoster.assert_called_once_with(plex_default)
        coll.unlockPoster.assert_called_once()

    def test_reset_poster_unlocks_even_with_no_default(self, mock_plex):
        coll = MagicMock()
        only_ours = MagicMock()
        only_ours.provider = "upload"
        coll.posters.return_value = [only_ours]
        mock_plex.reset_poster(coll)
        coll.setPoster.assert_not_called()
        coll.unlockPoster.assert_called_once()


class TestRenderTextPoster:
    def test_produces_a_portrait_png(self):
        from shortlist.server.services.rows.poster_service import render_text_poster

        image = render_text_poster("Weekend Picks", "Hand-picked for you", "vibrant")
        assert image is not None and image[:8] == b"\x89PNG\r\n\x1a\n"

        with Image.open(io.BytesIO(image)) as img:
            assert img.size == (1000, 1500)  # 2:3 portrait

    def test_an_emoji_is_left_out_and_a_poster_cached_with_one_is_not_reused(self):
        """The font has none, so each came out as an empty box."""
        assert render_text_poster("✨ Movies for You", "", "") == render_text_poster("Movies for You", "", "")
        assert poster_seed("text", "✨ Movies for You", "", "") == poster_seed("text", "Movies for You", "", "")
        assert poster_seed("ai", "✨ Movies for You", "", "") != poster_seed("ai", "Movies for You", "", "")

    def test_same_text_is_deterministic(self):
        from shortlist.server.services.rows.poster_service import render_text_poster

        assert render_text_poster("A", "B", "c") == render_text_poster("A", "B", "c")

    @pytest.mark.parametrize("subtitle", ["", "Sub"])
    def test_the_bar_above_the_title_is_centred(self, subtitle: str):
        with Image.open(io.BytesIO(render_text_poster("Picks", subtitle, ""))) as img:
            white = [x for x in range(1000) for y in range(1500) if img.getpixel((x, y)) == (255, 255, 255)]

        assert (min(white), max(white)) == (440, 559)

    def test_a_subtitle_the_font_cannot_draw_is_left_out(self):
        assert render_text_poster("Picks", "漢字", "") == render_text_poster("Picks", "", "")

    def test_without_pillow_no_title_is_called_unreadable(self, monkeypatch):
        """The Rows page asks this of every row with a text poster."""
        poster_service._font_can_draw.cache_clear()
        monkeypatch.setitem(sys.modules, "PIL", None)

        assert title_unreadable("千と千尋の神隠し") is False

    def test_a_font_that_cannot_be_read_calls_no_title_unreadable(self, monkeypatch, tmp_path):
        poster_service._font_can_draw.cache_clear()
        monkeypatch.setattr(poster_service, "_FONT_PATH", tmp_path / "gone.ttf")

        assert title_unreadable("千と千尋の神隠し") is False

    def test_a_title_the_font_cannot_draw_keeps_plexs_picture(self):
        assert render_text_poster("Picks for 漢字", "Sub", "") is None

    def test_over_artwork_a_title_the_font_cannot_draw_is_left_out(self):
        artwork = render_text_poster("Art", "", "")

        drawn = render_text_poster("漢字", "Sub", "", artwork=artwork)

        assert drawn == render_text_poster("", "Sub", "", artwork=artwork)

    def test_accented_greek_and_cyrillic_titles_are_drawn(self):
        assert render_text_poster("Zoë Ωμέγα Жизнь", "", "") is not None

    def test_posters_cached_with_the_old_bar_are_drawn_again(self):
        assert poster_seed("text", "Picks", "", "").startswith("text4|")


class TestNormalizeUpload:
    def test_an_image_with_too_many_pixels_is_refused_before_it_is_decoded(self, monkeypatch):
        import shortlist.server.services.rows.poster_service as svc

        buf = io.BytesIO()
        Image.new("RGB", (20, 30), "navy").save(buf, format="PNG")
        monkeypatch.setattr(svc, "_MAX_UPLOAD_PIXELS", 100)

        def decoded(*args, **kwargs):
            raise AssertionError("the image was decoded before its size was checked")

        monkeypatch.setattr(Image.Image, "convert", decoded)
        monkeypatch.setattr(Image.Image, "load", decoded)

        with pytest.raises(ValueError, match="too large to process"):
            svc.normalize_upload(buf.getvalue())

    def test_converts_and_downscales_with_pillow(self):

        from shortlist.server.services.rows.poster_service import normalize_upload

        buf = io.BytesIO()
        Image.new("RGB", (1600, 2400), "navy").save(buf, format="PNG")
        image, content_type = normalize_upload(buf.getvalue())
        assert content_type == "image/jpeg"
        with Image.open(io.BytesIO(image)) as out:
            assert max(out.size) <= 1500

    def test_applies_the_cameras_rotation_tag_before_dropping_it(self):

        from shortlist.server.services.rows.poster_service import normalize_upload

        photo = Image.new("RGB", (400, 300), "navy")
        exif = photo.getexif()
        exif[0x0112] = 6  # Orientation: rotate 90 degrees, how a phone stores a portrait shot
        buf = io.BytesIO()
        photo.save(buf, format="JPEG", exif=exif)

        image, _ = normalize_upload(buf.getvalue())

        with Image.open(io.BytesIO(image)) as out:
            assert out.size == (300, 400)

    @pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
    def test_transparent_areas_become_black_whatever_colour_hides_under_them(self, mode: str):

        from shortlist.server.services.rows.poster_service import normalize_upload

        clear = Image.new("RGBA", (20, 30), (255, 255, 255, 0))
        buf = io.BytesIO()
        clear.convert(mode).save(buf, format="PNG")

        image, _ = normalize_upload(buf.getvalue())

        with Image.open(io.BytesIO(image)) as out:
            assert max(out.getpixel((10, 15))) < 10

    def test_rejects_non_image_with_pillow(self):
        from shortlist.server.services.rows.poster_service import normalize_upload

        with pytest.raises(ValueError):
            normalize_upload(b"this is not an image")


class TestWhetherAPosterExists:
    """The Rows list asks only whether there is an image, so these must not read it."""

    def test_an_uploaded_image_is_reported_without_being_loaded(self, sessions):
        from sqlalchemy import event

        with sessions() as session:
            store_upload(session, 1, b"image-bytes", "image/png")
            session.commit()
        statements: list[str] = []

        def record(_conn, _cursor, statement, *_rest) -> None:
            statements.append(statement)

        event.listen(sessions.kw["bind"], "before_cursor_execute", record)
        with sessions() as session:
            assert has_upload(session, 1) is True
            assert has_upload(session, 2) is False
            assert has_preview(session, "text", "Title", "", "") is False

        assert statements and not any("poster_assets.image" in statement for statement in statements)


class TestPostersAreDrawnOutsideTheWriteLock:
    """An image model can take minutes, and every row on the run queues for the one Plex write lock."""

    def test_a_delivered_row_uploads_a_poster_drawn_before_the_lock_was_taken(self):
        from threading import Lock
        from types import SimpleNamespace

        from shortlist.engine.clients.plex_pms import PlexClient
        from shortlist.engine.models import EngineConfig, PosterSpec, RowSpec, UserRunReport

        movies = _section("Movies", "movie", 1)
        plex = MagicMock(spec=PlexClient)
        plex.find_owned_collections.return_value = []
        _labelling_plex_mock(plex)
        plex.fetch_items.side_effect = lambda keys: ([MagicMock(ratingKey=k) for k in keys], [])
        plex.create_collection.return_value = MagicMock(ratingKey=9, labels=[])
        lock = Lock()
        held_while_drawing: list[bool] = []

        class Artist:
            def render(self, **request):
                held_while_drawing.append(lock.locked())
                return f"image of {request['title']}".encode()

        ctx = SimpleNamespace(
            plex=plex,
            write_lock=lock,
            cancelled=lambda: False,
            progress=None,
            delivered_keys={},
            delivered_details={},
            delivery_sections=[movies],
            section_index={str(movies.key): {1: 1001, 2: 1002}},
            poster_artist=Artist(),
        )
        policy = SimpleNamespace(
            ctx=ctx, user=make_profile(), cfg=EngineConfig(), report=UserRunReport(username="sarah", slug="sarah")
        )
        spec = RowSpec(slug="gems", name_template="Gems", size=5, poster=PosterSpec(mode="ai", title="For {user}"))

        row_delivery.deliver_row(
            policy, spec, picks(), {str(movies.key): picks()}, sole_row=True, stored_labels={}, order_work=None
        )

        assert held_while_drawing == [False]
        collection = plex.create_collection.return_value
        plex.upload_poster.assert_called_once_with(collection, b"image of For sarah")

    def test_a_film_title_the_font_cannot_draw_is_left_off(self):
        """Else the row is renamed on Plex and its poster still names the film before."""
        movies = _section("Movies", "movie", 1)
        row = [replace(pick, seed_title="千と千尋の神隠し") for pick in picks()]
        poster = PosterSpec(mode="text", title="Because you watched {top_seed}", subtitle="{user}")
        spec = RowSpec(slug="byw", name_template="Because you watched {top_seed}", size=5, poster=poster)
        asked: list[str] = []

        class Artist:
            def render(self, *, title, subtitle, style, engine, personal=False):
                asked.append(title)
                return render_text_poster(title, subtitle, style)

        drawn = draw_posters(
            _profile(),
            row,
            SimpleNamespace(dry_run=False, row_name_template=""),
            spec,
            sections=[movies],
            section_index={"1": {pick.tmdb_id: pick.rating_key for pick in row}},
            section_picks={"1": row},
            artist=Artist(),
        )

        assert asked == ["Because you watched 千と千尋の神隠し", "Because you watched"]
        assert drawn.render(**poster_request(poster, _profile(), row, "Movies")) == render_text_poster(
            "Because you watched", "Alex", ""
        )

    def test_a_dry_run_draws_nothing(self):
        from shortlist.engine.models import EngineConfig, PosterSpec, RowSpec
        from shortlist.engine.rows.posters import draw_posters

        movies = _section("Movies", "movie", 1)
        artist = MagicMock()
        spec = RowSpec(slug="gems", name_template="Gems", size=5, poster=PosterSpec(mode="ai", title="Gems"))

        draw_posters(
            make_profile(),
            picks(),
            EngineConfig(dry_run=True),
            spec,
            sections=[movies],
            section_index={movies.key: {1: 1001}},
            section_picks={movies.key: picks()},
            artist=artist,
        )

        artist.render.assert_not_called()

    def test_people_drawing_the_same_poster_at_once_pay_for_one_image(self, app_sessions):
        import threading

        from shortlist.server.services.rows.poster_service import PosterStudio

        drawing, release = threading.Event(), threading.Event()

        def draw(**_):
            drawing.set()
            release.wait(5)
            return b"image"

        ai = MagicMock()
        ai.render.side_effect = draw
        studio = PosterStudio(app_sessions, ai)
        results: list = []
        threads = [
            threading.Thread(
                target=lambda: results.append(studio.render(title="Gems", subtitle="", style="", engine="ai"))
            )
            for _ in range(2)
        ]
        threads[0].start()
        assert drawing.wait(5)
        threads[1].start()
        release.set()
        for thread in threads:
            thread.join(5)

        assert results == [b"image", b"image"]
        assert ai.render.call_count == 1


class TestOpenAIImageRetries:
    def test_a_stalled_image_request_is_retried_as_often_as_the_curators(self, monkeypatch):
        import sys

        from shortlist.engine.provider_calls import PROVIDER_MAX_RETRIES
        from shortlist.server.services.rows.poster_service import _OpenAIArtist

        fake_openai = MagicMock()
        fake_openai.OpenAI.return_value.images.generate.return_value = MagicMock(data=[])
        monkeypatch.setitem(sys.modules, "openai", fake_openai)

        _OpenAIArtist("sk-test").render(title="T", subtitle="", style="", engine="ai")

        assert fake_openai.OpenAI.call_args.kwargs["max_retries"] == PROVIDER_MAX_RETRIES


class TestCachedPosterRetention:
    """Cached renders are pruned once unused; an upload is the owner's and is never deleted."""

    @staticmethod
    def _age(sessions, days: int) -> None:
        with sessions() as session:
            session.query(PosterAsset).update({PosterAsset.updated_at: utcnow() - timedelta(days=days)})
            session.commit()

    @staticmethod
    def _stored(sessions) -> set[str]:
        with sessions() as session:
            return {bytes(image).decode() for (image,) in session.query(PosterAsset.image)}

    def _studio_with_one_of_each(self, sessions, monkeypatch) -> PosterStudio:
        import shortlist.server.services.rows.poster_service as svc

        monkeypatch.setattr(svc, "render_text_poster", lambda *args: b"TEXT")
        artist = MagicMock()
        artist.render.return_value = b"AI"
        studio = PosterStudio(sessions, artist)
        studio.render(title="Hi", subtitle="", style="", engine="text")
        studio.render(title="Hi", subtitle="", style="", engine="ai")
        with sessions() as session:
            store_upload(session, 1, b"UPLOAD", "image/png")
            session.commit()
        return studio

    @pytest.mark.parametrize(
        ("days", "kept"),
        [(29, {"TEXT", "AI", "UPLOAD"}), (31, {"AI", "UPLOAD"}), (399, {"AI", "UPLOAD"}), (401, {"UPLOAD"})],
    )
    def test_each_kind_has_its_own_window(self, sessions, monkeypatch, days, kept):
        self._studio_with_one_of_each(sessions, monkeypatch)
        self._age(sessions, days)

        with sessions() as session:
            prune_generated(session)
            session.commit()

        assert self._stored(sessions) == kept

    def test_a_cache_hit_counts_as_use(self, sessions, monkeypatch):
        studio = self._studio_with_one_of_each(sessions, monkeypatch)
        self._age(sessions, 401)

        studio.render(title="Hi", subtitle="", style="", engine="text")
        studio.render(title="Hi", subtitle="", style="", engine="ai")
        with sessions() as session:
            assert prune_generated(session) == 0

        assert self._stored(sessions) == {"TEXT", "AI", "UPLOAD"}


class TestAiImageCounts:
    def test_drawn_and_failed_images_are_counted_and_cache_hits_are_not(self, sessions):
        artist = MagicMock()
        artist.render.side_effect = [b"AI", None, RuntimeError("quota")]
        studio = PosterStudio(sessions, artist)

        studio.render(title="One", subtitle="", style="", engine="ai")
        studio.render(title="One", subtitle="", style="", engine="ai")
        studio.render(title="Two", subtitle="", style="", engine="ai")
        with pytest.raises(RuntimeError):
            studio.render(title="Three", subtitle="", style="", engine="ai")

        assert (studio.images_generated, studio.images_failed) == (1, 2)


def _png(colour: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1024, 1536), colour).save(out, format="PNG")
    return out.getvalue()


class TestPersonalTextIsNeverSentToTheImageProvider:
    """A poster whose text is about one person is drawn here; the provider only makes the artwork."""

    @staticmethod
    def _studio(sessions) -> tuple[PosterStudio, MagicMock]:
        artist = MagicMock()
        artist.render.return_value = _png()
        return PosterStudio(sessions, artist), artist

    @staticmethod
    def _apply(studio: PosterStudio, poster: PosterSpec, name: str, seeded: list | None = None) -> bytes:
        plex = MagicMock()
        apply_poster(
            plex, "COLL", poster, _profile(name), seeded or [], library_name="Movies", artist=studio, dry_run=False
        )
        return plex.upload_poster.call_args.args[1]

    @pytest.mark.parametrize(
        "poster",
        [
            PosterSpec(mode="ai", title="{user}'s picks", style="noir"),
            PosterSpec(mode="ai", title="Hi", subtitle="Because you watched {top_seed}", style="noir"),
        ],
    )
    def test_only_the_style_is_sent_and_one_artwork_serves_everyone(self, sessions, poster):
        studio, artist = self._studio(sessions)
        watched = [replace(pick, seed_title="Heat") for pick in picks(1)]

        drawn = [self._apply(studio, poster, name, watched) for name in ("Priya", "Tobias")]

        assert [c.kwargs for c in artist.render.call_args_list] == [
            {"title": "", "subtitle": "", "style": "noir", "engine": "ai"}
        ]
        assert all(image != _png() for image in drawn), "the words are drawn onto the artwork"

    def test_each_person_still_gets_their_own_words(self, sessions):
        studio, _ = self._studio(sessions)
        poster = PosterSpec(mode="ai", title="{user}'s picks")

        assert self._apply(studio, poster, "Priya") != self._apply(studio, poster, "Tobias")

    def test_text_about_nobody_is_sent_as_it_always_was(self, sessions):
        studio, artist = self._studio(sessions)

        self._apply(studio, PosterSpec(mode="ai", title="New in {library_name}", style="noir"), "Priya")

        assert artist.render.call_args.kwargs == {
            "title": "New in Movies",
            "subtitle": "",
            "style": "noir",
            "engine": "ai",
        }

    @pytest.mark.parametrize(("own", "sent"), [(True, ""), (False, "Heists")])
    def test_a_persons_own_theme_is_personal_and_the_rows_theme_is_not(self, sessions, own, sent):
        theme = SimpleNamespace(name="Heists", emoji="")
        row_theme = SimpleNamespace(name="Westerns", emoji="")
        spec = RowSpec(
            slug="explore",
            name_template="{theme}",
            size=10,
            poster=PosterSpec(mode="ai", title="{theme}"),
            theme=theme,
            person_themes=(("priya", theme if own else row_theme),),
        )
        studio, artist = self._studio(sessions)

        self._apply(studio, season_poster(spec), "Priya")

        assert artist.render.call_args.kwargs["title"] == sent

    def test_the_editor_preview_asks_for_artwork_only_and_is_then_cached(self, sessions):
        studio, artist = self._studio(sessions)

        image = preview_poster(studio, "ai", "{user}'s picks", "", "noir")

        assert artist.render.call_args.kwargs["title"] == ""
        with sessions() as session:
            assert has_preview(session, "ai", "{user}'s picks", "", "noir")
            assert load_preview(session, "ai", "{user}'s picks", "", "noir") == image

    def test_a_prompt_with_no_words_asks_for_none(self):
        assert "No text" in ai_image_prompt("", "", "noir")
        assert "No text" not in ai_image_prompt("Hi", "", "noir")


class TestTextPosterFont:
    @pytest.mark.parametrize("char", ["é", "ñ", "Ł", "ğ", "Ж", "Ω", "\u2013", "\u2014"])
    def test_accented_greek_cyrillic_and_dashes_have_their_own_glyph(self, char):
        font = poster_font(96)
        missing = bytes(font.getmask("\ue000"))

        assert bytes(font.getmask(char)) != missing

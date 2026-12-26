"""What `author_theme` charges when a call or a check fails, and what a refinement keeps of the owner's picks."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.engine.models import MediaType, RowLimits
from shortlist.engine.themes.themes import ThemePick, ThemeSpec
from shortlist.server.services.themes.theme_author import ThemeAuthorError
from shortlist.server.services.themes.theme_models import ThemeIn, refuse_unusable, spec_view
from tests.unit.server.services.themes.theme_author_support import _answer, _Curator, _run, _Tmdb


class _RecordingCurator(_Curator):
    """Sets its count inside the call, as the real providers do."""

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        answer = super().complete(system, user, max_tokens=max_tokens)
        self.last_tokens = 321
        return answer


def _theme(picks: tuple[ThemePick, ...]) -> ThemeSpec:
    return ThemeSpec(
        slug="t",
        name="T",
        emoji=None,
        media=(MediaType.MOVIE,),
        tags=(),
        genres=(),
        excluded_genres=(),
        collections=(),
        picks=picks,
        rules=RowLimits(),
        min_votes=None,
    )


class TestWhatAFailureCosts:
    def test_a_tmdb_failure_after_the_reply_keeps_the_cost_and_hides_the_error_text(self):
        class _Down(_Tmdb):
            def discover_all(self, media, params):
                raise RuntimeError("secret-bearing url")

        with pytest.raises(ThemeAuthorError) as error:
            _run(_answer(), _Down(), curator=_RecordingCurator(_answer()))

        assert (error.value.tokens, error.value.answered) == (321, True)
        assert "secret-bearing" not in str(error.value)
        assert "TMDB or Plex" in str(error.value)


class TestARefinementAndTheOwnersPicks:
    def test_an_owner_pick_the_ai_names_again_stays_the_owners(self):
        owner = ThemePick(1, MediaType.MOVIE, "owner", "Mine.")

        first, _ = _run(_answer(), current=_theme((owner,)))
        second, _ = _run(_answer(titles=[]), current=first.spec)

        assert [(p.tmdb_id, p.origin, p.reason) for p in first.spec.picks] == [
            (2, "ai", "That box."),
            (1, "owner", "Mine."),
        ]
        assert second.spec.picks == (owner,)

    def test_the_ais_additions_give_way_so_a_long_theme_can_still_be_saved(self):
        owned = tuple(ThemePick(n, MediaType.MOVIE, "owner", None) for n in range(1000, 1199))

        class _UnknownIsNone(_Tmdb):
            def list_item(self, tmdb_id, media):
                return super().list_item(tmdb_id, media) if tmdb_id in self.by_id else None

        draft, _ = _run(_answer(), _UnknownIsNone(), current=_theme(owned))

        assert [p.tmdb_id for p in draft.spec.picks] == [1, *range(1000, 1199)]
        ThemeIn.model_validate(spec_view(draft.spec, brief="b", origin="ai", titles={}, tag_names={}))


class TestGenresAreForFilmsOnly:
    def test_a_shows_only_theme_is_stored_without_genres(self):
        titles = [{"media": "show", "title": "Severance", "year": 2022, "reason": "Odd office."}]

        draft, curator = _run(_answer(titles=titles, genres=["Thriller"]), media=MediaType.SHOW)

        assert draft.spec.media == (MediaType.SHOW,)
        assert draft.spec.genres == ()
        assert "genres only match films" in curator.calls[0][0]

    def test_genres_alone_do_not_make_a_shows_only_theme(self):
        with pytest.raises(ThemeAuthorError):
            _run(_answer(titles=[], tags=[], genres=["Thriller"]), media=MediaType.SHOW)

    @pytest.mark.parametrize("media", [["show"], ["movie", "show"]])
    def test_a_save_counts_genres_only_when_the_theme_covers_films(self, media: list[str]):
        draft = ThemeIn(name="T", media=media, genres=["thriller"])

        if "movie" in media:
            refuse_unusable(draft)
            return
        with pytest.raises(HTTPException) as error:
            refuse_unusable(draft)
        assert error.value.status_code == 422
        assert "Genres only match films" in error.value.detail

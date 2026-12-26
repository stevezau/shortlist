"""Proof, per template, that the app can actually deliver what each row template promises.

The gallery is a set of claims — "needs 3 watchers", "watchlist order", "movies only". A tile
that produces an ordinary row is worse than no tile: it teaches the owner that the settings are
decorative. Two of them WERE hollow (the engine had no mode for a rewatch shelf, and none for
"unstarted"), which is what this file exists to stop recurring.

Two layers, because "supported" means two different things:

1. :class:`TestEveryTemplateSaves` — every field a template sets survives a real POST and comes back
   unchanged. Proves the OPTIONS exist end to end (schema, column, serialiser), not just in the UI.
2. :class:`TestEveryTemplateDelivers` — the template's values drive the REAL engine against the fake
   PMS, and the delivered row is asserted against that template's specific claim. Proves the DATA and
   behaviour exist, which is the half a round-trip test cannot see.

Each behavioural claim below was checked by BREAKING the mechanism it depends on and confirming this
file catches it: disabling the rewatch ordering, the started-shows filter, the min_watchers floor and
the per-row seed cap each fails exactly one test here and nothing else.

The two media claims ("Movies only", "TV only") are the exception, and honestly so: media is enforced
at five independent points — the history is narrowed before seeds are derived, the row targets only
libraries of its type, libraries no row targets are never even indexed, the pool is filtered, and the
per-section loop filters again. Disabling two of them at once still produced no leak, so these two
assertions are correct but their teeth are unproven; the redundancy is the actual guarantee.

The template values are parsed out of the shipped ``web/src/lib/rows/row-templates.generated.ts`` rather than
restated here, so this cannot silently drift from what actually ships. If that file's shape changes, the
parser fails loudly (see :func:`_load_templates`) instead of quietly testing nothing.
"""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

from dataclasses import replace

import pytest

from shortlist.engine.models import MediaType
from tests.conftest import NOW, make_profile, make_watched, plextv_user
from tests.fakes.fake_plex import movie_title, show_title
from tests.integration.row_templates_support import (  # noqa: F401
    EXPECTED_IDS,
    TEMPLATES,
    _movies,
    _picks_by_row,
    _shows,
    _spec,
    engine_ctx,
)

# The `client` fixture comes from tests/integration/conftest.py — the same app fixture the
# `test_api_*.py` files use, so the two can never drift apart.


class TestEveryTemplateSaves:
    """Layer 1: every option a template sets exists all the way through the API."""

    # The AI template is not here: the API refuses its {theme} name on a row with no theme, so it cannot
    # round-trip bare. Its create/validate path is covered by the API tests for AI rows, and its delivery
    # by test_describe_a_row_fills_from_its_theme_with_no_curator_call below.
    @pytest.mark.parametrize("template_id", sorted(EXPECTED_IDS))
    def test_the_api_accepts_it_gives_it_back_unchanged_and_persists_it(self, template_id: str, client):
        values = TEMPLATES[template_id]

        created = client.post("/api/collections", json=values)
        assert created.status_code == 201, f"{template_id}: {created.text}"

        body = created.json()
        assert body["build"] == ("shared" if template_id in {"seasonal", "popular-here"} else "per_person")
        assert body["audience"] == "everyone"
        assert body["audience_user_ids"] == []
        for field, expected in values.items():
            assert body[field] == expected, f"{template_id}: {field} came back as {body[field]!r}, sent {expected!r}"

        # Round-tripping through the response object alone would pass even if the column didn't
        # exist — the value could be echoed from the request. Re-reading proves it was persisted.
        reloaded = next(c for c in client.get("/api/collections").json() if c["id"] == body["id"])
        assert reloaded["audience"] == "everyone"
        assert reloaded["audience_user_ids"] == []
        for field, expected in values.items():
            assert reloaded[field] == expected, f"{template_id}: {field} did not persist"


def _both_types(tmdb_id: int, media_type: MediaType):
    """`suggestions` keyed by the SEED's type — candidates inherit it, so this is the only way to get
    movies AND shows into one pool."""
    return _movies(10, 20) if media_type is MediaType.MOVIE else _shows(30, 40)


def _mixed_history():
    """Enough history to clear cold start, seeded by one MOVIE and one SHOW."""
    return [
        *[make_watched(f"Film {i}", days_ago=i, tmdb_id=900 + i) for i in range(1, 4)],
        make_watched("A Show", days_ago=5, media_type=MediaType.SHOW, tmdb_id=800, leaf_count=10),
    ]


class TestEveryTemplateDelivers:
    """Layer 2: the template's own values, through the real engine, produce what the tile claims."""

    def test_picked_for_you_gives_each_person_their_own_row(self, engine_ctx, mock_plextv):
        """Each person gets their own picks."""
        import shortlist.engine.pipeline as pipeline_mod

        engine_ctx.history_source.fetch.return_value = [
            make_watched("Seed", days_ago=i, rating_key=999) for i in range(1, 5)
        ]
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        engine_ctx.config.rows = [_spec("picked-for-you")]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]

        report = pipeline_mod.run(
            engine_ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)]
        )

        assert [u.username for u in report.users] == ["sarah", "mike"]
        assert all(u.picks for u in report.users), "each person gets their own picks, not a shared row"

    def test_because_you_watched_is_built_from_exactly_one_watch_and_named_after_it(self, engine_ctx, mock_plextv):
        """The row is built from one watch and named after it — the two must agree, or the row names one
        film and fills itself from thirty others."""
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.rows.titles import render_row_name

        engine_ctx.config.max_seeds = 30  # the global default the template must override
        # FOUR distinct watches: uncapped this is four searches, so "one" can only mean max_seeds=1.
        engine_ctx.history_source.fetch.return_value = [
            make_watched(f"Watch {i}", days_ago=i, tmdb_id=900 + i) for i in range(1, 5)
        ]
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        spec = _spec("because-you-watched")
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]
        profile = make_profile("sarah", account_id=100)

        report = pipeline_mod.run(engine_ctx, [profile])

        # ONE seed searched, not the whole history: one suggestions() call.
        assert engine_ctx.tmdb.suggestions.call_count == 1, (
            "the row must be built from ONE watch — four were available, so anything more means the "
            "title names one film while the contents come from the others"
        )
        # And the title renders that seed's REAL name — the same call delivery makes, so this is the
        # string Plex would actually show, not a reconstruction of it.
        picks = report.users[0].picks
        assert picks, "the row delivered nothing"
        rendered = render_row_name(spec.name_template, profile, picks, "Movies")
        assert "{top_seed}" not in rendered, f"the placeholder must resolve, got {rendered!r}"
        assert picks[0].seed_title and picks[0].seed_title in rendered, (
            f"the row must be named after the watch it was built from — {rendered!r} vs seed {picks[0].seed_title!r}"
        )

    def test_happy_to_see_again_leads_with_something_already_watched(self, engine_ctx, mock_plextv):
        """An already-watched title leads the row. `watched_pct` could never deliver this — it is a
        ceiling, so it permits finished titles but never PROMOTES them."""
        import shortlist.engine.pipeline as pipeline_mod

        engine_ctx.config.max_seeds = 1
        engine_ctx.history_source.fetch.return_value = [
            *[make_watched("Seed", days_ago=i, rating_key=999) for i in range(1, 5)],
            # Already finished, and the LOWEST rated — only the rewatch preference can put it first.
            make_watched(movie_title(20), days_ago=8, tmdb_id=20),
        ]
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        engine_ctx.config.rows = [_spec("seen-it-already")]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in _picks_by_row(report)["seen_it_already"]]
        assert delivered, "the row delivered nothing"
        assert delivered[0] == 20, f"an already-watched title must LEAD the row, got {delivered}"

    def test_your_requests_delivers_only_what_they_asked_for_newest_first(self, engine_ctx, mock_plextv):
        """Claims: Only the titles they asked for, "Newest first" — and the blurb's "once they are on Plex".

        The row is built from the request ledger the run reads once for everyone; here it is handed
        in directly, the way the pipeline's own tests do, because the proof is about what the row
        makes of it. A recommendation pool is offered too, so "only what they asked for" has
        something real to refuse.
        """
        from datetime import UTC, datetime, timedelta

        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.rows.requested import RequestedTitle, RequestLedger

        spec = _spec("your-requests")
        assert spec.requests_row, "the tile is a requests row"
        assert spec.requests_window_days == 90, "the tile promises a season's worth"

        def asked(tmdb_id: int, days_ago: int, *, on_disk: bool = True) -> RequestedTitle:
            at = datetime.now(UTC) - timedelta(days=days_ago)
            return RequestedTitle(
                tmdb_id=tmdb_id,
                media_type=MediaType.MOVIE,
                plex_account_id=100,
                requested_at=at,
                landed_at=at,
                on_disk=on_disk,
                seasons_landed=True,
                found_in=("overseerr",),
            )

        engine_ctx.request_ledger = RequestLedger(
            titles=[
                asked(10, 5),
                asked(20, 1),
                asked(30, 100),  # on Plex, but older than the 90-day window
                asked(555, 2, on_disk=False),  # asked for, not here yet
            ],
            complete=True,
        )
        engine_ctx.history_source.fetch.return_value = _mixed_history()
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in _picks_by_row(report)["your_requests"]]
        assert delivered == [20, 10], f"newest arrival first, only what landed inside the window, got {delivered}"
        engine_ctx.tmdb.suggestions.assert_not_called()
        assert all(p.sources == ["requests"] for p in report.users[0].picks)

    def test_from_your_watchlist_delivers_only_their_saved_titles_in_the_library_in_order(
        self, engine_ctx, mock_plextv
    ):
        """Claims: "Titles on a person's own Plex watchlist that are now in your library" and "Watchlist order".

        Built from the watchlist ledger the run reads once; handed in directly, as the requests proof does.
        A recommendation pool is offered too, so "only their saved titles" has something real to refuse.
        """
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.rows.watchlist import WatchlistLedger, WatchlistTitle

        spec = _spec("from-your-watchlist")
        assert spec.watchlist_row, "the tile is a watchlist row"

        def saved(tmdb_id: int) -> WatchlistTitle:
            return WatchlistTitle(tmdb_id=tmdb_id, media_type=MediaType.MOVIE, title=f"t{tmdb_id}")

        engine_ctx.watchlist_ledger = WatchlistLedger(
            titles={100: [saved(20), saved(555), saved(10)]},  # 555 is saved but not in the library
            read={100},
        )
        engine_ctx.history_source.fetch.return_value = _mixed_history()
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20, 30)
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in _picks_by_row(report)["from_your_watchlist"]]
        assert delivered == [20, 10], f"their saved titles that are in the library, in watchlist order, got {delivered}"
        engine_ctx.tmdb.suggestions.assert_not_called()
        assert all(p.sources == ["watchlist"] for p in report.users[0].picks)

    def test_fresh_finds_delivers_nothing_already_watched_and_rebuilds_nightly(self, engine_ctx, mock_plextv):
        """Nothing they have finished reaches the row, and it refreshes "Nightly"."""
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.rows.settings import effective_idle_hold_days

        engine_ctx.config.max_seeds = 1
        engine_ctx.config.watched_pct = 1.0
        engine_ctx.config.idle_hold_days = 90
        engine_ctx.history_source.fetch.return_value = [
            *[make_watched("Seed", days_ago=i, rating_key=999) for i in range(1, 5)],
            make_watched(movie_title(20), days_ago=8, tmdb_id=20),  # finished
        ]
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        spec = _spec("fresh-finds")
        assert effective_idle_hold_days(spec, engine_ctx.config) == 0
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in _picks_by_row(report)["fresh_finds"]]
        assert 20 not in delivered, "a finished title reached a row that promises nothing already watched"
        assert spec.refresh_days == 1, "the tile says nightly, so the cadence must BE every day"

    def test_from_the_vault_never_rebuilds_on_its_own(self):
        """The blurb's "not re-picked on a schedule"."""
        assert _spec("from-the-vault").refresh_days == 0

    def test_from_the_vault_excludes_watched_even_when_the_global_default_allows_it(self, engine_ctx, mock_plextv):
        import shortlist.engine.pipeline as pipeline_mod

        engine_ctx.config.watched_pct = 1.0
        engine_ctx.config.rows = [_spec("from-the-vault")]
        engine_ctx.history_source.fetch.return_value = [
            *_mixed_history(),
            make_watched(movie_title(20), days_ago=8, tmdb_id=20),
        ]
        engine_ctx.tmdb.suggestions.side_effect = _both_types
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in _picks_by_row(report)["from_the_vault"]]
        assert delivered, "the fake pool must have an unseen title to deliver"
        assert 20 not in delivered, "the vault promises unseen picks regardless of the global watched cap"

    def test_popular_on_this_server_is_shared_and_needs_several_watchers(self, engine_ctx, mock_plextv):
        """Claim: "Needs 3 watchers" — a title two people watched must not reach a public row."""
        import shortlist.engine.pipeline as pipeline_mod

        spec = _spec("popular-here")
        assert spec.shared, "the blurb says one row for everyone"
        assert spec.min_watchers == 3, "the tile says it needs 3 watchers"

        # The template counts the last 30 days, so the run has to happen when these watches did.
        engine_ctx.run_at = NOW
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        # THREE people watched title 900 and only two watched 901. Two is the engine's own floor for a
        # shared row, so only the template's 3 keeps 901 out.
        everyone = make_watched("Everyone Watched", days_ago=1, tmdb_id=900)
        two_of_them = make_watched("Two Watched", days_ago=2, tmdb_id=901)
        engine_ctx.history_source.fetch.side_effect = lambda user, **kw: (
            [everyone, two_of_them] if user.username in ("sarah", "mike") else [everyone]
        )
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike"), plextv_user(300, "amy")]

        report = pipeline_mod.run(
            engine_ctx,
            [
                make_profile("sarah", account_id=100),
                make_profile("mike", account_id=200),
                make_profile("amy", account_id=300),
            ],
        )

        shared_reports = [u for u in report.users if u.slug.startswith("shared")]
        assert shared_reports, "a shared row must build ONE 'Everyone' row, not a row per person"
        assert shared_reports[0].counts.history == 1, (
            "exactly one title had 3 watchers; a title two people watched must not have reached a public row"
        )
        assert [p.tmdb_id for p in shared_reports[0].picks] == [900]

    def test_movie_night_is_movies_only_ten_picks_and_weekly(self, engine_ctx, mock_plextv):
        """Claims: "Movies only" and "Weekly", and the blurb's ten films."""
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.rows.settings import effective_idle_hold_days

        spec = _spec("movie-night")
        engine_ctx.config.idle_hold_days = 90
        assert effective_idle_hold_days(spec, engine_ctx.config) == 0
        assert spec.media == "movie"
        assert spec.size == 10
        assert spec.refresh_days == 7, "the tile says weekly, so the cadence must BE weekly"

        # The pool holds movies AND shows, so "movies only" has something real to exclude.
        engine_ctx.history_source.fetch.return_value = _mixed_history()
        engine_ctx.tmdb.suggestions.side_effect = _both_types
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        picks = _picks_by_row(report)["movie_night"]
        assert picks, "the row delivered nothing"
        assert all(p.media_type is MediaType.MOVIE for p in picks), (
            f"a shows title reached a movies-only row: {[(p.tmdb_id, p.media_type) for p in picks]}"
        )

    def test_seasonal_follows_three_seasons_a_month_ahead_and_holds_only_the_season(self, engine_ctx, mock_plextv):
        """Claims: "Halloween, Christmas & Valentine's" and "Shows a month before", a nightly refresh, and
        that October's row is Halloween films, which only the season filter can keep."""
        from datetime import date

        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.models import RowSeason
        from shortlist.engine.rows.titles import render_row_name, resolve_row_template
        from shortlist.engine.themes import seasons

        values = TEMPLATES["seasonal"]
        assert values["seasons"] == ["valentines", "halloween", "christmas"]
        lead, after = values["season_lead_days"], values["season_after_days"]
        catalogue = seasons.BUILTIN_SEASONS
        assert seasons.shown_on(values["seasons"], lead, after, date(2026, 9, 30), catalogue=catalogue) is None
        assert (
            seasons.shown_on(values["seasons"], lead, after, date(2026, 10, 1), catalogue=catalogue).season.slug
            == "halloween"
        )
        # Choosing Per person is still supported; template defaults must never rewrite that choice.
        spec = replace(
            _spec("seasonal", season=RowSeason("halloween", "Halloween", "🎃", date(2026, 10, 31))),
            shared=False,
        )
        assert spec.refresh_days == 1

        engine_ctx.history_source.fetch.return_value = _mixed_history()
        engine_ctx.tmdb.suggestions.return_value = _movies(10, 20)
        # The Halloween list: 20 is one, 10 is not; 30 is a Halloween SHOW, which a films-only row skips.
        engine_ctx.tmdb.discover_all.side_effect = lambda media, params: (
            [{"id": 20, "title": "Movie 20", "genre_ids": [27]}]
            if media is MediaType.MOVIE and "with_keywords" in params
            else []
        )
        engine_ctx.config.rows = [spec]
        engine_ctx.config.seasons = dict(catalogue)
        mock_plextv.users = [plextv_user(100, "sarah")]
        profile = make_profile("sarah", account_id=100)

        report = pipeline_mod.run(engine_ctx, [profile])

        picks = _picks_by_row(report)["seasonal"]
        assert [p.tmdb_id for p in picks] == [20], "a film outside the season reached a seasonal row"
        rendered = render_row_name(resolve_row_template(spec, profile, engine_ctx.config), profile, picks, "Movies")
        assert rendered == "🎃 Halloween picks"

    def test_seasonal_defaults_to_one_shared_row_with_two_watchers_and_seasonal_titles(self, engine_ctx, mock_plextv):
        from datetime import date

        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.models import RowSeason
        from shortlist.engine.themes import seasons

        spec = _spec("seasonal", season=RowSeason("halloween", "Halloween", "🎃", date(2026, 10, 31)))
        assert spec.shared
        assert spec.min_watchers == 2
        engine_ctx.config.rows = [spec]
        engine_ctx.config.seasons = dict(seasons.BUILTIN_SEASONS)
        # Both people watched Halloween 20 and non-seasonal 10. Only Sarah watched Halloween 30.
        common = [make_watched(movie_title(i), days_ago=1, tmdb_id=i) for i in (10, 20)]
        engine_ctx.history_source.fetch.side_effect = lambda user, **kw: (
            [*common, make_watched(movie_title(30), days_ago=2, tmdb_id=30)]
            if user.username == "sarah"
            else list(common)
        )
        engine_ctx.tmdb.discover_all.side_effect = lambda media, params: (
            [{"id": i, "title": movie_title(i), "genre_ids": [27]} for i in (20, 30)]
            if media is MediaType.MOVIE and "with_keywords" in params
            else []
        )
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]

        report = pipeline_mod.run(
            engine_ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)]
        )

        shared_reports = [user for user in report.users if user.slug.startswith("shared")]
        assert len(shared_reports) == 1
        assert [p.tmdb_id for p in shared_reports[0].picks] == [20]

    def test_more_tv_to_watch_excludes_a_series_already_started(self, engine_ctx, mock_plextv):
        """Claim: "TV only", and the blurb's "Series they have never opened" — stricter than the normal
        filter, which only drops shows a person has FINISHED."""
        import shortlist.engine.pipeline as pipeline_mod

        engine_ctx.history_source.fetch.return_value = [
            *_mixed_history(),
            # One episode of forty: STARTED, nowhere near finished, so only `unstarted_only` excludes it.
            make_watched(
                show_title(30), days_ago=8, media_type=MediaType.SHOW, tmdb_id=30, viewed_leaf_count=1, leaf_count=40
            ),
        ]
        engine_ctx.tmdb.suggestions.side_effect = _both_types
        engine_ctx.config.rows = [_spec("more-tv")]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        picks = _picks_by_row(report)["more_tv"]
        delivered = [p.tmdb_id for p in picks]
        assert delivered, "the row delivered nothing"
        assert all(p.media_type is MediaType.SHOW for p in picks), "a movie reached a TV-only row"
        assert 30 not in delivered, "a series they had already started reached a 'to start' row"
        assert 40 in delivered

    def test_describe_a_row_fills_from_its_theme_with_no_curator_call(self, engine_ctx, mock_plextv):
        """Claims: "The AI writes the list once", with one row per person. The AI is not asked again at run
        time: the row is picked in code from a theme's titles. Its wider behaviour (ranking, reasons,
        failure handling) is covered in tests/unit/engine/themes/test_themes_rows.py."""
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.engine.models import RowLimits
        from shortlist.engine.themes.themes import ThemeSpec

        tag = 555
        theme = ThemeSpec(
            slug="twists",
            name="Twist endings",
            emoji="🌀",
            media=(MediaType.MOVIE,),
            tags=(tag,),
            genres=(),
            excluded_genres=(),
            collections=(),
            picks=(),
            rules=RowLimits(),
            min_votes=None,
        )
        spec = _spec("describe-a-row", theme=theme, media="movie")
        assert not spec.shared, "the tile says one row each"

        engine_ctx.history_source.fetch.return_value = _mixed_history()
        engine_ctx.tmdb.suggestions.return_value = _movies(10)
        engine_ctx.tmdb.discover_all.side_effect = lambda media, params: (
            [{"id": i, "title": f"Movie {i}", "genre_ids": [], "vote_average": 7.0} for i in (10, 20)]
            if media is MediaType.MOVIE and params.get("with_keywords") == str(tag)
            else []
        )
        engine_ctx.config.rows = [spec]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(engine_ctx, [make_profile("sarah", account_id=100)])

        delivered = {p.tmdb_id for p in _picks_by_row(report)["describe_a_row"]}
        assert delivered == {10, 20}, f"the row must hold the theme's titles, got {delivered}"
        engine_ctx.curator.complete.assert_not_called()

"""The theme source (#138): an AI row fills per person from a theme's titles, with no curator call."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine import run_inputs
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    EngineConfig,
    MediaType,
    OverTime,
    Pick,
    RowOverride,
    RowSpec,
    Seed,
    TitleKey,
)
from shortlist.engine.picking.picker import sanitise_ai_reason, theme_reason
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows.cadence import row_recipe
from shortlist.engine.rows.placeholders import needs_a_run, uses_theme
from shortlist.engine.rows.pools import RowPolicy, rating_key_resolver
from shortlist.engine.rows.settings import effective_row_sources, rows_as_seen_by
from shortlist.engine.themes.seasons import CollectionRef
from shortlist.engine.themes.themes import ThemePick, ThemeSpec, load_theme, theme_content_hash
from tests.conftest import (
    MemorySnapshotStore,
    fake_media_item,
    make_candidate,
    make_profile,
    make_watched,
    plextv_user,
)
from tests.log_support import captured_messages
from tests.unit.engine.themes.themes_support import TAG, theme_row, theme_spec


@pytest.fixture
def ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    """One movie library holding the watched seed (900) and films 10, 20, 30, 31.

    TMDB's similar titles for every seed are 10 (not in the theme) and 20 (in it). The theme lists 20, 30
    and 31, plus 77, which the library does not hold.
    """
    plex = MagicMock()
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies.collections.return_value = []
    plex.sections.return_value = [movies]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    plex.build_library_index.return_value = {900: 999, 10: 1010, 20: 1020, 30: 1030, 31: 1031}
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []
    plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])

    history = MagicMock()
    history.fetch.return_value = [make_watched("Die Hard", days_ago=i, rating_key=999) for i in range(1, 5)]

    mock_tmdb.suggestions.return_value = [
        ({"id": 10, "title": "Not In Theme", "genre_ids": [28], "vote_average": 9.0}, 1.0),
        ({"id": 20, "title": "Die Hard 2", "genre_ids": [28], "vote_average": 7.0}, 1.0),
    ]
    mock_tmdb.genre_names.return_value = {28: "Action", 35: "Comedy"}
    mock_tmdb.genre_ids_for.return_value = [28]

    def theme_list(media_type, params):
        if media_type is MediaType.MOVIE and params.get("with_keywords") == str(TAG):
            return [
                {"id": 20, "title": "Die Hard 2", "genre_ids": [28], "vote_average": 7.0},
                {"id": 30, "title": "Elf", "genre_ids": [35], "vote_average": 6.8},
                {"id": 31, "title": "Violent Night", "genre_ids": [28, 35], "vote_average": 6.5},
                {"id": 77, "title": "Not On This Server", "genre_ids": [28], "vote_average": 8.0},
            ]
        return []

    mock_tmdb.discover_all.side_effect = theme_list

    def put(account_id, fields):
        for user in mock_plextv.users:
            if user.id == account_id:
                user.filters.update(fields)

    mock_plextv.update_user_filters.side_effect = put
    mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
    return EngineContext(
        config=engine_config,
        plex=plex,
        plextv=mock_plextv,
        tmdb=mock_tmdb,
        history_source=history,
        curator=mock_curator,
        snapshots=MemorySnapshotStore(),
    )


def _people() -> list:
    return [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)]


def _picks(report, username: str, row_slug: str):
    person = next(u for u in report.users if u.username == username)
    return [p for p in person.picks if p.collection_slug == row_slug]


def _policy(ctx, spec: RowSpec) -> RowPolicy:
    return RowPolicy(
        ctx=ctx,
        user=make_profile("sarah", account_id=100),
        cfg=ctx.config,
        specs=[spec],
        library_index={},
        report=MagicMock(),
        resolve=rating_key_resolver({}),
    )


class TestTheRecipe:
    def test_recipe_unchanged_for_rows_without_a_theme(self):
        """Pinned from a row as it stood before themes: a part added unconditionally would rebuild every row."""
        plain = RowSpec(slug="plain", name_template="Plain", size=5)
        policy = RowPolicy(
            ctx=MagicMock(),
            user=make_profile("sarah", account_id=100),
            cfg=EngineConfig(),
            specs=[plain],
            library_index={},
            report=MagicMock(),
            resolve=rating_key_resolver({}),
        )
        assert row_recipe(policy, plain) == "both||tmdb_similar|0.0|0.0|False|False|30|1|popular"
        assert policy.pool_key(plain) == (("tmdb_similar",), "both", (), True, False, 0, (), "", "")

    def test_recipe_is_byte_identical_with_controls_off(self):
        """Pinned from the code before the over-time controls: their part must not exist while they are unset."""
        themed = theme_row()
        policy = _policy(MagicMock(config=EngineConfig()), themed)
        assert row_recipe(policy, themed) == (
            "movie||tmdb_similar|0.0|0.0|False|False|30|1|popular|theme=twists#35ef9e486295e91a56dc34506a26496802107977"
        )
        assert policy.pool_key(themed) == (
            ("tmdb_similar",),
            "movie",
            (),
            True,
            False,
            0,
            (),
            "",
            "",
            "twists",
            "35ef9e486295e91a56dc34506a26496802107977",
        )

    @pytest.mark.parametrize(
        ("over_time", "part"),
        [
            (OverTime(refresh_share=0.5), "over_time=share=0.5"),
            (OverTime(repeat_cooldown_days=30), "over_time=cooldown=30"),
            (OverTime(avoid_rows=("b", "a")), "over_time=avoid=a,b"),
        ],
    )
    def test_each_control_changes_the_recipe_and_clearing_it_restores_it(self, over_time, part):
        plain = theme_row()
        controlled = theme_row(over_time=over_time)
        policy = _policy(MagicMock(config=EngineConfig()), plain)

        assert row_recipe(policy, controlled).endswith(part)
        assert row_recipe(policy, dataclasses.replace(controlled, over_time=OverTime())) == row_recipe(policy, plain)

    def test_recipe_carries_slug_and_content_hash(self, ctx):
        row = theme_row()
        assert row_recipe(_policy(ctx, row), row).endswith(f"theme=twists#{theme_content_hash(row.theme)}")

    def test_recipe_changes_when_theme_content_changes(self, ctx):
        before, after = theme_row(), theme_row(theme_spec(tags=(TAG, 556)))
        assert row_recipe(_policy(ctx, before), before) != row_recipe(_policy(ctx, after), after)

    def test_recipe_does_not_change_when_only_name_changes(self, ctx):
        before, after = theme_row(), theme_row(theme_spec(name="Plot twists", emoji="🔀"))
        assert row_recipe(_policy(ctx, before), before) == row_recipe(_policy(ctx, after), after)

    def test_pool_key_differs_for_two_themes(self, ctx):
        one, two = theme_row(), theme_row(theme_spec(slug="heists", tags=(777,)))
        policy = _policy(ctx, one)
        assert policy.pool_key(one) != policy.pool_key(two)

    def test_pool_key_differs_from_a_row_with_no_theme(self, ctx):
        themed, plain = theme_row(), RowSpec(slug="plain", name_template="Plain", size=5, media="movie")
        assert _policy(ctx, themed).pool_key(themed) != _policy(ctx, themed).pool_key(plain)


class TestTheRow:
    def test_theme_row_pool_limited_to_theme_members_and_ranked_by_genre_coherence(self, ctx):
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        ids = [p.tmdb_id for p in _picks(report, "sarah", "ai-twists")]
        assert 10 not in ids and 77 not in ids, "a title outside the theme, or off the server, reached the row"
        assert set(ids) == {20, 30, 31}
        # They watch action: the action title outranks the comedy that shares nothing with it.
        assert ids.index(20) < ids.index(30)

    def test_theme_row_fills_with_no_curator_calls(self, ctx):
        """Web search is in the server's sources, and still never runs for an AI row."""
        ctx.config.candidate_sources = ["tmdb_similar", "llm_web"]
        ctx.search = MagicMock()
        ctx.config.rows = [theme_row()]
        pipeline_mod.run(ctx, _people())

        assert ctx.curator.method_calls == []  # no completion, and no native web search either
        assert ctx.search.mock_calls == []
        assert effective_row_sources(theme_row(), ["tmdb_similar", "llm_web"]) == ("tmdb_similar",)

    def test_the_theme_is_read_once_for_the_whole_run(self, ctx):
        ctx.config.rows = [theme_row()]
        with patch.object(run_inputs, "load_theme", wraps=load_theme) as loaded:
            pipeline_mod.run(ctx, _people())

        assert loaded.call_count == 1
        assert loaded.call_args.args[0] is ctx.tmdb
        assert loaded.call_args.args[1] is ctx.plex
        assert loaded.call_args.args[2] == ctx.config.rows[0].theme
        assert set(loaded.call_args.args[3][MediaType.MOVIE]) == {900, 10, 20, 30, 31}

    def test_theme_row_keeps_current_picks_when_theme_load_raises(self, ctx):
        prior = [
            Pick(tmdb_id=t, rating_key=1000 + t, title=f"T{t}", rank=i + 1, reason="kept", media_type=MediaType.MOVIE)
            for i, t in enumerate([20, 30])
        ]
        ctx.previous_picks = {("sarah", "ai-twists", "1"): prior}
        row = SimpleNamespace(title="Twist endings" + row_marker(100), ratingKey=5151, labels=[])
        ctx.plex.find_owned_collections.side_effect = lambda section, label: [row] if label == "shortlist_sarah" else []
        ctx.config.rows = [theme_row(), RowSpec(slug="plain", name_template="Plain picks", size=5, media="movie")]
        with patch.object(run_inputs, "load_theme", side_effect=RuntimeError("TMDB 503")):
            report = pipeline_mod.run(ctx, _people())

        assert _picks(report, "sarah", "ai-twists") == []
        assert _picks(report, "sarah", "plain") != []
        assert next(u for u in report.users if u.username == "sarah").status == "ok"
        ctx.plex.delete_owned_collection.assert_not_called()

    def test_a_filler_pick_says_it_shares_genres_rather_than_fitting_the_theme(self, ctx):
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        elf = next(p for p in _picks(report, "sarah", "ai-twists") if p.tmdb_id == 30)
        assert elf.reason == "Shares its genres"
        assert elf.sources == ["theme"]

    def test_a_named_pick_says_it_fits_the_theme_and_is_marked_as_named(self, ctx):
        theme = theme_spec(picks=(ThemePick(30, MediaType.MOVIE, "ai", None),))
        ctx.config.rows = [theme_row(theme)]
        report = pipeline_mod.run(ctx, _people())

        elf = next(p for p in _picks(report, "sarah", "ai-twists") if p.tmdb_id == 30)
        assert elf.reason == "Fits Twist endings"
        assert elf.sources == ["theme", "theme_named"]

    def test_seeded_pick_names_the_watch(self, ctx):
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        die_hard_2 = next(p for p in _picks(report, "sarah", "ai-twists") if p.tmdb_id == 20)
        assert die_hard_2.reason == "Shares its genres, like Die Hard, which you watched"

    def test_theme_pick_reason_includes_ai_line_and_hook(self, ctx):
        theme = theme_spec(picks=(ThemePick(30, MediaType.MOVIE, "ai", "A *holiday* {twist}\nat the end"),))
        ctx.config.rows = [theme_row(theme)]
        report = pipeline_mod.run(ctx, _people())

        elf = next(p for p in _picks(report, "sarah", "ai-twists") if p.tmdb_id == 30)
        assert elf.reason == "A holiday twist at the end · Fits Twist endings"

    def test_theme_pick_reason_truncates_long_ai_reason(self, ctx):
        theme = theme_spec(picks=(ThemePick(30, MediaType.MOVIE, "ai", "word " * 100),))
        ctx.config.rows = [theme_row(theme)]
        report = pipeline_mod.run(ctx, _people())

        elf = next(p for p in _picks(report, "sarah", "ai-twists") if p.tmdb_id == 30)
        assert len(elf.reason) == 160
        assert elf.reason.endswith("… · Fits Twist endings")


class TestTheRunLogNamesTheRow:
    def test_curating_and_delivering_lines_show_the_rendered_theme_name(self, ctx):
        emitted: list[tuple[str, dict]] = []
        ctx.progress = lambda slug, stage, counts, reason=None: emitted.append((stage, counts))
        ctx.config.rows = [theme_row()]
        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        shown = [c["row"] for stage, c in emitted if stage in ("curating", "delivering") and "row" in c]
        assert len(shown) >= 3, "curating, the picks line and the write line"
        assert set(shown) == {"🌀 Twist endings"}


class TestColdStart:
    def test_cold_start_pick_carries_the_theme_wording_and_ai_reason(self, ctx):
        theme = theme_spec(picks=(ThemePick(30, MediaType.MOVIE, "ai", "A festive turn"),))
        ctx.history_source.fetch.return_value = [make_watched("One Film", days_ago=1, rating_key=999)]
        ctx.config.rows = [theme_row(theme)]
        report = pipeline_mod.run(ctx, _people())

        by_id = {p.tmdb_id: p for p in _picks(report, "sarah", "ai-twists")}
        assert by_id[30].reason == "A festive turn \u00b7 Fits Twist endings"
        assert by_id[20].reason == "Shares its genres"
        assert by_id[20].sources == ["theme"]


class TestAnEmptyThemeRowSaysSo:
    def test_a_theme_row_with_nothing_unwatched_says_so_rather_than_blaming_the_schedule(self, ctx):
        """The person has seen every title of the theme that the library holds."""
        ctx.history_source.fetch.return_value = [
            make_watched(f"Seen {key}", days_ago=key % 5 + 1, rating_key=key) for key in (999, 1020, 1030, 1031, 1010)
        ]
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        sarah = next(u for u in report.users if u.username == "sarah")
        assert sarah.picks == []
        assert sarah.reason is not None and "Twist endings" in sarah.reason
        assert "night to rebuild" not in sarah.reason

    def test_a_theme_with_no_title_in_the_library_says_so(self, ctx):
        ctx.config.rows = [theme_row(theme_spec(tags=(TAG,)), library_keys=["1"])]
        ctx.plex.build_library_index.return_value = {900: 999}
        report = pipeline_mod.run(ctx, _people())

        sarah = next(u for u in report.users if u.username == "sarah")
        assert sarah.reason is not None and "are in this row's libraries" in sarah.reason


class TestASharedRowWithATheme:
    def test_it_is_skipped_with_a_warning_never_built_as_an_ordinary_shared_row(self, ctx):
        ctx.config.rows = [theme_row(shared=True, min_watchers=1, slug="ai-shared")]
        report = pipeline_mod.run(ctx, _people())

        shared = next(u for u in report.users if u.username == "Shared \u00b7 ai-shared")
        assert shared.status == "skipped" and "per person" in (shared.reason or "")
        assert shared.picks == []


class TestThemeReasonLength:
    def test_a_seeded_pick_keeps_the_whole_hook_when_the_ai_line_is_long(self):
        seed = Seed(1, "Arrival", MediaType.MOVIE)
        candidate = make_candidate(30, "Elf", seeds=[seed])

        reason = theme_reason(candidate, "Twist endings", "word " * 100)

        assert len(reason) <= 160
        assert reason.endswith("… · Fits Twist endings, like Arrival, which you watched")

    def test_a_hook_with_no_room_left_for_the_ai_line_stands_alone(self):
        seed = Seed(1, "A" * 110, MediaType.MOVIE)
        candidate = make_candidate(30, "Elf", seeds=[seed])

        reason = theme_reason(candidate, "Twist endings", "word " * 100)

        assert reason == f"Fits Twist endings, like {'A' * 110}, which you watched"

    def test_a_hook_longer_than_the_limit_is_itself_cut(self):
        candidate = make_candidate(30, "Elf", seeds=[Seed(1, "A" * 200, MediaType.MOVIE)])

        reason = theme_reason(candidate, "Twist endings", None)

        assert len(reason) == 160 and reason.endswith("…")


class TestAiReasonText:
    def test_markdown_braces_and_newlines_are_stripped(self):
        assert (
            sanitise_ai_reason("**Bold** `code` # head\n\n[link](x) {top_seed}") == "Bold code head link (x) top seed"
        )


class TestTheName:
    def test_theme_title_placeholder_needs_a_run_to_render(self):
        assert uses_theme("{theme_emoji} {theme}") and needs_a_run("{theme} picks")

    def test_the_row_is_named_for_its_theme(self, ctx):
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        sarah = next(u for u in report.users if u.username == "sarah")
        assert {title for (_library, title) in sarah.placement_titles} == {"\U0001f300 Twist endings" + row_marker(100)}


class TestAnAiRowNeverRequests:
    def test_an_ai_row_with_a_title_the_server_lacks_produces_no_request_demand(self, ctx, monkeypatch):
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestReport

        ctx.tmdb.suggestions.return_value = [
            ({"id": 77, "title": "Not On This Server", "genre_ids": [28], "vote_average": 8.0}, 1.0),
            ({"id": 20, "title": "Die Hard 2", "genre_ids": [28], "vote_average": 7.0}, 1.0),
        ]
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )
        themed = theme_row(theme_spec(picks=(ThemePick(77, MediaType.MOVIE, "ai", "Named, not owned"),)))
        ctx.config.rows = [themed, RowSpec(slug="plain", name_template="Plain picks", size=5, media="movie")]
        captured: dict = {}

        def keeps_the_unowned_title(*args, **kwargs):
            # `load_theme` drops what the libraries lack, which would leave the engine's own guard untested.
            loaded = load_theme(*args, **kwargs)
            ids = {**loaded.titles.ids, MediaType.MOVIE: loaded.titles.ids[MediaType.MOVIE] | {77}}
            return dataclasses.replace(loaded, titles=dataclasses.replace(loaded.titles, ids=ids))

        monkeypatch.setattr(run_inputs, "load_theme", keeps_the_unowned_title)

        def spy(cfg, tmdb, demand, *, dry_run, already_handled=None, **kw):
            captured["demand"] = demand
            return RequestReport()

        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", spy)

        pipeline_mod.run(ctx, _people())

        wanted = {row.slug: {tmdb_id for tmdb_id, _media in row.demand} for row in captured["demand"]}
        assert wanted == {"plain": {77}}


class TestOtherRowsClaimAThemedTitle:
    """`remove_row` of one row must never take the collection of an AI row that wears the same title."""

    @staticmethod
    def _plex_with(ai_collection, movies, tv):
        deleted: list[str] = []

        class FakePlex:
            def find_owned_collections(self, section, label):
                return [ai_collection] if section.key == tv.key else []

            def delete_owned_collection(self, collection):
                deleted.append(collection.title)

            def sections(self):
                return [movies, tv]

        return FakePlex(), deleted

    def test_the_themed_row_claims_its_filled_title(self):
        from shortlist.engine.rows.targets import titles_other_rows_build

        movies = SimpleNamespace(key="1", title="Movies", type="movie")
        ai = theme_row(theme_spec(emoji=None, name="Twist endings"), name_template="{theme}", media="both")
        claimed = titles_other_rows_build([movies], make_profile("sarah"), EngineConfig(), [ai], "plain")
        assert claimed == {("1", "Twist endings")}

    def test_removing_a_muted_plain_row_leaves_the_same_titled_ai_row(self):
        from shortlist.engine.models import CollectionDiff
        from shortlist.engine.plex.delivery import remove_row

        movies = SimpleNamespace(key="1", title="Movies", type="movie")
        tv = SimpleNamespace(key="2", title="TV Shows", type="show")
        profile = make_profile("sarah")
        plain = RowSpec(slug="plain", name_template="Twist endings", size=10, media="movie")
        ai = theme_row(theme_spec(emoji=None, name="Twist endings"), name_template="{theme}", media="show")
        config = EngineConfig(rows=[plain, ai], rows_defined=True)
        collection = SimpleNamespace(
            title="Twist endings" + row_marker(profile.plex_account_id), ratingKey=900, key="/library/metadata/900"
        )
        plex, deleted = self._plex_with(collection, movies, tv)

        remove_row(
            plex,
            profile,
            config,
            plain,
            dry_run=False,
            diff=CollectionDiff(),
            sections=[movies, tv],
            delivered_keys={},
            other_rows=config.per_person_rows(),
        )

        assert deleted == []

    def test_retiring_a_shared_row_leaves_the_same_titled_ai_row(self):
        from shortlist.engine.models import CollectionDiff
        from shortlist.engine.plex.delivery import remove_row

        movies = SimpleNamespace(key="1", title="Movies", type="movie")
        tv = SimpleNamespace(key="2", title="TV Shows", type="show")
        profile = make_profile("sarah")
        ai = theme_row(theme_spec(emoji="🎄", name="Christmas"), media="both")
        retired = RowSpec(slug="xmas", name_template="🎄 Christmas", size=10, media="both")
        config = EngineConfig(rows=[ai], rows_defined=True, retired_rows=[retired])
        collection = SimpleNamespace(
            title="🎄 Christmas" + row_marker(profile.plex_account_id), ratingKey=900, key="/library/metadata/900"
        )
        plex, deleted = self._plex_with(collection, movies, tv)

        remove_row(
            plex,
            profile,
            config,
            retired,
            dry_run=False,
            diff=CollectionDiff(),
            sections=[movies, tv],
            delivered_keys={},
            other_rows=config.per_person_rows(),
        )

        assert deleted == []


class TestForPerson:
    def test_each_person_gets_their_own_theme_and_everyone_else_the_base(self):
        base, theirs = theme_spec(), theme_spec(slug="heists", name="Heists")
        row = theme_row(base, person_themes=(("sarah", theirs),))

        assert row.for_person("sarah").theme == theirs
        assert row.for_person("mike").theme == base
        assert row.for_person("nobody").theme == base

    def test_for_person_changes_nothing_but_the_theme(self):
        row = theme_row(
            person_themes=(("sarah", theme_spec(slug="heists")),), over_time=OverTime(repeat_cooldown_days=9)
        )

        assert row.for_person("sarah") == dataclasses.replace(row, theme=row.person_themes[0][1])
        assert row.for_person("mike") is row


class FakeHistory:
    def __init__(self, first_shown: set[TitleKey] | None = None):
        self.first_shown = first_shown or set()
        self.calls: list[tuple[str, str, date]] = []

    def first_shown_since(self, user_slug: str, row_slug: str, since: date) -> set[TitleKey]:
        self.calls.append((user_slug, row_slug, since))
        return self.first_shown

    def latest(self, user_slug: str, row_slug: str) -> set[TitleKey]:
        return set()


BIG = list(range(41, 61))  # twenty theme films, all in the library, best-rated first


@pytest.fixture
def big_ctx(ctx):
    """The theme holds BIG; vote_average falls with the id, so the ranking is 41, 42, ... and the pool keeps ten."""
    ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in BIG}}

    def theme_list(media_type, params):
        if media_type is MediaType.MOVIE and params.get("with_keywords") == str(TAG):
            return [
                {"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 9.0 - (t - 41) * 0.1} for t in BIG
            ]
        return []

    ctx.tmdb.discover_all.side_effect = theme_list
    return ctx


def _prior(ids: list[int]) -> list[Pick]:
    return [
        Pick(
            tmdb_id=t,
            rating_key=1000 + t,
            title=f"Film {t}",
            rank=i + 1,
            reason="kept",
            media_type=MediaType.MOVIE,
            collection_slug="ai-twists",
            section_key="1",
            library="Movies",
        )
        for i, t in enumerate(ids)
    ]


def _ids(report, username: str, row_slug: str = "ai-twists") -> list[int]:
    return [p.tmdb_id for p in _picks(report, username, row_slug)]


NAMED = [50, 51, 52, 53]  # 50, 51 action and 52, 53 comedy; the AI named all four
POOL = list(range(60, 80))  # twenty tag titles, action, rated far above the named ones


@pytest.fixture
def named_ctx(ctx):
    """Sarah watches an action film and Mike a comedy; the theme's tag lists POOL and the AI named NAMED."""
    ctx.plex.build_library_index.return_value = {900: 999, 901: 998, **{t: 1000 + t for t in [*NAMED, *POOL]}}
    ctx.history_source.fetch.side_effect = lambda user, **_: [
        make_watched("Seed", days_ago=i, rating_key=999 if user.username == "sarah" else 998) for i in range(1, 5)
    ]
    ctx.tmdb.genre_ids_for.side_effect = lambda tmdb_id, media_type: [28] if tmdb_id == 900 else [35]
    ctx.tmdb.suggestions.return_value = []

    def theme_list(media_type, params):
        if media_type is not MediaType.MOVIE or params.get("with_keywords") != str(TAG):
            return []
        named = [
            {"id": t, "title": f"Named {t}", "genre_ids": [28] if t < 52 else [35], "vote_average": 5.0 + t * 0.01}
            for t in NAMED
        ]
        pool = [{"id": t, "title": f"Pool {t}", "genre_ids": [28], "vote_average": 9.0} for t in POOL]
        return [*pool, *named]

    ctx.tmdb.discover_all.side_effect = theme_list
    return ctx


def _named_theme(ids: list[int]) -> ThemeSpec:
    return theme_spec(picks=tuple(ThemePick(t, MediaType.MOVIE, "ai", None) for t in ids))


class TestNamedTitlesLead:
    def test_every_named_title_is_in_the_row_ahead_of_the_pool(self, named_ctx):
        named_ctx.config.rows = [theme_row(_named_theme(NAMED[:3]), size=6)]
        report = pipeline_mod.run(named_ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert set(NAMED[:3]) <= set(ids)
        assert len(ids) == 6 and set(ids) - set(NAMED[:3]) <= set(POOL)

    def test_a_watched_named_title_is_replaced_by_pool_top_ups(self, named_ctx):
        named_ctx.history_source.fetch.side_effect = lambda user, **_: [
            *(make_watched("Seed", days_ago=i, rating_key=999) for i in range(1, 5)),
            make_watched("Named 50", days_ago=5, rating_key=1050),
        ]
        named_ctx.config.rows = [theme_row(_named_theme(NAMED[:3]), size=6)]
        report = pipeline_mod.run(named_ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert 50 not in ids
        assert {51, 52} <= set(ids)
        assert len(set(ids) & set(POOL)) == 4

    def test_two_people_with_different_tastes_order_the_named_group_differently(self, named_ctx):
        named_ctx.config.rows = [theme_row(_named_theme(NAMED), size=3)]
        report = pipeline_mod.run(named_ctx, _people())

        sarah, mike = _ids(report, "sarah"), _ids(report, "mike")
        assert set(sarah) <= set(NAMED) and set(mike) <= set(NAMED)
        assert set(sarah[:2]) == {50, 51}
        assert set(mike[:2]) == {52, 53}
        assert sarah != mike

    def test_a_row_with_no_named_titles_ranks_the_pool_alone(self, named_ctx):
        named_ctx.config.rows = [theme_row(size=6)]
        report = pipeline_mod.run(named_ctx, [make_profile("sarah", account_id=100)])

        assert set(_ids(report, "sarah")) <= set(POOL)


class TestOverTimeControls:
    def test_refresh_share_changes_how_many_picks_swap(self, big_ctx):
        prior_ids = BIG[:4]
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(prior_ids)}
        big_ctx.config.rows = [theme_row(size=4, refresh_days=1, over_time=OverTime(refresh_share=0.5))]
        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert set(ids) & set(prior_ids) == set(prior_ids[:2]), "kept titles are the strongest half by rank"
        assert len(ids) == 4

    def test_unset_share_keeps_two_thirds(self, big_ctx):
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(BIG[:6])}
        big_ctx.config.rows = [theme_row(size=6, refresh_days=1)]
        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        assert set(_ids(report, "sarah")) & set(BIG[:6]) == set(BIG[:4])

    def test_cooldown_drops_recent_titles_from_new_picks(self, big_ctx):
        person = [make_profile("sarah", account_id=100)]
        big_ctx.config.rows = [theme_row(size=5)]
        baseline = _ids(pipeline_mod.run(big_ctx, person), "sarah")
        history = FakeHistory({(t, MediaType.MOVIE) for t in baseline[:2]})
        big_ctx.pick_history = history
        big_ctx.config.rows = [theme_row(size=5, over_time=OverTime(repeat_cooldown_days=14))]
        ids = _ids(pipeline_mod.run(big_ctx, person), "sarah")

        assert len(ids) == 5
        assert not set(ids) & set(baseline[:2])
        assert history.calls
        user_slug, row_slug, since = history.calls[0]
        assert (user_slug, row_slug) == ("sarah", "ai-twists")
        # The engine counts days on the UTC date (rows/personal.py, `today=`), so the test must too: a local
        # date.today() is a day ahead in Sydney every morning and failed only there, never in CI.
        assert (datetime.now(UTC).date() - since).days == 14

    @pytest.mark.parametrize(
        ("share", "size", "swapped"),
        [(0.05, 5, 1), (1.5, 4, 4), (-0.2, 4, 0), (0.0, 4, 0)],
        ids=["small share swaps one", "above one clamps to all", "negative clamps to none", "zero never swaps"],
    )
    def test_refresh_share_edges(self, big_ctx, share, size, swapped):
        prior_ids = BIG[:size]
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(prior_ids)}
        big_ctx.config.rows = [theme_row(size=size, refresh_days=1, over_time=OverTime(refresh_share=share))]
        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        assert len(set(_ids(report, "sarah")) - set(prior_ids)) == swapped

    @pytest.mark.parametrize("share", [None, 0.8])
    @pytest.mark.parametrize("pool_size", [15, 18, 21])
    def test_a_refresh_on_a_small_pool_still_fills_the_row(self, ctx, share, pool_size):
        # A row of 15 from a theme barely bigger than it: too few titles are new to fill the room the swap makes.
        theme = list(range(41, 41 + pool_size))
        ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in theme}}
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: (
            [{"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 9.0 - (t - 41) * 0.1} for t in theme]
            if media_type is MediaType.MOVIE and params.get("with_keywords") == str(TAG)
            else []
        )
        prior_ids = theme[:15]
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(prior_ids)}
        ctx.config.rows = [theme_row(size=15, refresh_days=1, over_time=OverTime(refresh_share=share))]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert len(ids) == 15

    def test_avoid_rows_drops_titles_from_the_named_row(self, big_ctx):
        big_ctx.config.rows = [
            theme_row(slug="ai-a", size=5),
            theme_row(slug="ai-b", size=5, over_time=OverTime(avoid_rows=("ai-a",))),
        ]
        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        first, second = _ids(report, "sarah", "ai-a"), _ids(report, "sarah", "ai-b")
        assert len(first) == len(second) == 5
        assert not set(first) & set(second)

    def test_an_ai_row_keeps_its_own_titles_when_the_named_row_picks_them_later(self, big_ctx):
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(BIG[:4])}
        big_ctx.pick_history = MagicMock()
        big_ctx.pick_history.latest.return_value = {(BIG[0], MediaType.MOVIE)}
        big_ctx.config.rows = [theme_row(size=4, refresh_days=7, over_time=OverTime(avoid_rows=("ai-a",)))]
        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        assert set(_ids(report, "sarah")) == set(BIG[:4])

    def test_exclusions_skipped_event_field_is_set(self, ctx):
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in (20, 30, 31)})
        ctx.config.rows = [theme_row(over_time=OverTime(repeat_cooldown_days=30))]
        report = pipeline_mod.run(ctx, _people())

        sarah = next(u for u in report.users if u.username == "sarah")
        assert sarah.exclusions_skipped == ["ai-twists"]
        assert {p.tmdb_id for p in sarah.picks} == {20, 30, 31}

    def test_a_row_without_controls_reports_no_skipped_exclusions(self, ctx):
        ctx.config.rows = [theme_row()]
        report = pipeline_mod.run(ctx, _people())

        assert all(u.exclusions_skipped == [] for u in report.users)


class TestEveryFillKeepsTheControls:
    """A gap or a watched-cap backfill is a new pick like any other: a title shown recently or just rotated
    out must not come straight back through it."""

    def test_a_gap_on_a_carried_night_is_not_filled_with_a_title_shown_recently(self, big_ctx):
        # 99 has left the library, which leaves one gap; 44 is inside the no-repeat window.
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior([99, 41, 42, 43])}
        big_ctx.pick_history = FakeHistory({(44, MediaType.MOVIE)})
        big_ctx.config.rows = [theme_row(size=4, refresh_days=0, over_time=OverTime(repeat_cooldown_days=14))]

        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert len(ids) == 4
        assert 44 not in ids, ids

    def test_the_watched_cap_backfill_does_not_bring_back_what_just_rotated_out(self, big_ctx):
        # A 20% cap on six is one watched title. Both newcomers are watched, so one is dropped and refilled.
        history = big_ctx.history_source.fetch.return_value
        big_ctx.history_source.fetch.return_value = [
            *history,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in (47, 48)],
        ]
        big_ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(BIG[:6])}
        big_ctx.config.max_seeds = 1  # seeds are left out of the pool, and these two must be in it
        big_ctx.config.rows = [theme_row(size=6, refresh_days=1, watched_pct=0.2)]

        report = pipeline_mod.run(big_ctx, [make_profile("sarah", account_id=100)])

        ids = _ids(report, "sarah")
        assert len(ids) == 6
        assert not set(ids) & {45, 46}, f"rotated out tonight and straight back: {ids}"
        assert len(set(ids) & {47, 48}) == 1


class TestSiblingTitlesUsePersonThemes:
    def test_a_muted_rows_removal_leaves_the_collection_a_sibling_wears_for_this_person(self, ctx):
        """Base theme "Mystery", sarah's own theme "Twist endings": her sibling row's collection is the latter's."""
        ctx.plex.sections.return_value = ctx.plex.sections_by_type.return_value.values()
        collection = SimpleNamespace(
            title="Twist endings" + row_marker(100), ratingKey=5151, key="/library/metadata/5151", labels=[]
        )
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [collection] if label == "shortlist_sarah" else []
        )
        mystery = theme_spec(slug="mystery", name="Mystery", emoji=None)
        twists = theme_spec(slug="twists", name="Twist endings", emoji=None)
        ai = theme_row(mystery, name_template="{theme}", person_themes=(("sarah", twists),))
        plain = RowSpec(slug="plain", name_template="Twist endings", size=5, media="movie")
        ctx.config.rows = [plain, ai]
        sarah = make_profile("sarah", account_id=100, row_overrides={"plain": RowOverride(muted=True)})
        pipeline_mod.run(ctx, [sarah])

        assert ctx.plex.delete_owned_collection.call_args_list == []


class TestPromotionFindsAnExploreRowByThePersonsTitle:
    def test_a_collection_wearing_the_persons_own_theme_title_is_matched_to_its_row(self, ctx):
        """Base theme "Mystery", sarah's own "Twist endings": the fallback title map must render HER title."""
        ctx.plex.sections.return_value = ctx.plex.sections_by_type.return_value.values()
        collection = SimpleNamespace(
            title="Twist endings" + row_marker(100), ratingKey=5151, key="/library/metadata/5151", labels=[]
        )
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [collection] if label.lower() == "shortlist_sarah" else []
        )
        twists = theme_spec(slug="twists", name="Twist endings", emoji=None)
        mystery = theme_spec(slug="mystery", name="Mystery", emoji=None)
        row = theme_row(
            mystery, name_template="{theme}", person_themes=(("sarah", twists),), placement_friends="library"
        )
        ctx.config.rows = [row]

        pipeline_mod.promote_user_rows(
            ctx,
            make_profile("sarah", account_id=100),
            {},
            skip_unmatched=True,
            only_row="ai-twists",
            built_for={},
        )

        # Sarah is a friend: her row follows the friends' placement and never claims the owner's Home.
        ctx.plex.promote.assert_called_once_with(collection, shared=False, home=False, recommended=True)


class TestPersonThemes:
    @staticmethod
    def _themes_by_tag(ctx, tags_to_ids: dict[str, list[int]]) -> None:
        def theme_list(media_type, params):
            if media_type is not MediaType.MOVIE:
                return []
            return [
                {"id": t, "title": f"T{t}", "genre_ids": [28], "vote_average": 7.0}
                for t in tags_to_ids.get(params.get("with_keywords"), [])
            ]

        ctx.tmdb.discover_all.side_effect = theme_list

    def test_person_theme_resolved_per_person(self, ctx):
        self._themes_by_tag(ctx, {"601": [20, 30, 31], "602": [30]})
        mine, yours = theme_spec(slug="a", tags=(601,)), theme_spec(slug="b", tags=(602,))
        ctx.config.rows = [theme_row(person_themes=(("sarah", mine), ("mike", yours)))]
        report = pipeline_mod.run(ctx, _people())

        assert {p.tmdb_id for p in _picks(report, "sarah", "ai-twists")} == {20, 30, 31}
        assert {p.tmdb_id for p in _picks(report, "mike", "ai-twists")} == {30}
        assert {"a", "b"} <= set(ctx.theme_titles)

    def test_person_theme_is_loaded_once_per_distinct_slug(self, ctx):
        shared = theme_spec(slug="solo", tags=(601,))
        self._themes_by_tag(ctx, {"601": [20, 30]})
        row = RowSpec(
            slug="ai-twists",
            name_template="{theme}",
            size=5,
            media="movie",
            theme=None,
            person_themes=(("sarah", shared), ("mike", shared)),
        )
        ctx.config.rows = [row]
        with patch.object(run_inputs, "load_theme", wraps=load_theme) as loaded:
            report = pipeline_mod.run(ctx, _people())

        assert [call.args[2].slug for call in loaded.call_args_list] == ["solo"]
        assert "solo" in ctx.theme_titles
        assert {p.tmdb_id for p in _picks(report, "sarah", "ai-twists")} == {20, 30}

    def test_failing_person_theme_keeps_prior_picks(self, ctx):
        self._themes_by_tag(ctx, {"601": [20, 30], "602": [30, 31]})
        bad, good = theme_spec(slug="bad", tags=(601,)), theme_spec(slug="good", tags=(602,))
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior([20, 30])}
        row = SimpleNamespace(title="Twist endings" + row_marker(100), ratingKey=5151, labels=[])
        ctx.plex.find_owned_collections.side_effect = lambda section, label: [row] if label == "shortlist_sarah" else []
        ctx.config.rows = [theme_row(person_themes=(("sarah", bad), ("mike", good)))]

        def load(tmdb, plex, theme, index):
            if theme.slug == "bad":
                raise RuntimeError("TMDB 503")
            return load_theme(tmdb, plex, theme, index)

        with patch.object(run_inputs, "load_theme", side_effect=load):
            report = pipeline_mod.run(ctx, _people())

        assert "bad" in ctx.theme_failures and "good" not in ctx.theme_failures
        assert _picks(report, "sarah", "ai-twists") == []
        assert {p.tmdb_id for p in _picks(report, "mike", "ai-twists")} == {30, 31}

    def test_people_over_the_cap_build_from_the_rows_own_theme_not_a_frozen_row(self, ctx, monkeypatch):
        monkeypatch.setattr(run_inputs, "_MAX_PERSON_THEMES", 1)
        self._themes_by_tag(ctx, {"601": [20, 30], "602": [31]})
        sarah_theme, mike_theme = theme_spec(slug="t0", tags=(601,)), theme_spec(slug="t1", tags=(602,))
        base = theme_spec(slug="base", tags=(601,))
        ctx.config.rows = [theme_row(base, person_themes=(("sarah", sarah_theme), ("mike", mike_theme)))]
        with captured_messages() as messages:
            report = pipeline_mod.run(ctx, _people())

        assert ctx.theme_failures == {}
        assert {"t0", "base"} <= set(ctx.theme_titles) and "t1" not in ctx.theme_titles
        assert {p.tmdb_id for p in _picks(report, "sarah", "ai-twists")} == {20, 30}
        assert {p.tmdb_id for p in _picks(report, "mike", "ai-twists")} == {20, 30}
        assert sum("per-run cap" in m for m in messages) == 1

    def test_a_scoped_run_reads_only_its_own_peoples_themes(self, ctx):
        self._themes_by_tag(ctx, {"601": [20, 30], "602": [31]})
        mine, yours = theme_spec(slug="a", tags=(601,)), theme_spec(slug="b", tags=(602,))
        ctx.config.rows = [theme_row(person_themes=(("sarah", mine), ("mike", yours)))]
        with patch.object(run_inputs, "load_theme", wraps=load_theme) as loaded:
            pipeline_mod.run(ctx, _people()[:1])

        assert [call.args[2].slug for call in loaded.call_args_list] == ["a"]

    def test_the_rows_own_theme_is_read_when_someone_in_the_run_has_no_theme_of_their_own(self, ctx):
        self._themes_by_tag(ctx, {"601": [20, 30]})
        mine = theme_spec(slug="a", tags=(601,))
        ctx.config.rows = [theme_row(theme_spec(slug="base", tags=(601,)), person_themes=(("sarah", mine),))]
        with patch.object(run_inputs, "load_theme", wraps=load_theme) as loaded:
            pipeline_mod.run(ctx, _people())

        assert sorted(call.args[2].slug for call in loaded.call_args_list) == ["a", "base"]


class TestContextBuilderWiring:
    """The context builder hands the engine each person's own current theme, the over-time controls, and the history."""

    @pytest.fixture
    def builder(self, sessions, tmp_path):
        from shortlist.server.services.runs.context_builder import ContextBuilder
        from shortlist.server.services.settings.secrets import SecretBox
        from shortlist.server.services.sse import EventBus

        return ContextBuilder(sessions, SecretBox(tmp_path), EventBus())

    @staticmethod
    def seed(sessions, *, mode: str = "explore", **row_fields) -> tuple[int, dict[str, int]]:
        from shortlist.server.db.models import Collection, Theme, User

        with sessions() as s:
            starter = Theme(slug="starter", name="Starter", media=["movie"], genres=["Drama"])
            s.add(starter)
            users = {
                slug: User(plex_account_id=i + 1, username=slug, slug=slug, enabled=True)
                for i, slug in enumerate(("ann", "bob"))
            }
            s.add_all(users.values())
            s.flush()
            row = Collection(slug="ai-row", name="AI row", theme_id=starter.id, theme_mode=mode, **row_fields)
            s.add(row)
            s.commit()
            return row.id, {slug: u.id for slug, u in users.items()}

    @staticmethod
    def own_theme(sessions, row_id, user_id, name, *, state="current", genres=("Horror",)):
        from shortlist.server.db.models import Theme, ThemeHistory

        with sessions() as s:
            theme = Theme(slug=name.lower(), name=name, media=["movie"], genres=list(genres))
            s.add(theme)
            s.flush()
            s.add(
                ThemeHistory(
                    collection_id=row_id,
                    user_id=user_id,
                    theme_id=theme.id,
                    theme_name=name,
                    state=state,
                    started_at=datetime(2026, 10, 1),
                )
            )
            s.commit()

    @staticmethod
    def specs(builder, sessions):
        from shortlist.server.services.themes.season_catalogue import load_catalogue
        from shortlist.server.settings_store import SettingsStore

        with sessions() as session:
            store = SettingsStore(session, builder._secrets)
            return {s.slug: s for s in builder._build_rows(session, store, catalogue=load_catalogue(session))}

    def test_each_person_gets_their_own_current_theme(self, builder, sessions):
        row_id, users = self.seed(sessions)
        self.own_theme(sessions, row_id, users["ann"], "Scary")
        self.own_theme(sessions, row_id, users["bob"], "Cosy", genres=("Family",))

        spec = self.specs(builder, sessions)["ai-row"]

        assert {slug: theme.name for slug, theme in spec.person_themes} == {"ann": "Scary", "bob": "Cosy"}
        assert spec.for_person("ann").theme.genres == ("Horror",)
        assert spec.for_person("bob").theme.genres == ("Family",)

    def test_a_person_with_no_current_theme_falls_back_to_the_rows_own(self, builder, sessions):
        row_id, users = self.seed(sessions)
        self.own_theme(sessions, row_id, users["ann"], "Scary")

        spec = self.specs(builder, sessions)["ai-row"]

        assert [slug for slug, _ in spec.person_themes] == ["ann"]
        assert spec.for_person("bob").theme.name == "Starter"

    @pytest.mark.parametrize("field", ["enabled", "departed_at", "removed_at"])
    def test_a_person_the_run_no_longer_builds_for_has_no_theme_loaded(self, builder, sessions, field):
        from shortlist.server.db.models import User

        row_id, users = self.seed(sessions)
        self.own_theme(sessions, row_id, users["ann"], "Scary")
        self.own_theme(sessions, row_id, users["bob"], "Cosy", genres=("Family",))
        with sessions() as s:
            setattr(s.get(User, users["bob"]), field, False if field == "enabled" else datetime(2026, 10, 2))
            s.commit()

        spec = self.specs(builder, sessions)["ai-row"]

        assert [slug for slug, _ in spec.person_themes] == ["ann"]

    def test_an_up_next_theme_is_not_used_until_it_is_promoted(self, builder, sessions):
        from shortlist.server.services.themes.theme_rotation import promote_next

        row_id, users = self.seed(sessions)
        self.own_theme(sessions, row_id, users["ann"], "Scary")
        self.own_theme(sessions, row_id, users["ann"], "Queued", state="next")
        before = self.specs(builder, sessions)["ai-row"]

        with sessions() as s:
            promote_next(s, row_id, users["ann"], datetime(2026, 10, 9, tzinfo=UTC))
            s.commit()
        after = self.specs(builder, sessions)["ai-row"]

        assert before.for_person("ann").theme.name == "Scary"
        assert after.for_person("ann").theme.name == "Queued"

    def test_a_fixed_row_ignores_history(self, builder, sessions):
        row_id, users = self.seed(sessions, mode="fixed")
        self.own_theme(sessions, row_id, users["ann"], "Scary")

        assert self.specs(builder, sessions)["ai-row"].person_themes == ()

    def test_over_time_is_default_when_the_columns_are_null(self, builder, sessions):
        self.seed(sessions)

        assert self.specs(builder, sessions)["ai-row"].over_time == OverTime()

    def test_over_time_carries_the_columns(self, builder, sessions):
        self.seed(sessions, refresh_share=0.5, repeat_cooldown_days=30, avoid_rows=["quiet", "loud"])

        assert self.specs(builder, sessions)["ai-row"].over_time == OverTime(0.5, 30, ("quiet", "loud"))

    @pytest.mark.parametrize("site", ["build", "build_plex_only"])
    def test_both_engine_contexts_carry_the_pick_history(self, builder, sessions, monkeypatch, site):
        from shortlist.server.services.runs import context_builder as cb
        from shortlist.server.services.runs.pick_history import DbPickHistory
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            store = SettingsStore(s, builder._secrets)
            store.set("plex.url", "http://plex.invalid")
            store.set("plex.token", "tok")
            s.commit()
        fake = SimpleNamespace(machine_id="m", server_token_for=lambda p: None)
        monkeypatch.setattr(cb, "PlexClient", lambda *a, **k: fake)
        monkeypatch.setattr(cb, "PlexTvClient", lambda *a, **k: fake)
        monkeypatch.setattr(cb, "TmdbClient", lambda *a, **k: fake)
        monkeypatch.setattr(cb, "ShareTokenWatchSource", lambda *a, **k: fake)
        monkeypatch.setattr(cb, "make_curator", lambda *a, **k: fake)
        monkeypatch.setattr(cb, "make_search_client", lambda get: None)
        monkeypatch.setattr(cb, "_refuse_a_different_server", lambda session, machine_id: None)
        monkeypatch.setattr(cb, "EngineContext", lambda **kw: SimpleNamespace(**kw))

        ctx = builder.build(dry_run=True) if site == "build" else builder.build_plex_only(dry_run=True)

        assert isinstance(ctx.pick_history, DbPickHistory)


class TestSiblingTitleClaims:
    """An explore row wears a different title for each person, so the title it claims is that person's (#121, #138)."""

    def test_a_sibling_claims_the_title_of_the_persons_own_theme(self):
        from shortlist.engine.rows.targets import titles_other_rows_build

        section = SimpleNamespace(key="1", title="Movies", type="movie")
        mine = theme_spec(slug="mine", name="Cosy nights", emoji="")
        yours = theme_spec(slug="yours", name="Scary nights", emoji="")
        explore = theme_row(mine, name_template="{theme}", person_themes=(("ann", yours),))

        ann = titles_other_rows_build([section], make_profile("ann", slug="ann"), EngineConfig(), [explore], slug="x")
        bob = titles_other_rows_build([section], make_profile("bob", slug="bob"), EngineConfig(), [explore], slug="x")

        assert ann == {("1", "Scary nights")}
        assert bob == {("1", "Cosy nights")}


def _run_recording_removals(
    ctx, spec: RowSpec, section_key: str, rating_key: int, *, ledger: bool = True, dry_run: bool = False
):
    """Run ``spec`` for sarah with the collection removal faked, her ledger naming ``rating_key`` in
    ``section_key`` unless ``ledger`` is off."""
    ctx.config.rows = [spec]
    ctx.config.dry_run = dry_run
    if ledger:
        ctx.delivered_keys[("sarah", spec.slug, section_key)] = rating_key

    def removes_that_copy(*_args, **kwargs):
        if any(section.key == section_key for section in kwargs["sections"]):
            kwargs["removed_in"].append(section_key)
        return kwargs["removed_in"]  # `remove_row` hands back the list it was given

    with patch("shortlist.engine.rows.delivery.remove_row", side_effect=removes_that_copy) as removal:
        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])
    return report, removal


def _sports_calls(removal):
    return [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "3"]


@pytest.fixture
def with_sports(ctx):
    """A second film library that holds two of the titles and none of the theme's usual picks."""
    sports = MagicMock(type="movie", key="3", title="Sports")
    sports.collections.return_value = []
    movies = ctx.plex.sections.return_value[0]
    ctx.plex.sections.return_value = [movies, sports]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    everything = {900: 999, 10: 1010, 20: 1020, 30: 1030, 31: 1031}
    ctx.plex.build_library_index.side_effect = lambda section, **kw: (
        {10: 2010, 30: 2030} if section.key == "3" else everything
    )
    return ctx


class TestAnAiRowLeavesLibrariesItsThemeDropped:
    """A theme covers only the kinds the AI named; the row's old collection in a dropped kind must go, not freeze."""

    @pytest.fixture
    def both(self, ctx):
        tv = MagicMock(type="show", key="2", title="TV Shows")
        tv.collections.return_value = []
        movies = ctx.plex.sections.return_value[0]
        ctx.plex.sections.return_value = [movies, tv]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv}
        return ctx

    def test_a_dropped_kind_with_a_delivery_is_removed_and_the_rest_delivered(self, both):
        report, removal = _run_recording_removals(both, theme_row(media="both"), "2", 555)

        sarah_calls = [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]
        assert len(sarah_calls) == 1
        call = sarah_calls[0]
        assert [s.key for s in call.kwargs["sections"]] == ["2"]
        assert call.kwargs["delivered_keys"] == {"2": 555}
        assert call.kwargs["other_rows"] == rows_as_seen_by(both.config, make_profile("sarah", account_id=100))
        person = next(u for u in report.users if u.username == "sarah")
        assert {"row_slug": "ai-twists", "library_key": "2"} in person.removed_deliveries
        assert {p.section_key for p in _picks(report, "sarah", "ai-twists")} == {"1"}

    def test_the_dropped_librarys_collection_is_deleted_from_plex(self, both):
        both.config.rows = [theme_row(media="both")]
        both.delivered_keys[("sarah", "ai-twists", "2")] = 555
        stale = SimpleNamespace(title="Twist endings" + row_marker(100), ratingKey=555, labels=[])
        both.plex.find_owned_collections.side_effect = lambda section, label: (
            [stale] if section.key == "2" and label == "shortlist_sarah" else []
        )

        report = pipeline_mod.run(both, [make_profile("sarah", account_id=100)])

        both.plex.delete_owned_collection.assert_called_once_with(stale)
        person = next(u for u in report.users if u.username == "sarah")
        assert person.status == "ok"
        assert {"row_slug": "ai-twists", "library_key": "2"} in person.removed_deliveries

    def test_a_dropped_kind_with_no_delivery_is_left_alone(self, both):
        _, removal = _run_recording_removals(both, theme_row(media="both"), "2", 555, ledger=False)

        assert not [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]

    def test_a_dry_run_passes_dry_run_through_to_the_removal(self, both):
        _, removal = _run_recording_removals(both, theme_row(media="both"), "2", 555, dry_run=True)

        calls = [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]
        assert len(calls) == 1
        assert calls[0].kwargs["dry_run"] is True

    def test_an_explore_person_whose_own_theme_is_narrower_than_the_base_is_the_one_who_loses_the_library(self, both):
        base = theme_spec(media=(MediaType.MOVIE, MediaType.SHOW))
        spec = theme_row(base, media="both", person_themes=(("sarah", theme_spec(slug="films")),))
        both.config.rows = [spec]
        for slug in ("sarah", "mike"):
            both.delivered_keys[(slug, spec.slug, "2")] = 555

        with patch("shortlist.engine.rows.delivery.remove_row", return_value=["2"]) as removal:
            pipeline_mod.run(both, _people())

        tv_removals = [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]
        assert [c.args[1].slug for c in tv_removals] == ["sarah"]
        assert tv_removals[0].kwargs["other_rows"] == rows_as_seen_by(both.config, tv_removals[0].args[1])

    def test_a_theme_covering_both_kinds_removes_nothing(self, both):
        spec = theme_row(theme_spec(media=(MediaType.MOVIE, MediaType.SHOW)), media="both")

        _, removal = _run_recording_removals(both, spec, "2", 555)

        assert not [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]

    def test_a_row_without_a_theme_is_untouched(self, both):
        spec = RowSpec(slug="plain", name_template="Plain", size=5, media="both")

        _, removal = _run_recording_removals(both, spec, "2", 555)

        assert not [c for c in removal.call_args_list if c.kwargs["sections"][0].key == "2"]


class TestAnAiRowLeavesLibrariesHoldingNoneOfItsTitles:
    """A library of the right kind that holds none of the theme's own titles gets no filler-only row."""

    def test_the_library_without_the_theme_titles_is_removed_and_the_other_delivered(self, with_sports):
        spec = theme_row(theme_spec(picks=(ThemePick(tmdb_id=20, media=MediaType.MOVIE, origin="ai", reason=None),)))

        report, removal = _run_recording_removals(with_sports, spec, "3", 777)

        (call,) = _sports_calls(removal)
        assert [s.key for s in call.kwargs["sections"]] == ["3"]
        assert call.kwargs["delivered_keys"] == {"3": 777}
        assert call.kwargs["dry_run"] is False
        assert call.kwargs["other_rows"] == rows_as_seen_by(with_sports.config, make_profile("sarah", account_id=100))
        assert {p.section_key for p in _picks(report, "sarah", "ai-twists")} == {"1"}

    def test_no_ledger_entry_means_nothing_is_removed(self, with_sports):
        spec = theme_row(theme_spec(picks=(ThemePick(tmdb_id=20, media=MediaType.MOVIE, origin="ai", reason=None),)))

        _, removal = _run_recording_removals(with_sports, spec, "3", 777, ledger=False)

        assert not _sports_calls(removal)

    def test_a_dry_run_passes_through(self, with_sports):
        spec = theme_row(theme_spec(picks=(ThemePick(tmdb_id=20, media=MediaType.MOVIE, origin="ai", reason=None),)))

        _, removal = _run_recording_removals(with_sports, spec, "3", 777, dry_run=True)

        assert _sports_calls(removal)[0].kwargs["dry_run"] is True

    def test_a_theme_naming_no_titles_judges_no_library(self, with_sports):
        _, removal = _run_recording_removals(with_sports, theme_row(), "3", 777)

        assert not _sports_calls(removal)

    def test_a_library_holding_a_named_title_keeps_its_row(self, with_sports):
        with_sports.plex.build_library_index.side_effect = lambda section, **kw: {10: 2010, 20: 2020, 30: 2030}
        spec = theme_row(theme_spec(picks=(ThemePick(tmdb_id=20, media=MediaType.MOVIE, origin="ai", reason=None),)))

        _, removal = _run_recording_removals(with_sports, spec, "3", 777)

        assert not _sports_calls(removal)


class TestAnUnvouchedReadNeverRemovesAnAiRow:
    def test_an_empty_library_index_reads_as_holding_the_titles(self, with_sports):
        everything = {900: 999, 10: 1010, 20: 1020, 30: 1030, 31: 1031}
        with_sports.plex.build_library_index.side_effect = lambda section, **kw: (
            {} if section.key == "3" else everything
        )
        spec = theme_row(theme_spec(picks=(ThemePick(20, MediaType.MOVIE, "ai", None),)))

        _, removal = _run_recording_removals(with_sports, spec, "3", 777)

        assert not _sports_calls(removal)

    def test_a_collection_missing_tonight_makes_the_theme_judge_by_kind_only(self, with_sports):
        everything = {900: 999, 10: 1010, 20: 1020, 30: 1030, 31: 1031}
        with_sports.plex.build_library_index.side_effect = lambda section, **kw: (
            {10: 2010, 30: 2030} if section.key == "3" else everything
        )
        with_sports.plex.collection_members.return_value = None
        theme = theme_spec(
            picks=(ThemePick(20, MediaType.MOVIE, "ai", None),),
            collections=(CollectionRef(section_key="1", title="Heist"),),
        )

        _, removal = _run_recording_removals(with_sports, theme_row(theme), "3", 777)

        assert not _sports_calls(removal)


def _existing(account_id: int, rating_key: int) -> MagicMock:
    """A person's copy of the themed row, already on the server and able to be rewritten."""
    collection = MagicMock(title="🌀 Twist endings" + row_marker(account_id), ratingKey=rating_key, labels=[])
    collection.items.return_value = []
    return collection


class TestAMinimumNumberOfTitles:
    """An Explore row is taken down in a library where fewer titles than its minimum fit (#333)."""

    @staticmethod
    def _on_plex(ctx):
        """Sarah's copy of the row, on the server from an earlier run."""
        row = _existing(100, 5151)
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [row] if label == "shortlist_sarah" and section.key == "1" else []
        )
        ctx.delivered_keys = {("sarah", "ai-twists", "1"): 5151}
        return row

    @staticmethod
    def _sarah(**overrides) -> list:
        return [make_profile("sarah", account_id=100, **overrides)]

    @staticmethod
    def _theme_holds(ctx, *ids: int) -> None:
        ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in ids}}
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: (
            [{"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 7.0} for t in ids]
            if media_type is MediaType.MOVIE and params.get("with_keywords") == str(TAG)
            else []
        )

    @staticmethod
    def _rated(ctx, *, best: list[int], rest: list[int]) -> None:
        """The theme's list holds ``best`` and ``rest``, the first rated far higher."""
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: (
            [
                {"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 9.0 if t in best else 5.0}
                for t in [*best, *rest]
            ]
            if media_type is MediaType.MOVIE and params.get("with_keywords") == str(TAG)
            else []
        )

    def test_a_row_below_its_minimum_is_removed_and_forgotten(self, ctx):
        row = self._on_plex(ctx)
        ctx.config.rows = [theme_row(min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_called_once_with(row)
        sarah = report.users[0]
        assert sarah.removed_deliveries == [{"row_slug": "ai-twists", "library_key": "1"}]
        assert sarah.picks == []
        entry = sarah.trace["selection"][0]
        assert (entry["delivered"], entry["below_min"]) == (0, {"found": 3, "needed": 5})
        assert sarah.reason == "Fewer titles fit than a row's minimum, so it isn't shown."

    @staticmethod
    def _films_and_shows(ctx) -> tuple[MagicMock, MagicMock]:
        """A film library holding three of the theme's titles and a TV library holding one, both on Plex already."""
        movies = ctx.plex.sections.return_value[0]
        tv = MagicMock(type="show", key="2", title="TV Shows")
        tv.collections.return_value = []
        ctx.plex.sections.return_value = [movies, tv]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv}
        indexes = {"1": {900: 999, 20: 1020, 30: 1030, 31: 1031}, "2": {50: 2050}}
        ctx.plex.build_library_index.side_effect = lambda section, **kwargs: indexes[section.key]
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: (
            [
                {"id": t, "title": f"T{t}", "genre_ids": [28], "vote_average": 7.0}
                for t in ((20, 30, 31) if media_type is MediaType.MOVIE else (50,))
            ]
            if params.get("with_keywords") == str(TAG)
            else []
        )
        films, shows = _existing(100, 5151), _existing(100, 6161)
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [films if section.key == "1" else shows] if label == "shortlist_sarah" else []
        )
        ctx.delivered_keys = {("sarah", "ai-twists", "1"): 5151, ("sarah", "ai-twists", "2"): 6161}
        theme = theme_spec(media=(MediaType.MOVIE, MediaType.SHOW))
        ctx.config.rows = [theme_row(theme, media="both", min_titles=3)]
        return films, shows

    def test_only_the_short_library_loses_the_row(self, ctx):
        _films, shows = self._films_and_shows(ctx)

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_called_once_with(shows)
        assert {p.tmdb_id for p in report.users[0].picks} == {20, 30, 31}
        assert report.users[0].removed_deliveries == [{"row_slug": "ai-twists", "library_key": "2"}]

    @pytest.mark.parametrize(("min_titles", "ids"), [(3, (20, 30, 31)), (None, (20, 30))], ids=["exactly", "off"])
    def test_exactly_the_minimum_and_no_minimum_are_shown(self, ctx, min_titles, ids):
        self._on_plex(ctx)
        self._theme_holds(ctx, *ids)
        ctx.config.rows = [theme_row(min_titles=min_titles)]

        report = pipeline_mod.run(ctx, self._sarah())

        assert {p.tmdb_id for p in report.users[0].picks} == set(ids)
        ctx.plex.delete_owned_collection.assert_not_called()

    def test_a_persons_smaller_row_size_lowers_the_minimum(self, ctx):
        self._on_plex(ctx)
        ctx.config.rows = [theme_row(min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah(row_overrides={"ai-twists": RowOverride(size=2)}))

        assert len(report.users[0].picks) == 2
        ctx.plex.delete_owned_collection.assert_not_called()

    def test_a_refresh_after_a_watch_takes_nothing_down(self, ctx):
        self._on_plex(ctx)
        ctx.config.contents_only = True
        ctx.config.refresh_targets = {("sarah", "ai-twists")}
        ctx.config.rows = [theme_row(min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.users[0].status == "ok"
        assert report.users[0].removed_deliveries == []
        assert not any(e.get("below_min") for e in report.users[0].trace["selection"])

    @pytest.mark.parametrize("watches", [4, 1], ids=["warm", "cold-start"])
    def test_an_unreadable_theme_leaves_the_row_alone(self, ctx, watches):
        self._on_plex(ctx)
        ctx.history_source.fetch.return_value = [
            make_watched("Die Hard", days_ago=i, rating_key=999) for i in range(1, watches + 1)
        ]
        ctx.config.rows = [theme_row(min_titles=5), RowSpec(slug="plain", name_template="Plain", size=5, media="movie")]

        with patch.object(run_inputs, "load_theme", side_effect=RuntimeError("TMDB 503")):
            report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.users[0].removed_deliveries == []

    @pytest.mark.parametrize("members", [None, []], ids=["missing", "empty"])
    def test_a_theme_missing_one_of_its_collections_leaves_the_row_alone(self, ctx, members):
        # Kometa empties a collection while it rebuilds it.
        self._on_plex(ctx)
        ctx.plex.collection_members.return_value = members
        ctx.config.rows = [theme_row(theme_spec(collections=(CollectionRef("1", "Heists"),)), min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert len(report.users[0].picks) == 3

    def test_a_genre_list_that_could_not_be_read_leaves_that_library_alone(self, ctx):
        self._films_and_shows(ctx)

        def names(media_type):
            if media_type is MediaType.SHOW:
                raise RuntimeError("TMDB 503")
            return {28: "Action"}

        ctx.tmdb.genre_names.side_effect = names

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert {p.tmdb_id for p in report.users[0].picks} == {20, 30, 31}
        assert report.users[0].removed_deliveries == []

    def test_a_theme_with_no_titles_at_all_leaves_the_row_alone(self, ctx):
        # TMDB answering an empty list and a theme nobody can fill look the same.
        self._on_plex(ctx)
        self._theme_holds(ctx)
        ctx.config.rows = [theme_row(min_titles=5)]

        pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()

    def test_an_empty_list_from_tmdb_leaves_the_row_alone_whatever_the_theme_names(self, ctx):
        self._on_plex(ctx)
        self._theme_holds(ctx, 20, 30)
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: []
        ctx.tmdb.list_item.side_effect = lambda tmdb_id, media_type: {
            "id": tmdb_id,
            "title": f"Film {tmdb_id}",
            "genre_ids": [28],
            "vote_average": 7.0,
        }
        named = tuple(ThemePick(tmdb_id=t, media=MediaType.MOVIE, origin="ai", reason=None) for t in (20, 30))
        ctx.config.rows = [theme_row(theme_spec(picks=named), min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.users[0].removed_deliveries == []

    def test_a_new_persons_row_is_left_alone_when_their_excluded_genres_cannot_be_checked(self, ctx):
        self._on_plex(ctx)
        ctx.history_source.fetch.return_value = [make_watched("Die Hard", days_ago=1, rating_key=999)]
        ctx.tmdb.genre_names.side_effect = RuntimeError("TMDB 503")
        ctx.tmdb.genre_ids_for.side_effect = RuntimeError("TMDB 503")
        ctx.config.rows = [theme_row(min_titles=2)]

        with captured_messages("INFO") as logged:
            pipeline_mod.run(ctx, self._sarah(excluded_genres={"Comedy"}))

        ctx.plex.delete_owned_collection.assert_not_called()
        assert any("row 'ai-twists' was not taken out of 'Movies'" in line for line in logged)

    def test_a_night_it_cannot_be_checked_does_not_put_a_short_row_up(self, ctx):
        ctx.plex.collection_members.return_value = None
        ctx.config.rows = [theme_row(theme_spec(collections=(CollectionRef("1", "Heists"),)), min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        assert report.users[0].picks == []
        ctx.plex.create_collection.assert_not_called()
        assert report.users[0].trace["selection"][0]["below_min"] == {"found": 3, "needed": 5}

    @pytest.mark.parametrize("min_titles", [4, None], ids=["with-a-minimum", "without"])
    def test_a_small_library_beside_a_big_one_keeps_its_own_titles(self, ctx, min_titles):
        # The pool keeps ten films. Picked as one, twenty better-rated ones in Movies would take every place.
        movies = ctx.plex.sections.return_value[0]
        kids = MagicMock(type="movie", key="2", title="Kids Movies")
        kids.collections.return_value = []
        ctx.plex.sections.return_value = [movies, kids]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        small = [81, 82, 83, 84]
        indexes = {"1": {900: 999, **{t: 1000 + t for t in BIG}}, "2": {t: 2000 + t for t in small}}
        ctx.plex.build_library_index.side_effect = lambda section, **kwargs: indexes[section.key]
        ctx.tmdb.discover_all.side_effect = lambda media_type, params: (
            [
                {"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 9.0 if t in BIG else 5.0}
                for t in [*BIG, *small]
            ]
            if params.get("with_keywords") == str(TAG)
            else []
        )
        ctx.delivered_keys = {("sarah", "ai-twists", "1"): 5151, ("sarah", "ai-twists", "2"): 6161}
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [_existing(100, 5151 if section.key == "1" else 6161)] if label == "shortlist_sarah" else []
        )
        ctx.config.rows = [theme_row(min_titles=min_titles)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        picks = report.users[0].picks
        assert {p.tmdb_id for p in picks if p.section_key == "2"} == set(small)
        assert len([p for p in picks if p.section_key == "1"]) == 5

    @pytest.mark.parametrize("carried", [[], [20]], ids=["built-afresh", "carried"])
    def test_titles_shown_recently_make_up_the_minimum(self, ctx, carried):
        self._on_plex(ctx)
        self._theme_holds(ctx, 20, 30, 31, 32, 33)
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(carried)}
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in (20, 30, 31, 32)})
        ctx.config.rows = [theme_row(min_titles=3, refresh_days=0, over_time=OverTime(repeat_cooldown_days=30))]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        ids = _ids(report, "sarah")
        assert len(ids) == 3 and {33, *carried} <= set(ids)
        assert report.users[0].exclusions_skipped == ["ai-twists"]

    def test_finished_titles_the_watched_share_drops_do_not_count_as_enough(self, ctx):
        # Five finished titles are new to the row, but a 20% share of ten keeps two of them, so three titles
        # shown recently make up the five.
        self._on_plex(ctx)
        finished, shown = [20, 30, 31, 32, 33], [41, 42, 43, 44, 45]
        self._theme_holds(ctx, *finished, *shown)
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in finished],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in shown})
        controls = OverTime(repeat_cooldown_days=30)
        ctx.config.rows = [theme_row(size=10, min_titles=5, watched_pct=0.2, over_time=controls)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        ids = set(_ids(report, "sarah"))
        assert (len(ids & set(finished)), len(ids & set(shown))) == (2, 3)

    def test_finished_titles_the_watched_share_allows_make_up_the_minimum(self, ctx):
        # Three unwatched titles, and two finished ones shown recently: a 20% share of ten lets both in.
        self._on_plex(ctx)
        finished, fresh = [20, 30], [41, 42, 43]
        self._theme_holds(ctx, *finished, *fresh)
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in finished],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in finished})
        controls = OverTime(repeat_cooldown_days=30)
        ctx.config.rows = [theme_row(size=10, min_titles=5, watched_pct=0.2, over_time=controls)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert set(_ids(report, "sarah")) == {*finished, *fresh}

    def test_finished_titles_already_in_the_row_use_up_the_watched_share(self, ctx):
        # Last night's two finished titles fill a 20% share of ten. With one new title, two of the unwatched ones
        # shown recently make up five; the finished one shown recently has no place left.
        self._on_plex(ctx)
        carried, finished, fresh, shown = [20, 30], 31, 41, [42, 43, 44]
        self._theme_holds(ctx, *carried, finished, fresh, *shown)
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in [*carried, finished]],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(carried)}
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in [*carried, finished, *shown]})
        controls = OverTime(repeat_cooldown_days=30)
        ctx.config.rows = [theme_row(size=10, min_titles=5, refresh_days=0, watched_pct=0.2, over_time=controls)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert set(_ids(report, "sarah")) == {*carried, fresh, 42, 43}

    def test_titles_a_refresh_swaps_out_do_not_count_towards_the_minimum(self, ctx):
        # The refresh keeps seven of last night's ten. None of the ten is among the ten best films any more, so the
        # three swapped out can't come back, and the 20% share lets two finished ones in: a film shown recently makes
        # up the tenth.
        self._on_plex(ctx)
        shown, carried, finished = BIG[:10], BIG[10:20], [20, 30, 31, 32, 33]
        everything = [*shown, *carried, *finished]
        ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in everything}}
        self._rated(ctx, best=[*shown, *finished], rest=carried)
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in finished],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior(carried)}
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in [*shown, *carried]})
        controls = OverTime(repeat_cooldown_days=30)
        ctx.config.rows = [theme_row(size=10, min_titles=10, refresh_days=1, watched_pct=0.2, over_time=controls)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        ids = set(_ids(report, "sarah"))
        assert [len(ids & set(group)) for group in (carried, finished, shown)] == [7, 2, 1]

    def test_titles_past_a_smaller_size_do_not_count_towards_the_minimum(self, ctx):
        # The row went from fifteen titles to ten since last night. She has finished eight of the ten that stay, and a
        # 20% share keeps two of those; the five past the new size are no longer among the ten best. With the two
        # unwatched ones that makes four, so a film shown recently makes up the fifth.
        self._on_plex(ctx)
        shown, finished, new_finished = BIG[:10], BIG[10:18], BIG[18]
        staying, cut = [61, 62], [63, 64, 65, 66, 67]
        everything = [*BIG[:19], *staying, *cut]
        ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in everything}}
        self._rated(ctx, best=BIG[:19], rest=[*staying, *cut])
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in [*finished, new_finished]],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.previous_picks = {("sarah", "ai-twists", "1"): _prior([*finished, *staying, *cut])}
        ctx.pick_history = FakeHistory({(t, MediaType.MOVIE) for t in [*shown, *finished, *staying, *cut]})
        controls = OverTime(repeat_cooldown_days=30)
        ctx.config.rows = [theme_row(size=10, min_titles=5, refresh_days=0, watched_pct=0.2, over_time=controls)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        ids = set(_ids(report, "sarah"))
        assert [len(ids & set(group)) for group in (finished, staying, shown)] == [2, 2, 1]

    def test_finished_titles_do_not_crowd_the_others_out_of_the_pool(self, ctx):
        # The pool keeps ten films, and the twelve best-rated are finished ones.
        self._on_plex(ctx)
        finished, fresh = BIG[:12], BIG[12:18]
        ctx.plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in [*finished, *fresh]}}
        self._rated(ctx, best=finished, rest=fresh)
        ctx.history_source.fetch.return_value = [
            *ctx.history_source.fetch.return_value,
            *[make_watched(f"Film {t}", days_ago=200, tmdb_id=t) for t in finished],
        ]
        ctx.config.max_seeds = 1  # seeds are left out of the pool, and these must be in it
        ctx.config.rows = [theme_row(size=10, min_titles=5, watched_pct=0.2)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        ids = set(_ids(report, "sarah"))
        assert set(fresh) <= ids and len(ids & set(finished)) == 2

    def test_copies_a_person_cannot_see_do_not_crowd_out_a_librarys_own_titles(self, ctx):
        # Both libraries hold the best-rated films, but she may only see the ones in Movies.
        movies = ctx.plex.sections.return_value[0]
        uhd = MagicMock(type="movie", key="2", title="4K Movies")
        uhd.collections.return_value = []
        ctx.plex.sections.return_value = [movies, uhd]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        both, own = BIG[:12], [81, 82, 83, 84]
        indexes = {
            "1": {900: 999, **{t: 1000 + t for t in both}},
            "2": {t: 2000 + t for t in [*both, *own]},
        }
        ctx.plex.build_library_index.side_effect = lambda section, **kwargs: indexes[section.key]
        ctx.token_for_user = lambda user: "sarah-token"
        ctx.plex.visible_to.side_effect = lambda token, keys: set(keys) - {2000 + t for t in both}
        self._rated(ctx, best=both, rest=own)
        ctx.delivered_keys = {("sarah", "ai-twists", "1"): 5151, ("sarah", "ai-twists", "2"): 6161}
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [_existing(100, 5151 if section.key == "1" else 6161)] if label == "shortlist_sarah" else []
        )
        ctx.config.rows = [theme_row(min_titles=4)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert {p.tmdb_id for p in report.users[0].picks if p.section_key == "2"} == set(own)

    def test_a_short_row_whose_delivery_was_never_recorded_is_still_removed(self, ctx):
        # The app stopped between writing the row and saving that it had.
        row = self._on_plex(ctx)
        row.title = "Your list" + row_marker(100)
        ctx.delivered_keys = {}
        ctx.config.rows = [theme_row(name_template="Your list", min_titles=5)]

        pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_called_once_with(row)

    def test_a_row_nothing_fits_says_none_did(self, ctx):
        self._on_plex(ctx)
        ctx.history_source.fetch.return_value = [
            make_watched("Die Hard", days_ago=1, rating_key=999),
            *[make_watched(f"Film {t}", days_ago=2, tmdb_id=t, rating_key=1000 + t) for t in (20, 30, 31)],
        ]
        ctx.config.rows = [theme_row(min_titles=2)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_called_once()
        [entry] = [e for e in report.users[0].trace["selection"] if e.get("below_min")]
        assert entry["below_min"] == {"found": 0, "needed": 2}

    def test_a_row_that_is_not_shown_keeps_no_titles_from_another(self, ctx):
        ctx.config.rows = [
            theme_row(slug="ai-a", min_titles=5),
            theme_row(slug="ai-b", over_time=OverTime(avoid_rows=("ai-a",))),
        ]

        report = pipeline_mod.run(ctx, self._sarah())

        assert _ids(report, "sarah", "ai-a") == []
        assert set(_ids(report, "sarah", "ai-b")) == {20, 30, 31}
        assert report.users[0].exclusions_skipped == []

    def test_a_library_whose_contents_could_not_be_read_is_left_alone(self, ctx):
        self._on_plex(ctx)
        ctx.plex.build_library_index.return_value = {}
        ctx.config.rows = [theme_row(min_titles=5)]

        pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()

    def test_a_dry_run_deletes_nothing_and_reports_the_removal(self, ctx):
        self._on_plex(ctx)
        ctx.config.dry_run = True
        ctx.config.rows = [theme_row(min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.users[0].diff.deleted == ["🌀 Twist endings"]
        assert report.users[0].removed_deliveries == []

    def test_the_row_comes_back_once_enough_titles_fit(self, ctx):
        self._on_plex(ctx)
        ctx.config.rows = [theme_row(min_titles=5)]
        pipeline_mod.run(ctx, self._sarah())
        # What the server persists from that run: no collection and no ledger entry.
        ctx.plex.find_owned_collections.side_effect = None
        ctx.delivered_keys = {}
        self._theme_holds(ctx, 20, 30, 31, 32, 33)

        report = pipeline_mod.run(ctx, self._sarah())

        assert len(report.users[0].picks) == 5
        assert report.users[0].diff.created

    def test_a_short_row_that_is_not_on_plex_writes_nothing(self, ctx):
        ctx.config.rows = [theme_row(min_titles=5)]

        report = pipeline_mod.run(ctx, self._sarah())

        sarah = report.users[0]
        assert (sarah.status, sarah.picks, sarah.diff.created, sarah.diff.deleted) == ("ok", [], False, [])
        ctx.plex.delete_owned_collection.assert_not_called()

    def test_another_persons_row_and_excludes_are_untouched(self, ctx):
        hers = _existing(100, 5151)
        his = _existing(200, 6161)
        ctx.plex.find_owned_collections.side_effect = lambda section, label: {
            "shortlist_sarah": [hers],
            "shortlist_mike": [his],
        }.get(label, [])
        ctx.delivered_keys = {("sarah", "ai-twists", "1"): 5151, ("mike", "ai-twists", "1"): 6161}
        ctx.config.rows = [theme_row(min_titles=5)]
        sarah, mike = _people()
        mike.row_overrides = {"ai-twists": RowOverride(size=3)}

        report = pipeline_mod.run(ctx, [sarah, mike])

        ctx.plex.delete_owned_collection.assert_called_once_with(hers)
        his_report = next(u for u in report.users if u.username == "mike")
        assert (len(his_report.picks), his_report.removed_deliveries) == (3, [])
        assert "label!=Shortlist_mike" in ctx.plextv.users[0].filters["filterMovies"]

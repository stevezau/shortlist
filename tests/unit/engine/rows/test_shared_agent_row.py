"""An agent row for everyone: a shared row filled from the agent's list, reading nobody's history."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
import shortlist.engine.run_inputs as run_inputs
from shortlist.engine.context import EngineContext
from shortlist.engine.models import NO_AGENT_LIST, MediaType, RowLimits, RowSpec, TitleKey
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows import shared as shared_rows
from shortlist.engine.themes.seasons import SeasonTitles
from shortlist.engine.themes.themes import ThemePick, ThemeSpec, ThemeTitles
from tests.conftest import make_profile, make_watched, plextv_user

THEME = ThemeSpec(
    slug="agent",
    name="Right now",
    emoji=None,
    media=(MediaType.MOVIE,),
    tags=(),
    genres=(),
    excluded_genres=(),
    collections=(),
    picks=(
        ThemePick(20, MediaType.MOVIE, "ai", "In the news"),
        ThemePick(10, MediaType.MOVIE, "ai", "Just out"),
        ThemePick(404, MediaType.MOVIE, "ai", "Not held"),
    ),
    rules=RowLimits(),
    min_votes=None,
)
TITLES = ThemeTitles(
    titles=SeasonTitles(
        ids={MediaType.MOVIE: frozenset({10, 20}), MediaType.SHOW: frozenset()},
        in_library={MediaType.MOVIE: [{"id": 10, "title": "Ten"}, {"id": 20, "title": "Twenty"}], MediaType.SHOW: []},
    ),
    reasons={TitleKey(10, MediaType.MOVIE): "Just out"},
    own=frozenset({TitleKey(10, MediaType.MOVIE), TitleKey(20, MediaType.MOVIE)}),
)


def spec(**overrides) -> RowSpec:
    fields = {"slug": "news", "name_template": "{theme}", "size": 5, "shared": True, "agent": "everyone"}
    return RowSpec(**(fields | {"theme": THEME} | overrides))


def build(ctx: EngineContext, row: RowSpec):
    ctx.delivery_sections = ctx.plex.sections()
    ctx.section_index = {str(s.key): {10: 1010, 20: 1020} for s in ctx.delivery_sections}
    users = [make_profile("sarah", account_id=100)]
    report = SimpleNamespace(users=[])
    user_report, _ = shared_rows.run_shared(ctx, row, users, {}, {}, report)
    return user_report


def test_it_delivers_the_agents_titles_in_its_order_and_reads_no_history(ctx: EngineContext):
    ctx.theme_titles = {"agent": TITLES}
    ctx.history_source.fetch.side_effect = AssertionError("an agent row for everyone read a history")

    report = build(ctx, spec())

    assert report.status == "ok", report.error
    assert [(p.tmdb_id, p.reason) for p in report.picks] == [(20, "In the news"), (10, "Just out")]
    ctx.history_source.fetch.assert_not_called()


def test_histories_already_on_the_profiles_are_not_counted(ctx: EngineContext):
    ctx.theme_titles = {"agent": TITLES}

    assert build(ctx, spec()).counts.history == 0


@pytest.mark.parametrize(
    "overrides",
    [{"theme": None}, {"agent": None}, {"agent": "person"}],
    ids=["no-list-yet", "an-ordinary-theme", "a-persons-agent-row"],
)
def test_nothing_is_written_otherwise(ctx: EngineContext, overrides):
    ctx.theme_titles = {"agent": TITLES}

    report = build(ctx, spec(**overrides))

    assert report.status == "skipped"
    expected = NO_AGENT_LIST if "theme" in overrides else shared_rows.SHARED_AI_ROW_REASON
    assert report.reason == expected
    ctx.plex.create_collection.assert_not_called()


def test_a_persons_agent_row_with_no_list_builds_nothing_for_them(ctx: EngineContext, mock_plextv):
    ctx.config.rows = [RowSpec(slug="mine", name_template="{theme}", size=5, agent="person")]
    mock_plextv.users = [plextv_user(100, "sarah")]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    assert report.users[0].reason == NO_AGENT_LIST
    ctx.plex.create_collection.assert_not_called()


def test_a_new_one_is_labelled_and_hidden_from_outsiders_before_it_is_promoted(
    ctx: EngineContext, mock_plextv, monkeypatch
):
    monkeypatch.setattr(run_inputs, "load_theme", lambda *args, **kwargs: TITLES)
    ctx.config.rows = [spec(audience={100})]
    mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(300, "jess")]
    events: list[tuple] = []

    def create(section, title, items):
        events.append(("create", title))
        return MagicMock()

    def put(account_id, fields):
        events.append(("filter", account_id, fields.get("filterMovies", "").lower()))
        for user in mock_plextv.users:
            if user.id == account_id:
                user.filters.update(fields)

    ctx.plex.create_collection.side_effect = create
    mock_plextv.update_user_filters.side_effect = put
    ctx.plex.find_owned_collections.side_effect = lambda section, label: (
        [MagicMock(ratingKey=77, title="Right now")] if label.endswith("_shared_news") else []
    )
    ctx.plex.promote.side_effect = lambda *args, **kwargs: events.append(("promote",))

    pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    created = next(i for i, e in enumerate(events) if e[0] == "create" and e[1].startswith("Right now"))
    hidden = next(i for i, e in enumerate(events) if e[0] == "filter" and e[1] == 300 and "_shared_news" in e[2])
    promoted = events.index(("promote",))
    assert created < hidden < promoted, events


MARK = row_marker(0)


def on_plex(ctx: EngineContext, *, show_index: dict[int, int] | None = None):
    """A movie and a show library, each holding this row's collection from last week. The list is films only."""
    movies, shows = ctx.plex.sections()[0], MagicMock(key="2", type="show", title="TV")
    ctx.delivery_sections = [movies, shows]
    ctx.section_index = {str(movies.key): {10: 1010, 20: 1020}, "2": {99: 990} if show_index is None else show_index}
    ours = MagicMock(ratingKey=88, title="Last week" + MARK)
    foreign = MagicMock(ratingKey=89, title="Last week" + MARK)
    labels = {"shortlist__shared_news": [ours], "Overlay": [foreign]}
    ctx.plex.sections.return_value = [movies, shows]
    ctx.plex.find_owned_collections.side_effect = lambda section, label: (
        labels.get(label, []) if section is shows else []
    )
    return ours, foreign


def deliver(ctx: EngineContext):
    report = SimpleNamespace(users=[])
    user_report, _ = shared_rows.run_shared(ctx, spec(), [make_profile("sarah", account_id=100)], {}, {}, report)
    return user_report


def test_a_library_the_new_list_has_nothing_for_loses_only_this_rows_collection(ctx: EngineContext):
    ctx.theme_titles = {"agent": TITLES}
    ours, _foreign = on_plex(ctx)

    report = deliver(ctx)

    assert report.status == "ok", report.error
    ctx.plex.delete_owned_collection.assert_called_once_with(ours)
    assert report.diff.deleted == ["Last week"]
    assert report.removed_deliveries == [{"row_slug": "news", "library_key": "2"}]


@pytest.mark.parametrize("unsure", ["empty-index", "own-incomplete"])
def test_it_is_kept_when_the_read_cannot_be_vouched_for(ctx: EngineContext, unsure):
    ctx.theme_titles = {"agent": replace(TITLES, own_complete=unsure != "own-incomplete")}
    on_plex(ctx, show_index={} if unsure == "empty-index" else None)

    assert deliver(ctx).status == "ok"
    ctx.plex.delete_owned_collection.assert_not_called()


def test_a_dry_run_reports_the_removal_and_deletes_nothing(ctx: EngineContext):
    ctx.theme_titles = {"agent": TITLES}
    ctx.config.dry_run = True
    on_plex(ctx)

    report = deliver(ctx)

    ctx.plex.delete_owned_collection.assert_not_called()
    assert "Last week" in report.diff.deleted and report.removed_deliveries == []


def test_a_persons_agent_row_leaves_a_library_its_list_has_nothing_for(ctx: EngineContext, mock_plextv, monkeypatch):
    monkeypatch.setattr(run_inputs, "load_theme", lambda *args, **kwargs: TITLES)
    both = replace(THEME, media=(MediaType.MOVIE, MediaType.SHOW))
    ctx.config.rows = [
        RowSpec(slug="mine", name_template="Mine", size=5, agent="person", person_themes=(("sarah", both),))
    ]
    mock_plextv.users = [plextv_user(100, "sarah")]
    movies, shows = ctx.plex.sections()[0], MagicMock(key="2", type="show", title="TV")
    ctx.plex.sections.return_value = [movies, shows]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: shows}
    ctx.plex.build_library_index.side_effect = lambda section: {99: 990} if section is shows else {10: 1010, 20: 1020}
    ctx.delivered_keys = {("sarah", "mine", "2"): 88}
    ours = MagicMock(ratingKey=88, title="Mine" + row_marker(100))
    ctx.plex.find_owned_collections.side_effect = lambda section, label: [ours] if section is shows else []

    pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    ctx.plex.delete_owned_collection.assert_called_once_with(ours)


@pytest.mark.parametrize("watched", [0, 4], ids=["too-little-history", "with-history"])
def test_a_persons_agent_row_keeps_the_agents_order(ctx: EngineContext, mock_plextv, monkeypatch, watched):
    """The AI listed Twenty before Ten, which is neither alphabetical nor the order of the library's keys."""
    monkeypatch.setattr(run_inputs, "load_theme", lambda *args, **kwargs: TITLES)
    ctx.config.rows = [
        RowSpec(slug="mine", name_template="Mine", size=5, agent="person", person_themes=(("sarah", THEME),))
    ]
    mock_plextv.users = [plextv_user(100, "sarah")]
    movies = ctx.plex.sections()[0]
    ctx.plex.sections.return_value = [movies]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    ctx.plex.build_library_index.return_value = {10: 1010, 20: 1020}
    history = [make_watched(f"Seen {n}", tmdb_id=500 + n, rating_key=900 + n) for n in range(watched)]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100, history=history)])

    assert [p.tmdb_id for p in report.users[0].picks] == [20, 10], report.users[0].reason


@pytest.mark.parametrize("scope", ["everyone", "person"])
def test_a_row_says_why_its_first_list_could_not_be_made(ctx: EngineContext, mock_plextv, scope):
    why = "No list could be made for this row. The AI declined."
    ctx.config.rows = [RowSpec(slug="mine", name_template="{theme}", size=5, agent=scope, shared=scope == "everyone")]
    ctx.agent_list_notes = {("" if scope == "everyone" else "sarah", "mine"): why}
    mock_plextv.users = [plextv_user(100, "sarah")]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    assert why in [user.reason for user in report.users]

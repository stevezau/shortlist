"""What the model is told about one person, and what it may not offer them."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.agent.history import viewer_of
from shortlist.engine.agent.loop import run_agent
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.context import EngineContext
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.engine.themes.themes import ThemePick
from tests.conftest import NOW, MemorySnapshotStore, fake_media_item, make_profile, make_watched, plextv_user
from tests.log_support import captured_messages
from tests.unit.engine.agent.support import ScriptedCurator, build, library_table, search
from tests.unit.engine.themes.themes_support import theme_row, theme_spec

TODAY = NOW.astimezone().date()


def watched(tmdb_id: int, title: str = "", **kw):
    return make_watched(title or f"Film {tmdb_id}", tmdb_id=tmdb_id, **kw)


def viewer(
    tmp_path, profile, *, share=0.0, titles=50, media="both", unstarted_only=False, table=None, today=TODAY, **kw
):
    return viewer_of(
        profile,
        table or library_table(tmp_path),
        share=share,
        media=media,
        unstarted_only=unstarted_only,
        titles=titles,
        today=today,
        **kw,
    )


def test_only_as_many_titles_as_asked_for_newest_first(tmp_path):
    profile = make_profile("Zelda Quint", history=[watched(i, days_ago=i) for i in range(1, 31)])

    seen = viewer(tmp_path, profile, titles=10)

    lines = [line for line in seen.taste.splitlines() if line.startswith("- ")]
    assert seen.count == 10
    assert lines[0].startswith("- Film 1 |") and lines[-1].startswith("- Film 10 |")


def test_what_they_liked_leaves_out_what_they_dropped_blocked_or_rated_low(tmp_path):
    show = {"media_type": MediaType.SHOW, "leaf_count": 10}
    history = [
        watched(1, days_ago=1),
        make_watched("Dropped", tmdb_id=50, days_ago=2, viewed_leaf_count=1, **show),
        make_watched("Kept up", tmdb_id=51, days_ago=3, viewed_leaf_count=5, **show),
        watched(2, days_ago=4, user_rating=2.0),
        watched(3, days_ago=5, user_rating=9.0),
        watched(4, days_ago=6),
    ]
    profile = make_profile(history=history, blocked_seeds={(4, MediaType.MOVIE)})
    kept = ((1, MediaType.MOVIE), (51, MediaType.SHOW), (3, MediaType.MOVIE))

    assert viewer(tmp_path, profile, dislike_threshold=2.0).liked == kept
    # Respect Plex ratings is off.
    assert (2, MediaType.MOVIE) in viewer(tmp_path, profile).liked


def test_two_hundred_long_titles_are_all_listed(tmp_path):
    history = [watched(i, title=f"{'A long film name ' * 5}{i}", days_ago=i) for i in range(1, 201)]

    assert viewer(tmp_path, make_profile(history=history), titles=200).count == 200


def test_a_cut_is_logged(tmp_path, monkeypatch):
    monkeypatch.setattr("shortlist.engine.agent.history.HISTORY_TEXT_MAX", 120)
    profile = make_profile(history=[watched(i, days_ago=i) for i in range(1, 9)])

    with captured_messages("INFO") as logged:
        seen = viewer(tmp_path, profile)

    assert seen.count < 8
    assert any("older watched title" in message for message in logged)


def test_each_line_says_when_how_much_how_often_and_their_rating_and_no_name(tmp_path):
    history = [
        watched(1, year=2001, days_ago=0, watch_count=3, user_rating=9.0),
        watched(2, days_ago=3),
        make_watched("A Show", media_type=MediaType.SHOW, tmdb_id=50, days_ago=1, viewed_leaf_count=3, leaf_count=10),
        watched(3, days_ago=200),
    ]
    profile = make_profile("Zelda Quint", account_id=424242, nickname="Zed", history=history)

    text = viewer(tmp_path, profile).taste

    assert "- Film 1 (2001) | film | today | finished | watched 3 times | rated 9/10" in text
    assert "- A Show | show | yesterday | 3 of 10 episodes" in text
    assert "- Film 2 | film | 3 days ago | finished" in text
    assert f"- Film 3 | film | in {(TODAY - timedelta(days=200)):%B}" in text
    assert "Most watched genres: Drama (3)" in text
    assert not any(name in text for name in ("Zelda", "Quint", "Zed", "424242"))


def test_an_old_watch_names_its_year_and_an_undated_one_no_date(tmp_path):
    profile = make_profile(history=[watched(1, days_ago=800), watched(2, days_ago=30_000)])

    text = viewer(tmp_path, profile, today=date(2026, 12, 27)).taste

    assert f"in {NOW - timedelta(days=800):%B %Y}" in text
    assert "- Film 2 | film | finished" in text


def test_a_blocked_title_is_left_out_of_the_history(tmp_path):
    profile = make_profile(history=[watched(1), watched(2)], blocked_seeds={(2, MediaType.MOVIE)})

    assert "Film 2" not in viewer(tmp_path, profile).taste


def shows_table(tmp_path) -> LibraryTable:
    """Films 1-12, then shows: 1 finished, 2 one episode in."""
    table = library_table(tmp_path)
    table.replace_section(
        "2",
        "sig",
        [TitleRow("2", 2000 + i, i, MediaType.SHOW, f"Show {i}", year=2020, genres="Drama") for i in (1, 2)],
    )
    return table


def show(tmdb_id: int, viewed: int):
    return make_watched(
        f"Show {tmdb_id}", media_type=MediaType.SHOW, tmdb_id=tmdb_id, viewed_leaf_count=viewed, leaf_count=20
    )


def every_tool(table, seen):
    tmdb = MagicMock()
    tmdb.trending.return_value = [{"id": i, "title": f"Film {i}"} for i in range(1, 13)]
    tmdb.suggestions.return_value = [({"id": i}, 1.0) for i in range(1, 13)]
    popular = [MagicMock(media=MediaType.MOVIE, tmdb_id=i) for i in range(1, 13)]
    tools = Toolbox(
        table,
        media=(MediaType.MOVIE, MediaType.SHOW),
        tmdb=tmdb,
        viewer=seen,
        similar=True,
        popular=popular,
        watchlist=[(MediaType.MOVIE, i) for i in range(1, 13)],
    )
    asked = [
        ("search_library", {}),
        ("trending", {"kind": "film"}),
        ("popular_here", {}),
        ("their_watchlist", {}),
        ("similar_titles", {"like": "Film 12"}),
        ("check_titles", {"names": ["Film 1 (2001)", "Show 1", "Show 2"]}),
    ]
    return tools, {name: tools.call(name, arguments).text for name, arguments in asked}


def test_at_share_nought_a_touched_title_gets_no_id_from_any_tool(tmp_path):
    table = shows_table(tmp_path)
    profile = make_profile(history=[watched(1), show(1, 20), show(2, 1)])
    seen = viewer(tmp_path, profile, table=table)

    tools, texts = every_tool(table, seen)

    assert not {"m1", "s1", "s2"} & set(tools.handed)
    assert "m2" in tools.handed
    for name, text in texts.items():
        assert not any(line.startswith(("m1 |", "s1 |", "s2 |")) for line in text.splitlines()), name
    assert "they have already watched it | Film 1 (2001)" in texts["check_titles"]


def test_above_share_nought_a_watched_title_is_offered_and_marked(tmp_path):
    table = shows_table(tmp_path)
    profile = make_profile(history=[watched(1), show(1, 20), show(2, 1)])
    seen = viewer(tmp_path, profile, share=0.5, table=table)

    _tools, texts = every_tool(table, seen)

    lines = {line.split(" | ")[0]: line for line in texts["check_titles"].splitlines()}
    assert " | watched" in lines["m1"] and " | watched" in lines["s1"]
    # One episode of twenty is not watched by delivery's cap either.
    assert " | watched" not in lines["s2"]


def test_a_blocked_title_is_never_offered_at_any_share(tmp_path):
    table = shows_table(tmp_path)
    profile = make_profile(history=[watched(1)], blocked_seeds={(2, MediaType.MOVIE)})

    for share in (0.0, 1.0):
        tools, texts = every_tool(table, viewer(tmp_path, profile, share=share, table=table))
        assert "m2" not in tools.handed, texts


def test_an_unstarted_only_row_hides_a_started_show_at_any_share(tmp_path):
    table = shows_table(tmp_path)
    profile = make_profile(history=[show(2, 1)])

    seen = viewer(tmp_path, profile, share=1.0, unstarted_only=True, table=table)

    assert (2, MediaType.SHOW) in seen.hidden


class _TakesEverything(ScriptedCurator):
    """Searches, then builds from every ID it was handed."""

    def __init__(self) -> None:
        super().__init__(search())

    def converse(self, system, conversation, tools, *, max_tokens=8000):
        if not self.script:
            answer = conversation[-1][0].text
            self.script.append(build([line.split(" | ")[0] for line in answer.splitlines()], name="All of it"))
        return super().converse(system, conversation, tools, max_tokens=max_tokens)


def test_a_nought_percent_row_delivers_full_size_from_the_agents_list(
    tmp_path, engine_config, mock_plextv, mock_tmdb, mock_curator
):
    table = library_table(tmp_path)
    seen = [watched(i, rating_key=1000 + i) for i in range(1, 7)]
    tools = Toolbox(table, media=(MediaType.MOVIE,), viewer=viewer(tmp_path, make_profile(history=seen), table=table))
    result = run_agent(_TakesEverything(), tools, system="s", message="m", max_steps=4, max_tokens=10_000)

    plex = MagicMock()
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies.collections.return_value = []
    plex.sections.return_value = [movies]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    plex.build_library_index.return_value = {i: 1000 + i for i in range(1, 13)}
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []
    plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])
    history = MagicMock()
    history.fetch.return_value = seen
    mock_tmdb.suggestions.return_value = []
    mock_tmdb.discover_all.return_value = []
    mock_tmdb.list_item.side_effect = lambda tmdb_id, _media: {"id": tmdb_id, "title": f"Film {tmdb_id}"}
    mock_plextv.users = [plextv_user(100, "sarah")]
    ctx = EngineContext(
        config=engine_config,
        plex=plex,
        plextv=mock_plextv,
        tmdb=mock_tmdb,
        history_source=history,
        curator=mock_curator,
        snapshots=MemorySnapshotStore(),
    )
    picks = tuple(ThemePick(p.key.tmdb_id, p.key.media_type, "ai", None) for p in result.picks)
    ctx.config.rows = [theme_row(theme_spec(tags=(), picks=picks), size=6, watched_pct=0.0)]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    delivered = [p.tmdb_id for p in report.users[0].picks]
    assert sorted(delivered) == [7, 8, 9, 10, 11, 12]


def test_the_history_tool_answers_with_the_viewers_text(tmp_path):
    seen = viewer(tmp_path, make_profile(history=[watched(1)]))
    tools = Toolbox(library_table(tmp_path), media=(MediaType.MOVIE,), viewer=seen)

    answer = tools.call("person_taste", {})

    assert (answer.text, answer.found, len(answer.names)) == (seen.taste, 1, 1)

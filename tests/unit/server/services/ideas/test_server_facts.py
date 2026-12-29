"""What is said about a server must be true of it, and never about one person among several."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import TitleScores
from shortlist.server.db.models import User, WatchedTitle, WatchlistTitle, WatchSession
from shortlist.server.services.ideas.server_facts import Sitting, count_facts, read_server
from tests.unit.server.services.ideas.server_support import MOVIE, NOW, SHOW, days_ago, said, server, title


def films(numbers: range, **values) -> list:
    return [title(n, **values) for n in numbers]


def test_facts_are_numbered_in_order():
    facts = count_facts(server(films(range(1, 4)), {1: {(MOVIE, 1): days_ago(1)}, 2: {}}))

    assert [fact.id for fact in facts] == [f"f{n}" for n in range(1, len(facts) + 1)]
    assert facts[0].text == "The libraries hold 3 films and 0 shows."


def test_what_is_watched_beyond_its_share_is_said_with_how_many_people():
    library = films(range(1, 21), genres="Heist") + films(range(21, 201), genres="Drama")
    # 20 of 40 watches are heists, which are a tenth of the library.
    watched = {
        person: {(MOVIE, n): days_ago(5) for n in [*range(start, start + 10), *range(30, 40)]}
        for person, start in ((1, 1), (2, 11))
    }

    text = said(server(library, watched))

    assert (
        "Heist films are 10% of the films here but 50% of the films watched in the last 120 days, by 2 people." in text
    )
    assert "Drama films are 90% of the films here but only 50% of the films watched in the last 120 days." in text


def test_one_persons_taste_among_several_is_never_told():
    library = films(range(1, 21), genres="Heist", directors="Ann Heist") + films(range(21, 201), genres="Drama")
    hers = {(MOVIE, n): days_ago(5, plays=3) for n in range(1, 21)}
    watched = {1: hers, 2: {(MOVIE, n): days_ago(5) for n in range(30, 60)}}

    text = said(server(library, watched))

    assert "Heist films are" not in text and "Ann Heist" not in text and "more than once" not in text
    assert not any(row.title in text for row in library[:20])


def test_what_only_one_of_several_watched_lately_is_not_summed_up():
    """Four people, and every recent watch is one person's: leaving horror alone is their habit, not the server's."""
    library = films(range(1, 21), genres="Horror") + films(range(21, 201), genres="Drama")
    watched = {1: {(MOVIE, n): days_ago(5) for n in range(30, 60)}, 2: {}, 3: {}, 4: {(MOVIE, 31): days_ago(400)}}

    text = said(server(library, watched))

    assert "of the films watched" not in text
    assert "Rows are built for 4 people. Few or none watched anything in the last 30 days." in text


def test_with_one_person_what_they_do_is_told():
    library = films(range(1, 21), genres="Heist", directors="Ann Heist") + films(range(21, 201), genres="Drama")
    library += films(range(201, 207), imdb=8.5)
    watched = {1: {(MOVIE, n): days_ago(n, plays=2) for n in range(1, 21)}}

    text = said(server(library, watched))

    # Others may use the server without getting rows, and what they watched is not read.
    assert "6 films rated 8 or more on IMDb have never been watched by anyone who gets rows, such as" in text

    assert "Rows are built for 1 person. 1 person watched something in the last 30 days." in text
    assert "but 100% of the films watched in the last 120 days, by 1 person." in text
    assert "1 person has watched 3 or more films directed by Ann Heist. 20 are here." in text
    assert "The last films watched: Film 1, Film 2, Film 3" in text
    assert "1 person has watched a film more than once. Most often Film" in text


def test_before_anyone_has_watched_it_says_so_and_describes_the_library():
    library = [title(n, genres="Drama" if n % 4 else "War", cast="Bo Star") for n in range(1, 41)]

    text = said(server(library, people=4))

    assert "Rows are built for 4 people. Shortlist does not know yet what they watch." in text
    assert "What the films are: Drama 75%, War 25%." in text
    assert "The people with the most films here: Bo Star (40)." in text


def test_nothing_is_called_unwatched_before_shortlist_knows_what_anyone_watched():
    added = int((NOW - timedelta(days=10)).timestamp())
    library = films(range(1, 13), imdb=8.5, added_at=added) + films(range(13, 41), added_at=0)

    text = said(server(library, people=4))

    assert "never been watched" not in text
    assert "The libraries hold 12 films rated 8 or more on IMDb, such as Film 1" in text
    assert "12 films were added in the last 60 days, such as Film 1" in text


def test_a_makers_unwatched_titles_are_counted_from_everyone_who_gets_rows():
    library = films(range(1, 9), cast="Bo Star")
    watched = {person: {(MOVIE, n): days_ago(400) for n in (1, 2, 3)} for person in (1, 2)}
    watched[3] = {(MOVIE, n): days_ago(400) for n in (4, 5, 6, 7)}

    text = said(server(library, watched))

    assert "3 people have each watched 3 or more films with Bo Star. 8 are here, and 1 of them has never been" in text
    assert "never been watched by anyone who gets rows." in text


def test_the_best_unwatched_titles_are_the_ones_every_score_agrees_on():
    library = [title(n, imdb=8.1, tmdb_rating=8.0, rt_audience=9.0) for n in range(1, 7)]
    library.append(title(7, imdb=9.9, title="Rated By Four People"))

    text = said(server([*library, title(50)], {1: {(MOVIE, 50): days_ago(400)}, 2: {}}))

    [line] = [line for line in text.splitlines() if "rated 8 or more" in line]
    assert line.startswith(
        "7 films rated 8 or more on IMDb have never been watched by anyone who gets rows, such as Film"
    )
    assert line.endswith("Rated By Four People.")


@pytest.mark.parametrize(("new", "told"), [(12, True), (90, False), (5, False)])
def test_new_titles_are_news_only_in_a_library_that_is_not_all_new(new, told):
    lately, long_ago = ((NOW - timedelta(days=days)).timestamp() for days in (10, 900))
    library = films(range(1, new + 1), added_at=int(lately)) + films(range(new + 1, 101), added_at=int(long_ago))

    text = said(server([*library, title(900)], {1: {(MOVIE, 900): days_ago(400)}, 2: {}}))

    assert (f"{new} films were added in the last 60 days, and {new} of them have never been" in text) is told


@pytest.mark.parametrize(("watchers", "told"), [(1, False), (2, True)])
def test_how_far_one_person_among_several_got_through_the_new_titles_is_not_told(watchers, told):
    lately = int((NOW - timedelta(days=10)).timestamp())
    library = films(range(1, 13), added_at=lately) + films(range(13, 101), added_at=0)
    watched = {n: {(MOVIE, key): days_ago(1) for key in range(1, 13)} if n <= watchers else {} for n in range(1, 5)}

    text = said(server(library, watched))

    assert "12 films were added in the last 60 days" in text
    assert ("all of them have been watched" in text) is told


def test_shows_finished_and_shows_left():
    library = [title(n, SHOW) for n in (1, 2, 3)]
    theirs = {
        (SHOW, 1): days_ago(200, watched=10, episodes=10),
        (SHOW, 2): days_ago(90, watched=3, episodes=10),
        # Still watching it.
        (SHOW, 3): days_ago(5, watched=3, episodes=10),
    }

    text = said(server(library, {1: theirs, 2: theirs}))

    assert "The shows finished by the most people: Show 1 by 2 people." in text
    assert (
        "In the last year 2 people watched two or more episodes of a show and stopped, with no return for 60 days. "
        "Most often Show 2 by 2 people." in text
    )


def test_a_list_with_nothing_to_name_is_not_begun():
    """Two people who each left a different show: that they did is told, and neither show is."""
    library = [title(1, SHOW), title(2, SHOW)]
    left = days_ago(90, watched=3, episodes=10)

    text = said(server(library, {1: {(SHOW, 1): left}, 2: {(SHOW, 2): left}}))

    assert text.endswith("with no return for 60 days.") and "Most often" not in text


def sittings(people: int, long_share: float, long_by: int | None = None) -> tuple[Sitting, ...]:
    # Saturday evenings, then Tuesday late.
    days = (NOW.replace(day=26, hour=19), NOW.replace(day=22, hour=22))
    return tuple(
        Sitting(long_by or 1 + n % people, days[n % 2], 140.0, long_share)
        if n % 4 < 2
        else Sitting(1 + n % people, days[n % 2], 95.0, 0.99)
        for n in range(80)
    )


def test_when_films_are_watched_and_whether_long_ones_are_finished():
    text = said(server(films(range(1, 4)), {1: {}, 2: {}}, sittings=sittings(2, 0.5)))

    assert "50% of films are started from Friday to Sunday, and 50% after 9 pm." in text
    assert "100% of sittings with a film of 130 minutes or more end before the film does, against less than 1%" in text


def test_sittings_say_nothing_about_length_when_long_films_are_finished_too_or_of_one_person():
    finished = said(server(films(range(1, 4)), {1: {}, 2: {}}, sittings=sittings(2, 0.99)))
    alone = said(server(films(range(1, 4)), {1: {}, 2: {}}, sittings=sittings(1, 0.5)))

    # Two people, and every long film is one person's.
    hers = said(server(films(range(1, 4)), {1: {}, 2: {}}, sittings=sittings(2, 0.5, long_by=1)))

    assert "after 9 pm" in hers and "sittings with a film" not in hers
    assert "after 9 pm" in finished and "sittings with a film" not in finished
    assert "after 9 pm" not in alone


def test_family_viewing_and_watchlists_are_counted():
    library = films(range(1, 11), content_rating="PG")
    theirs = {(MOVIE, n): days_ago(20) for n in range(1, 9)}
    saved = {person: {(MOVIE, n) for n in range(1, 7)} for person in (1, 2)}

    text = said(server(library, {1: theirs, 2: theirs}, saved=saved))

    assert "2 people mostly watch titles rated for children or families." in text
    assert "2 people have 5 or more titles on their Plex Watchlist that are already here" in text


def _person(session: Session, account: int, **values) -> int:
    user = User(plex_account_id=account, username=f"person{account}", slug=f"person{account}", **values)
    session.add(user)
    session.flush()
    return user.id


def _saw(session: Session, person: int, tmdb_id: int, *, section: str = "1", days: float = 3, **values) -> None:
    session.add(
        WatchedTitle(
            user_id=person,
            section_key=section,
            rating_key=1000 + tmdb_id,
            tmdb_id=tmdb_id,
            media_type="movie",
            viewed_at=NOW - timedelta(days=days),
            **values,
        )
    )


def test_what_the_database_holds_is_read(session, tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    # Film 1 is in two libraries.
    table.replace_section("1", "sig", films(range(1, 5)))
    table.replace_section("2", "sig", [title(1)])
    table.save_ratings([(1001, 1, TitleScores(imdb=8.4))])
    on, off, gone = (
        _person(session, 1, enabled=True),
        _person(session, 2, enabled=False),
        _person(session, 3, enabled=True, removed_at=NOW),
    )
    paused = _person(session, 4, enabled=True, prefs={"paused": True})
    child = _person(session, 5, enabled=True, restricted=True, restriction_profile="little_kid")
    _saw(session, on, 1, days=9)
    _saw(session, on, 1, section="2", days=2, watch_count=3)
    # Copied from another account: the real date counts.
    _saw(session, on, 2, days=1, source_viewed_at=NOW - timedelta(days=300))
    _saw(session, on, 99)
    _saw(session, off, 3)
    for nobody in (gone, paused, child):
        _saw(session, nobody, 4)
    session.add_all(
        [
            WatchlistTitle(user_id=on, tmdb_id=3, media="movie"),
            WatchlistTitle(user_id=on, tmdb_id=1, media="movie"),
            WatchlistTitle(user_id=on, tmdb_id=4, media="movie", gone_at=NOW),
            WatchlistTitle(user_id=off, tmdb_id=4, media="movie"),
        ]
    )
    for account, minutes_in in ((1, 60), (1, 2), (2, 60), (4, 60), (5, 60)):
        session.add(
            WatchSession(
                plex_account_id=account,
                session_key="s",
                rating_key=1001,
                media_type="movie",
                started_at=NOW - timedelta(days=1),
                last_seen_at=NOW,
                max_offset_ms=minutes_in * 60_000,
                duration_ms=120 * 60_000,
            )
        )
    session.flush()

    read = read_server(session, table, NOW)

    assert len(read.titles) == 4 and read.titles[(MOVIE, 1)].imdb == 8.4
    assert read.people == {on}
    assert set(read.watched) == {on}
    assert {key: (w.at, w.plays) for key, w in read.watched[on].items()} == {
        (MOVIE, 1): (NOW - timedelta(days=2), 3),
        (MOVIE, 2): (NOW - timedelta(days=300), 1),
    }
    assert read.opened == {(MOVIE, 1), (MOVIE, 2)}
    assert read.saved == {on: {(MOVIE, 3)}}
    assert [(s.person, s.minutes, s.share) for s in read.sittings] == [(on, 120.0, 0.5)]

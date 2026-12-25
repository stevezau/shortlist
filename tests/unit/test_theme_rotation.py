"""Explore rotation (#138): each person's theme changes on a schedule, and a failure never empties a row."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from shortlist.engine.models import MediaType, RowLimits, UserProfile
from shortlist.engine.themes import ThemeSpec
from shortlist.engine.web_guidance import AiInstructions
from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    Event,
    PickRow,
    Run,
    Theme,
    ThemeHistory,
    User,
)
from shortlist.server.services import theme_rotation
from shortlist.server.services.theme_author import ThemeAuthorError, ThemeDraft, ThemeStats
from shortlist.server.services.theme_rotation import (
    NEXT_LEAD_DAYS,
    RotationOutcome,
    recent_theme_names,
    rotate_themes,
    target_lock,
    theme_guidance,
)
from tests.conftest import make_profile

NOW = datetime(2026, 10, 10, 3, 0, tzinfo=UTC)
NAIVE_NOW = NOW.replace(tzinfo=None)
LIBRARY_INDEX = {MediaType.MOVIE: {1: 11}}


class FakeAuthor:
    """Stands in for `author_theme`: records what it was asked, answers with a new theme each time."""

    def __init__(self, tokens: int = 50, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.tokens = tokens
        self.error = error
        self._n = itertools.count(1)

    def __call__(self, **kwargs) -> ThemeDraft:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        n = next(self._n)
        spec = ThemeSpec(
            slug=f"t{n}",
            name=f"Theme {n}",
            emoji=None,
            media=(MediaType.MOVIE,),
            tags=(),
            genres=("Thriller",),
            excluded_genres=(),
            collections=(),
            picks=(),
            rules=RowLimits(),
            min_votes=None,
        )
        return ThemeDraft(
            spec=spec,
            brief=kwargs["brief"],
            stats=ThemeStats(named=1, resolved=1, in_library=1, after_rules=1, unwatched_median=None),
            tokens=self.tokens,
            ai_reasons={},
        )


@pytest.fixture(autouse=True)
def _library_index(monkeypatch):
    monkeypatch.setattr(theme_rotation, "library_index", lambda plex, sessions, **kw: LIBRARY_INDEX)


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


def seed(sessions, *, people: int = 1, **row) -> tuple[int, list[int]]:
    """An enabled explore row on a starter theme, and ``people`` enabled users. Returns (row id, user ids)."""
    with sessions() as s:
        starter = Theme(slug="starter", name="Starter", media=["movie"], genres=["Drama"])
        s.add(starter)
        s.flush()
        fields = {
            "slug": "ai-row",
            "name": "AI row",
            "theme_id": starter.id,
            "theme_mode": "explore",
            "explore_brief": "cosy nights",
            "media": "movie",
            "library_keys": ["1"],
            "enabled": True,
            **row,
        }
        collection = Collection(**fields)
        users = [
            User(plex_account_id=i + 1, username=f"u{i}", slug=f"u{i}", enabled=True, user_type="shared")
            for i in range(people)
        ]
        s.add_all([collection, *users])
        s.commit()
        return collection.id, [u.id for u in users]


def add_history(sessions, collection_id, user_id, state, *, started: datetime, name="Old", theme=True, due=None):
    with sessions() as s:
        theme_id = None
        if theme:
            t = Theme(slug=f"h-{name}-{state}-{started.timestamp()}", name=name, media=["movie"], genres=["Drama"])
            s.add(t)
            s.flush()
            theme_id = t.id
        s.add(
            ThemeHistory(
                collection_id=collection_id,
                user_id=user_id,
                theme_id=theme_id,
                theme_name=name,
                state=state,
                started_at=started,
                due_at=due,
            )
        )
        s.commit()


def profile_for(session, user_id: int) -> UserProfile:
    return make_profile(f"profile-{user_id}", account_id=user_id, slug=f"u{user_id}")


def rotate(sessions, author, now: datetime = NOW):
    return rotate_themes(
        sessions,
        now=now,
        secrets=object(),
        author=author,
        tools=lambda: theme_rotation.AuthoringTools(curator="curator", tmdb=_Tmdb(), plex="plex"),
        profile_for=profile_for,
    )


class _Tmdb:
    def search_keywords(self, query, limit=10):
        return []


def history_of(sessions, collection_id, user_id) -> list[tuple[str, str]]:
    with sessions() as s:
        rows = s.scalars(
            select(ThemeHistory)
            .where(ThemeHistory.collection_id == collection_id, ThemeHistory.user_id == user_id)
            .order_by(ThemeHistory.id)
        )
        return [(r.state, r.theme_name) for r in rows]


def events(sessions, level: str | None = None) -> list[Event]:
    with sessions() as s:
        query = select(Event).where(Event.scope == "theme.rotate")
        if level:
            query = query.where(Event.level == level)
        return list(s.scalars(query))


class TestRotate:
    def test_a_person_with_no_current_gets_one(self, sessions):
        row_id, (uid,) = seed(sessions)
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert outcomes == [RotationOutcome(row_id, uid, "authored_current")]
        assert history_of(sessions, row_id, uid) == [("current", "Theme 1")]
        with sessions() as s:
            row = s.get(Collection, row_id)
            current = s.scalars(select(ThemeHistory)).one()
            assert row.theme_id != current.theme_id
            assert current.started_at == NAIVE_NOW
            assert current.due_at == NAIVE_NOW + timedelta(days=7)

    def test_a_current_theme_with_days_to_run_is_kept(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=3))
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["kept"]
        assert author.calls == []

    def test_the_next_theme_is_authored_in_the_last_day(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7, prompt={"mode": "own", "text": "Be bold"})
        started = NAIVE_NOW - timedelta(days=7 - NEXT_LEAD_DAYS)
        add_history(sessions, row_id, uid, "current", started=started, name="Cosy")
        add_history(sessions, row_id, uid, "past", started=started - timedelta(days=7), name="Bleak")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["authored_next"]
        call = author.calls[0]
        assert "cosy nights" in call["brief"]
        assert "Avoid these recent theme names: Cosy, Bleak." in call["brief"]
        assert call["profile"].username == f"profile-{uid}"
        assert call["guidance"] == theme_guidance(AiInstructions(mode="own", text="Be bold")) == "Be bold"
        assert call["media"] == (MediaType.MOVIE,)
        assert call["library_index"] == LIBRARY_INDEX
        assert call["curator"] == "curator"
        assert history_of(sessions, row_id, uid)[-1] == ("next", "Theme 1")
        with sessions() as s:
            nxt = s.scalars(select(ThemeHistory).where(ThemeHistory.state == "next")).one()
            assert nxt.due_at == started + timedelta(days=7)

    def test_an_existing_next_is_not_authored_again(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        started = NAIVE_NOW - timedelta(days=6, hours=2)
        add_history(sessions, row_id, uid, "current", started=started)
        add_history(sessions, row_id, uid, "next", started=started, name="Queued")
        author = FakeAuthor()

        assert [o.action for o in rotate(sessions, author)] == ["kept"]
        assert author.calls == []

    def test_a_due_current_is_replaced_by_its_next(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        started = NAIVE_NOW - timedelta(days=7)
        add_history(sessions, row_id, uid, "current", started=started, name="Cosy")
        add_history(sessions, row_id, uid, "next", started=started, name="Queued")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["promoted"]
        assert author.calls == []
        assert history_of(sessions, row_id, uid) == [("past", "Cosy"), ("current", "Queued")]
        with sessions() as s:
            promoted = s.scalars(select(ThemeHistory).where(ThemeHistory.state == "current")).one()
            assert promoted.started_at == NAIVE_NOW

    def test_a_due_current_with_no_next_authors_a_current_not_a_gap(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=9), name="Cosy")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["authored_current"]
        assert history_of(sessions, row_id, uid) == [("past", "Cosy"), ("current", "Theme 1")]

    def test_a_deleted_current_theme_is_authored_again(self, sessions):
        row_id, (uid,) = seed(sessions)
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=1), theme=False, name="Gone")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["authored_current"]
        assert history_of(sessions, row_id, uid) == [("past", "Gone"), ("current", "Theme 1")]

    def test_a_deleted_next_theme_is_replaced(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        started = NAIVE_NOW - timedelta(days=7)
        add_history(sessions, row_id, uid, "current", started=started, name="Cosy")
        add_history(sessions, row_id, uid, "next", started=started, theme=False, name="Gone")

        outcomes = rotate(sessions, FakeAuthor())

        assert [o.action for o in outcomes] == ["authored_current"]
        assert ("next", "Gone") not in history_of(sessions, row_id, uid)

    def test_failed_write_keeps_current_theme(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=8), name="Cosy")
        author = FakeAuthor(error=ThemeAuthorError("The AI's answer was not a theme Shortlist could read."))

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["failed"]
        assert history_of(sessions, row_id, uid) == [("current", "Cosy")]
        with sessions() as s:
            assert s.scalars(select(Theme.slug).where(Theme.slug.like("theme-%"))).all() == []
        assert len(events(sessions, "error")) == 1

    def test_an_unexpected_failure_logs_only_its_class(self, sessions):
        seed(sessions)

        rotate(sessions, FakeAuthor(error=RuntimeError("sk-secret-key leaked")))

        [event] = events(sessions, "error")
        assert event.message["detail"] == "RuntimeError"

    def test_a_paused_row_is_not_authored_for(self, sessions):
        row_id, (uid,) = seed(sessions, ai_paused=True)
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["skipped_paused"]
        assert author.calls == []
        assert history_of(sessions, row_id, uid) == []
        assert len(events(sessions)) == 1

    def test_a_paused_row_still_promotes_a_theme_already_queued(self, sessions):
        row_id, (uid,) = seed(sessions, ai_paused=True, theme_days=7)
        started = NAIVE_NOW - timedelta(days=7)
        add_history(sessions, row_id, uid, "current", started=started, name="Cosy")
        add_history(sessions, row_id, uid, "next", started=started, name="Queued")

        assert [o.action for o in rotate(sessions, FakeAuthor())] == ["promoted"]

    def test_tokens_are_charged_to_the_row(self, sessions):
        row_id, _ = seed(sessions)

        rotate(sessions, FakeAuthor(tokens=75))

        with sessions() as s:
            assert s.get(Collection, row_id).ai_tokens == 75

    def test_two_people_rotate_independently(self, sessions):
        row_id, (a, b) = seed(sessions, people=2, theme_days=7)
        started = NAIVE_NOW - timedelta(days=7)
        for uid in (a, b):
            add_history(sessions, row_id, uid, "current", started=started, name=f"Cosy{uid}")
        add_history(sessions, row_id, a, "next", started=started, name="QueuedA")
        outcomes = rotate(sessions, FakeAuthor())

        by_user = {o.user_id: o.action for o in outcomes}
        assert by_user == {a: "promoted", b: "authored_current"}
        assert history_of(sessions, row_id, a) == [("past", f"Cosy{a}"), ("current", "QueuedA")]
        assert history_of(sessions, row_id, b) == [("past", f"Cosy{b}"), ("current", "Theme 1")]

    def test_theme_days_none_behaves_as_seven(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=None)
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=5))

        assert [o.action for o in rotate(sessions, FakeAuthor())] == ["kept"]

    @pytest.mark.parametrize(
        "row",
        [{"theme_mode": "fixed"}, {"theme_id": None}, {"enabled": False}, {"audience": "subset"}, {"build": "shared"}],
        ids=["fixed", "not-an-ai-row", "disabled", "empty-subset", "shared"],
    )
    def test_rows_that_do_not_rotate_are_never_touched(self, sessions, row):
        _, _ = seed(sessions, **row)
        author = FakeAuthor()

        assert rotate(sessions, author) == []
        assert author.calls == []

    @pytest.mark.parametrize(
        "gone",
        [{"enabled": False}, {"departed_at": NAIVE_NOW}, {"removed_at": NAIVE_NOW}],
        ids=["switched-off", "departed", "removed"],
    )
    def test_nobody_pays_for_a_theme_for_someone_who_has_left(self, sessions, gone):
        _, (a, b) = seed(sessions, people=2)
        with sessions() as s:
            for field, value in gone.items():
                setattr(s.get(User, a), field, value)
            s.commit()
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.user_id for o in outcomes] == [b]
        assert len(author.calls) == 1

    def test_a_shared_row_is_not_topped_up_per_person(self, sessions):
        per_person, _ = seed(sessions)
        assert theme_rotation.top_up_rows(sessions) == [per_person]
        with sessions() as s:
            s.get(Collection, per_person).build = "shared"
            s.commit()

        assert theme_rotation.top_up_rows(sessions) == []

    def test_a_subset_row_rotates_only_its_audience(self, sessions):
        row_id, (_, b) = seed(sessions, people=2, audience="subset")
        with sessions() as s:
            s.add(CollectionAudience(collection_id=row_id, user_id=b))
            s.commit()

        outcomes = rotate(sessions, FakeAuthor())

        assert [o.user_id for o in outcomes] == [b]


class TestTheRowAsksForItsOwnKinds:
    def test_a_films_only_base_theme_does_not_narrow_what_the_ai_is_asked_for(self, sessions):
        seed(sessions, media="both")
        author = FakeAuthor()

        rotate(sessions, author)

        assert author.calls[0]["media"] == (MediaType.MOVIE, MediaType.SHOW)


class TestQueuedNext:
    def test_a_queued_next_with_no_current_becomes_current_without_the_ai(self, sessions):
        row_id, (uid,) = seed(sessions)
        add_history(sessions, row_id, uid, "next", started=NAIVE_NOW - timedelta(days=1), name="Queued")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [o.action for o in outcomes] == ["promoted"]
        assert author.calls == []
        assert history_of(sessions, row_id, uid) == [("current", "Queued")]

    def test_queueing_replaces_any_existing_next_and_starts_when_the_current_ends(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        started = NAIVE_NOW - timedelta(days=2)
        add_history(sessions, row_id, uid, "current", started=started, name="Cosy")
        add_history(sessions, row_id, uid, "next", started=started, name="Old queue")

        with sessions() as s:
            theme = Theme(slug="fresh", name="Fresh", media=["movie"], genres=["Drama"])
            s.add(theme)
            s.flush()
            theme_rotation.queue_next(s, s.get(Collection, row_id), uid, theme, NOW)
            s.commit()

        assert history_of(sessions, row_id, uid) == [("current", "Cosy"), ("next", "Fresh")]
        with sessions() as s:
            queued = s.scalars(select(ThemeHistory).where(ThemeHistory.state == "next")).one()
            assert queued.due_at == started + timedelta(days=7)


class TestUnavailable:
    def test_no_provider_fails_each_target_that_needed_a_theme_and_changes_nothing(self, sessions):
        row_id, (needy, kept) = seed(sessions, people=2, theme_days=7)
        add_history(sessions, row_id, kept, "current", started=NAIVE_NOW - timedelta(days=1), name="Cosy")
        author = FakeAuthor()

        outcomes = rotate_themes(
            sessions,
            now=NOW,
            secrets=object(),
            author=author,
            tools=lambda: theme_rotation.AuthoringTools(
                unavailable="Choosing new themes needs an AI provider. Add one in Settings."
            ),
            profile_for=profile_for,
        )

        assert {o.user_id: o.action for o in outcomes} == {needy: "failed", kept: "kept"}
        assert author.calls == []
        assert history_of(sessions, row_id, needy) == []
        [event] = events(sessions, "error")
        assert event.message["detail"].startswith("Choosing new themes needs an AI provider")


class TestPromoteNext:
    def test_promotes_one_person_and_leaves_the_other_alone(self, sessions):
        row_id, (a, b) = seed(sessions, people=2, theme_days=3)
        started = NAIVE_NOW - timedelta(days=3)
        for uid in (a, b):
            add_history(sessions, row_id, uid, "current", started=started, name=f"Cosy{uid}")
            add_history(sessions, row_id, uid, "next", started=started, name=f"Queued{uid}")
        before_b = history_of(sessions, row_id, b)

        with sessions() as s:
            theme_rotation.promote_next(s, row_id, a, NOW)
            s.commit()

        assert history_of(sessions, row_id, b) == before_b
        assert history_of(sessions, row_id, a) == [("past", f"Cosy{a}"), ("current", f"Queued{a}")]
        with sessions() as s:
            promoted = s.scalars(
                select(ThemeHistory).where(ThemeHistory.user_id == a, ThemeHistory.state == "current")
            ).one()
            assert (promoted.started_at, promoted.due_at) == (NAIVE_NOW, NAIVE_NOW + timedelta(days=3))


class TestHelpers:
    def test_recent_names_are_newest_first_and_capped_at_six(self, sessions):
        row_id, (uid,) = seed(sessions)
        for day in range(8):
            add_history(sessions, row_id, uid, "past", started=NAIVE_NOW - timedelta(days=20 - day), name=f"T{day}")

        with sessions() as s:
            assert recent_theme_names(s, row_id, uid) == ["T7", "T6", "T5", "T4", "T3", "T2"]

    @pytest.mark.parametrize(
        ("instructions", "expected_start"),
        [(None, ""), (AiInstructions(mode="default"), ""), (AiInstructions(mode="own", text="Mine"), "Mine")],
    )
    def test_guidance_for_default_and_own(self, instructions, expected_start):
        assert theme_guidance(instructions) == expected_start

    def test_add_guidance_follows_the_default_wording(self):
        from shortlist.server.services.theme_author import BUILD_SYSTEM_GUIDANCE

        assert theme_guidance(AiInstructions(mode="add", text="More")) == f"{BUILD_SYSTEM_GUIDANCE.strip()} More"


class TestConcurrentPasses:
    def test_two_overlapping_passes_leave_one_current_and_one_ai_call(self, sessions):
        import threading

        row_id, (uid,) = seed(sessions)
        author = FakeAuthor()
        second: list = []
        inner = author.__call__
        second_pass_running = threading.Event()

        def run_second_pass() -> None:
            second_pass_running.set()
            second.append(rotate(sessions, author))

        def overlapping(**kwargs):
            # The second pass starts after this AI call began and before the first commits. The first pass
            # holds the (row, person) lock for the whole call, so wherever the second one is when this
            # returns, it can only get the lock after the commit: no sleep needed to order them.
            assert target_lock(row_id, uid).locked()
            t = threading.Thread(target=run_second_pass)
            t.start()
            assert second_pass_running.wait(10)
            overlapping.thread = t
            return inner(**kwargs)

        first = rotate(sessions, overlapping)
        overlapping.thread.join(10)

        assert [o.action for o in first] == ["authored_current"]
        assert [o.action for o in second[0]] == ["kept"]
        assert len(author.calls) == 1
        assert history_of(sessions, row_id, uid) == [("current", "Theme 1")]

    def test_every_stale_current_row_is_retired_not_just_the_newest(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        for days in (20, 12):
            add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=days), name=f"Dup{days}")

        rotate(sessions, FakeAuthor())

        states = sorted(state for state, _ in history_of(sessions, row_id, uid))
        assert states == ["current", "past", "past"]

    def test_promoting_retires_every_current_row(self, sessions):
        row_id, (uid,) = seed(sessions)
        for days in (20, 12):
            add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=days), name=f"Dup{days}")
        add_history(sessions, row_id, uid, "next", started=NAIVE_NOW, name="Queued")

        with sessions() as s:
            theme_rotation.promote_next(s, row_id, uid, NOW)
            s.commit()

        assert sorted(state for state, _ in history_of(sessions, row_id, uid)) == ["current", "past", "past"]


class TestSpendSurvivesAFailedSave:
    def test_tokens_are_charged_when_the_save_fails_after_the_ai_call(self, sessions):
        # A REAL clash (#121 class): the explore row is titled "{theme}", and a sibling per-person row in the same
        # library is already called what the AI names the theme.
        row_id, (uid,) = seed(sessions, name_template="{theme}", build="per_person")
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=9), name="Cosy")
        with sessions() as s:
            s.add(
                Collection(
                    slug="sibling", name="Theme 1", media="movie", library_keys=["1"], enabled=True, build="per_person"
                )
            )
            s.commit()

        outcomes = rotate(sessions, FakeAuthor(tokens=60))

        assert [o.action for o in outcomes] == ["failed"]
        assert history_of(sessions, row_id, uid) == [("current", "Cosy")]
        with sessions() as s:
            assert s.get(Collection, row_id).ai_tokens == 60
            assert s.query(Theme).filter(Theme.name == "Theme 1").count() == 0
        [event] = events(sessions, "error")
        assert "Theme 1" in event.message["detail"] and "sibling" in event.message["detail"]
        assert event.message["clash"] == "Theme 1"

    def test_a_clashing_theme_name_is_kept_out_of_the_next_try(self, sessions):
        seed(sessions, name_template="{theme}", build="per_person")
        with sessions() as s:
            s.add(
                Collection(
                    slug="sibling", name="Theme 1", media="movie", library_keys=["1"], enabled=True, build="per_person"
                )
            )
            s.commit()
        first = FakeAuthor()
        rotate(sessions, first)
        second = FakeAuthor()
        second._n = itertools.count(2)  # a stand-in AI that heeds the avoid line

        outcomes = rotate(sessions, second)

        assert [o.action for o in outcomes] == ["authored_current"]
        assert "Theme 1" in second.calls[0]["brief"].split("Avoid these recent theme names:")[1]

    def test_a_row_in_another_library_does_not_clash(self, sessions):
        seed(sessions, name_template="{theme}", build="per_person")
        with sessions() as s:
            s.add(
                Collection(
                    slug="sibling", name="Theme 1", media="show", library_keys=["2"], enabled=True, build="per_person"
                )
            )
            s.commit()

        outcomes = rotate(sessions, FakeAuthor())

        assert [o.action for o in outcomes] == ["authored_current"]

    def test_another_ai_rows_current_theme_is_in_the_brief(self, sessions):
        _, (uid,) = seed(sessions, name_template="{theme}", build="per_person")
        with sessions() as s:
            other = Collection(
                slug="other-ai",
                name="Other",
                media="movie",
                library_keys=["1"],
                enabled=True,
                build="per_person",
                theme_mode="explore",
                theme_id=s.query(Theme).one().id,
            )
            s.add(other)
            s.commit()
            other_id = other.id
        add_history(sessions, other_id, uid, "current", started=NAIVE_NOW - timedelta(days=1), name="Noir Nights")
        author = FakeAuthor()

        rotate(sessions, author)

        assert "Noir Nights" in author.calls[0]["brief"]

    def test_a_row_paused_during_the_ai_call_still_charges_its_tokens(self, sessions):
        row_id, (uid,) = seed(sessions)
        write = FakeAuthor(tokens=45)

        def pause_then_answer(**kwargs):
            draft = write(**kwargs)
            with sessions() as s:
                s.get(Collection, row_id).ai_paused = True
                s.commit()
            return draft

        outcomes = rotate(sessions, pause_then_answer)

        assert [o.action for o in outcomes] == ["skipped_paused"]
        assert history_of(sessions, row_id, uid) == []
        with sessions() as s:
            assert s.get(Collection, row_id).ai_tokens == 45

    def test_an_unusable_theme_is_refused_like_the_themes_api_does(self, sessions, monkeypatch):
        row_id, (uid,) = seed(sessions)
        author = FakeAuthor(tokens=30)
        good = author.__call__

        def backwards_years(**kw):
            draft = good(**kw)
            spec = draft.spec
            from dataclasses import replace

            return replace(draft, spec=replace(spec, rules=RowLimits(min_year=2020, max_year=1990)))

        outcomes = rotate(sessions, backwards_years)

        assert [o.action for o in outcomes] == ["failed"]
        assert history_of(sessions, row_id, uid) == []
        with sessions() as s:
            assert s.get(Collection, row_id).ai_tokens == 30


class _Tools:
    """Counts how often authoring tools are built; any call is a connection a quiet night must not make."""

    def __init__(self) -> None:
        self.built = 0

    def __call__(self) -> theme_rotation.AuthoringTools:
        self.built += 1
        return theme_rotation.AuthoringTools(curator="curator", tmdb=_Tmdb(), plex="plex")


class TestToolsAreBuiltOnlyWhenNeeded:
    def _rotate(self, sessions, tools, author):
        return rotate_themes(sessions, now=NOW, secrets=object(), author=author, tools=tools, profile_for=profile_for)

    def test_the_job_builds_nothing_when_no_row_explores(self, sessions):
        from types import SimpleNamespace

        from shortlist.server.services import jobs

        calls: list[str] = []

        class RunService:
            def build_tmdb_only(self):
                calls.append("tmdb")

            def build_plex_reader(self):
                calls.append("plex")
                raise ConnectionError("PMS unreachable")

        state = SimpleNamespace(sessions=sessions, secrets=None, run_service=RunService())

        result = jobs._HANDLERS["themes.rotate"](state, {})

        assert result == {"targets": 0, "detail": "No theme needed changing"}
        assert calls == []

    def test_a_pass_that_only_keeps_or_promotes_never_builds_the_tools(self, sessions):
        row_id, (ann, bob) = seed(sessions, people=2, theme_days=7)
        add_history(sessions, row_id, ann, "current", started=NAIVE_NOW - timedelta(days=2), name="Cosy")
        started = NAIVE_NOW - timedelta(days=8)
        add_history(sessions, row_id, bob, "current", started=started, name="Old")
        add_history(sessions, row_id, bob, "next", started=started, name="Queued")
        tools = _Tools()

        outcomes = self._rotate(sessions, tools, FakeAuthor())

        assert sorted(o.action for o in outcomes) == ["kept", "promoted"]
        assert tools.built == 0

    def test_two_people_needing_themes_build_the_tools_once(self, sessions):
        seed(sessions, people=2)
        tools = _Tools()

        outcomes = self._rotate(sessions, tools, FakeAuthor())

        assert [o.action for o in outcomes] == ["authored_current", "authored_current"]
        assert tools.built == 1

    def test_a_paused_row_never_builds_the_tools(self, sessions):
        seed(sessions, ai_paused=True)
        tools = _Tools()

        outcomes = self._rotate(sessions, tools, FakeAuthor())

        assert [o.action for o in outcomes] == ["skipped_paused"]
        assert tools.built == 0


class TestDueIsJudgedOnTheDay:
    def _promoted(self, sessions, started: datetime, now: datetime = NOW) -> str:
        row_id, (uid,) = seed(sessions, theme_days=7)
        add_history(sessions, row_id, uid, "current", started=started, name="Week1")
        add_history(sessions, row_id, uid, "next", started=started, name="Week2")
        return rotate(sessions, FakeAuthor(), now)[0].action

    def test_yesterdays_pass_starting_a_moment_later_still_promotes_on_day_seven(self, sessions):
        started = NAIVE_NOW - timedelta(days=7) + timedelta(seconds=0.4)

        assert self._promoted(sessions, started) == "promoted"

    def test_six_days_in_keeps_the_theme(self, sessions):
        started = NAIVE_NOW - timedelta(days=6) + timedelta(seconds=0.4)

        assert self._promoted(sessions, started) == "kept"

    def test_a_pass_an_hour_short_of_seven_days_across_a_clock_change_still_promotes(self, sessions):
        started = NAIVE_NOW - timedelta(days=7) + timedelta(hours=1)

        assert self._promoted(sessions, started) == "promoted"

    def test_the_next_theme_is_authored_on_the_lead_day_even_if_the_last_pass_ran_later(self, sessions):
        row_id, (uid,) = seed(sessions, theme_days=7)
        add_history(
            sessions,
            row_id,
            uid,
            "current",
            started=NAIVE_NOW - timedelta(days=7 - NEXT_LEAD_DAYS) + timedelta(seconds=0.4),
            name="Week1",
        )

        assert rotate(sessions, FakeAuthor())[0].action == "authored_next"


class TestWhoRotates:
    def test_a_person_who_muted_the_row_is_not_given_a_theme(self, sessions):
        from shortlist.server.db.models import CollectionUserOverride

        row_id, (ann, bob) = seed(sessions, people=2)
        with sessions() as s:
            s.add(CollectionUserOverride(collection_id=row_id, user_id=bob, muted=True))
            s.commit()
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert [(o.user_id, o.action) for o in outcomes] == [(ann, "authored_current")]
        assert len(author.calls) == 1

    def test_a_row_switched_off_mid_pass_is_left_alone(self, sessions):
        row_id, (_, bob) = seed(sessions, people=2)

        def switch_off_after_first(**kwargs):
            draft = first(**kwargs)
            with sessions() as s:
                s.get(Collection, row_id).theme_mode = "fixed"
                s.commit()
            return draft

        first = FakeAuthor()

        outcomes = rotate(sessions, switch_off_after_first)

        assert [o.action for o in outcomes] == ["authored_current", "kept"]
        assert history_of(sessions, row_id, bob) == []


class TestQueuedThemesAndPromotionClashes:
    def test_a_queued_next_that_now_clashes_is_discarded_and_replaced_by_the_next_pass(self, sessions):
        row_id, (uid,) = seed(sessions, name_template="{theme}", build="per_person", theme_days=7)
        started = NAIVE_NOW - timedelta(days=8)
        add_history(sessions, row_id, uid, "current", started=started, name="Old")
        add_history(sessions, row_id, uid, "next", started=started, name="Taken")
        with sessions() as s:
            s.add(
                Collection(
                    slug="sib", name="Taken", media="movie", library_keys=["1"], enabled=True, build="per_person"
                )
            )
            s.commit()

        first = rotate(sessions, FakeAuthor())

        assert [o.action for o in first] == ["failed"]
        assert history_of(sessions, row_id, uid) == [("current", "Old")]
        [event] = events(sessions, "error")
        assert event.message["action"] == "discarded" and event.message["clash"] == "Taken"
        author = FakeAuthor()
        author._n = itertools.count(2)

        second = rotate(sessions, author)

        assert [o.action for o in second] == ["authored_current"]
        assert "Taken" in author.calls[0]["brief"]

    def test_two_explore_rows_cannot_queue_one_theme_name_for_one_person(self, sessions):
        row_id, (uid,) = seed(sessions, name_template="{theme}", build="per_person")
        with sessions() as s:
            other = Collection(
                slug="other-ai",
                name="Other",
                name_template="{theme}",
                media="movie",
                library_keys=["1"],
                enabled=True,
                build="per_person",
                theme_mode="explore",
                theme_id=s.query(Theme).one().id,
            )
            s.add(other)
            s.commit()
            other_id = other.id
        add_history(sessions, other_id, uid, "next", started=NAIVE_NOW, name="Theme 1")
        author = FakeAuthor()

        outcomes = rotate(sessions, author)

        assert "failed" in [o.action for o in outcomes]
        assert history_of(sessions, row_id, uid) == []
        assert "Theme 1" in events(sessions, "error")[0].message["clash"]


class TestFallbackNamesCountInRotation:
    def test_a_theme_named_like_a_siblings_fallback_name_keeps_the_current_theme(self, sessions):
        row_id, (uid,) = seed(sessions, name_template="{theme}", build="per_person")
        add_history(sessions, row_id, uid, "current", started=NAIVE_NOW - timedelta(days=9), name="Cosy")
        with sessions() as s:
            s.add(
                Collection(
                    slug="sib",
                    name="Plain",
                    fallback_name="Theme 1",
                    media="movie",
                    library_keys=["1"],
                    enabled=True,
                    build="per_person",
                )
            )
            s.commit()

        outcomes = rotate(sessions, FakeAuthor())

        assert [o.action for o in outcomes] == ["failed"]
        assert history_of(sessions, row_id, uid) == [("current", "Cosy")]
        assert events(sessions, "error")[0].message["clash"] == "Theme 1"


class TestDryRun:
    def test_a_dry_run_reports_who_is_due_and_calls_and_changes_nothing(self, sessions):
        row_id, (ann, bob) = seed(sessions, people=2, theme_days=7)
        started = NAIVE_NOW - timedelta(days=8)
        add_history(sessions, row_id, bob, "current", started=started, name="Old")
        add_history(sessions, row_id, bob, "next", started=started, name="Queued")
        author, tools = FakeAuthor(), _Tools()

        outcomes = rotate_themes(
            sessions,
            now=NOW,
            secrets=object(),
            author=author,
            tools=tools,
            profile_for=profile_for,
            dry_run=True,
        )

        assert sorted((o.user_id, o.action) for o in outcomes) == [(ann, "authored_current"), (bob, "promoted")]
        assert (author.calls, tools.built) == ([], 0)
        assert history_of(sessions, row_id, ann) == []
        assert history_of(sessions, row_id, bob) == [("current", "Old"), ("next", "Queued")]
        assert events(sessions) == []


class _DeadProvider(FakeAuthor):
    """An AI that never replies: every call raises the unanswered error `author_theme` raises for a timeout."""

    def __init__(self) -> None:
        super().__init__(error=ThemeAuthorError("The AI provider didn't respond."))


def _refused_after_a_reply(tokens: int) -> ThemeAuthorError:
    error = ThemeAuthorError("The AI's answer was not a theme Shortlist could read.")
    error.tokens, error.answered = tokens, True
    return error


class TestAProviderThatStopsAnsweringIsNotAskedAgain:
    def test_the_pass_stops_calling_after_five_unanswered_calls_in_a_row(self, sessions):
        seed(sessions, people=8)
        author = _DeadProvider()

        outcomes = rotate(sessions, author)

        assert len(author.calls) == 5
        assert [o.action for o in outcomes] == ["failed"] * 5 + ["kept"] * 3
        waiting = [e for e in events(sessions, "info") if e.message["action"] == "kept"]
        assert len(waiting) == 3
        assert "isn't answering" in waiting[0].message["detail"]

    def test_an_answer_that_cannot_be_used_does_not_count(self, sessions):
        seed(sessions, people=8)
        author = FakeAuthor(error=_refused_after_a_reply(tokens=5))

        rotate(sessions, author)

        assert len(author.calls) == 8

    def test_a_queued_theme_is_still_promoted_once_the_pass_has_stopped_asking(self, sessions):
        row_id, users = seed(sessions, people=6, theme_days=7)
        add_history(sessions, row_id, users[-1], "current", started=NAIVE_NOW - timedelta(days=8), name="Cosy")
        add_history(sessions, row_id, users[-1], "next", started=NAIVE_NOW, name="Heists")

        outcomes = rotate(sessions, _DeadProvider())

        assert outcomes[-1].action == "promoted"

    def test_the_top_up_pass_stops_calling_too(self, sessions):
        row_id, users = seed(sessions, people=7)
        author = _DeadProvider()
        for i, user_id in enumerate(users):
            add_history(sessions, row_id, user_id, "current", started=NAIVE_NOW - timedelta(days=1), name=f"C{i}")
        with sessions() as s:
            run = Run(trigger="schedule", status="ok", dry_run=False, started_at=datetime.now(UTC))
            s.add(run)
            s.flush()
            for user_id in users:
                s.add(
                    PickRow(
                        run_id=run.id,
                        user_id=user_id,
                        tmdb_id=500,
                        media_type="movie",
                        rating_key=500,
                        rank=0,
                        collection_slug="ai-row",
                    )
                )
            s.commit()

        done = theme_rotation.top_up_themes(
            sessions,
            now=NOW,
            secrets=object(),
            author=author,
            tools=lambda: theme_rotation.AuthoringTools(curator="curator", tmdb=_Tmdb(), plex="plex"),
        )

        assert done == 0
        assert len(author.calls) == 5
        with sessions() as s:
            assert s.scalars(select(Theme.id).where(Theme.topped_up_at.is_not(None))).all() == []


class TestAPaidReplyThatCannotBeUsedIsCharged:
    def test_rotation_charges_the_row_and_records_the_tokens(self, sessions):
        row_id, _ = seed(sessions)

        rotate(sessions, FakeAuthor(error=_refused_after_a_reply(tokens=40)))

        with sessions() as s:
            assert s.get(Collection, row_id).ai_tokens == 40
        [event] = events(sessions, "error")
        assert event.message["tokens"] == 40


class TestARefusedNameSurvivesABusyNight:
    def test_later_failures_for_other_people_do_not_hide_this_persons_clash(self, sessions):
        row_id, (uid,) = seed(sessions)
        with sessions() as s:
            message = {"collection_id": row_id, "user_id": uid, "clash": "Refused Name"}
            s.add(Event(scope="theme.rotate", level="error", message=message))
            s.add_all(
                Event(scope="theme.rotate", level="error", message={"collection_id": row_id, "user_id": uid + 1 + i})
                for i in range(60)
            )
            s.commit()
            brief = theme_rotation.explore_brief_for(s, s.get(Collection, row_id), uid)

        assert "Refused Name" in brief

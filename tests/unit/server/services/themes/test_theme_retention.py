"""Which AI themes are dropped once nobody is on them any more: by the prune job, and with their row or person."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from shortlist.server.api.users import _erase_person
from shortlist.server.db.models import Collection, Theme, ThemeHistory, User
from shortlist.server.services import jobs
from shortlist.server.services.rows.mutations import delete_row_in_session
from shortlist.server.services.themes.theme_store import THEMES_REMEMBERED

_EPOCH = datetime(2026, 1, 1)


def _theme(session, slug: str, *, origin: str = "ai") -> Theme:
    theme = Theme(slug=slug, name=slug, origin=origin)
    session.add(theme)
    session.flush()
    return theme


def _used(session, theme: Theme, row: Collection, user: User, *, day: int, state: str = "past") -> None:
    session.add(
        ThemeHistory(
            collection_id=row.id,
            user_id=user.id,
            theme_id=theme.id,
            theme_name=theme.name,
            state=state,
            started_at=_EPOCH + timedelta(days=day),
        )
    )


def _world(session) -> tuple[Collection, Collection, User, User]:
    rows = [Collection(slug=slug, name=slug) for slug in ("night", "morning")]
    people = [User(plex_account_id=i, username=name, slug=name) for i, name in enumerate(("avery", "blair"), 1)]
    session.add_all(rows + people)
    session.flush()
    return (*rows, *people)


def _left(session) -> set[str]:
    return {slug for (slug,) in session.query(Theme.slug)}


def test_the_prune_job_drops_only_rotated_themes_older_than_the_ones_the_app_reads(app_sessions):
    with app_sessions() as session:
        night, _morning, avery, blair = _world(session)
        old = [_theme(session, f"old-{n}") for n in range(2)]
        recent = [_theme(session, f"recent-{n}") for n in range(THEMES_REMEMBERED)]
        for day, theme in enumerate(old + recent):
            _used(session, theme, night, avery, day=day)
        on_now, up_next = _theme(session, "on-now"), _theme(session, "up-next")
        _used(session, on_now, night, avery, day=-3, state="current")
        _used(session, up_next, night, avery, day=-2, state="next")
        # Old for avery, but blair was on it last: still one of the newest blair's page shows.
        shared = _theme(session, "shared")
        _used(session, shared, night, avery, day=-4)
        _used(session, shared, night, blair, day=100)
        base, mine = _theme(session, "base"), _theme(session, "hand-built", origin="manual")
        night.theme_id = base.id
        _used(session, base, night, avery, day=-5)
        _used(session, mine, night, avery, day=-6)
        _theme(session, "saved-draft")
        session.commit()

    result = jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), {})

    assert result["themes"] == 2
    with app_sessions() as session:
        assert _left(session) == {t.slug for t in recent} | {
            "on-now",
            "up-next",
            "shared",
            "base",
            "hand-built",
            "saved-draft",
        }
        names = {name for (name,) in session.query(ThemeHistory.theme_name)}
        assert not names & {"old-0", "old-1"}, "a theme goes with its history"


def test_deleting_a_row_drops_the_themes_only_it_used(app_sessions):
    with app_sessions() as session:
        night, morning, avery, _blair = _world(session)
        _used(session, _theme(session, "only-night"), night, avery, day=1, state="current")
        both = _theme(session, "both-rows")
        _used(session, both, night, avery, day=2)
        _used(session, both, morning, avery, day=3)
        base = _theme(session, "base")
        night.theme_id = base.id
        _used(session, base, night, avery, day=4)
        _used(session, _theme(session, "hand-built", origin="manual"), night, avery, day=5)
        session.commit()
        row_id = night.id

        delete_row_in_session(session, row_id)
        session.commit()

        assert _left(session) == {"both-rows", "base", "hand-built"}


def test_removing_a_person_drops_the_themes_written_for_them_alone(app_sessions):
    with app_sessions() as session:
        night, _morning, avery, blair = _world(session)
        _used(session, _theme(session, "averys"), night, avery, day=1, state="current")
        shared = _theme(session, "shared")
        _used(session, shared, night, avery, day=2)
        _used(session, shared, night, blair, day=3)
        session.commit()

        _erase_person(session, avery)
        session.commit()

        assert _left(session) == {"shared"}

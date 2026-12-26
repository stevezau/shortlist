"""Rewriting the listed request cards when the owner changes their language."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.tmdb import CardText
from shortlist.server.db.models import RequestCandidate
from shortlist.server.services import jobs
from shortlist.server.services.requests.card_text import rewrite_card_text
from shortlist.server.settings_store import SettingsStore
from tests.unit.engine.requests.requests_support import FakeTmdb

LONG_AGO = datetime(2025, 1, 2, tzinfo=UTC)


def _german(tmdb_id: int) -> CardText:
    return CardText(f"Titel {tmdb_id}", f"Handlung {tmdb_id}", f"/de-{tmdb_id}.jpg")


def _english(tmdb_id: int) -> CardText:
    return CardText(f"Title {tmdb_id}", f"Plot {tmdb_id}", f"/en-{tmdb_id}.jpg")


@pytest.fixture
def listed(state):
    """One pending, one sent, one rejected and one hidden card, in English; the setting says German."""
    with state.sessions() as session:
        for tmdb_id, status in enumerate(("pending", "sent", "rejected", "sent"), start=1):
            text = _english(tmdb_id)
            session.add(
                RequestCandidate(
                    tmdb_id=tmdb_id,
                    media_type="movie",
                    title=text.title,
                    overview=text.overview,
                    poster_path=text.poster_path,
                    status=status,
                    hidden=tmdb_id == 4,
                    updated_at=LONG_AGO,
                )
            )
        SettingsStore(session, state.secrets).set("requests.display_language", "de-DE")
        session.commit()
    return state


def _with_tmdb(state, tmdb: FakeTmdb | None, *, running: bool = False):
    state.run_service = SimpleNamespace(build_tmdb_only=lambda: tmdb, is_running=lambda: running)
    return state


def _cards(state) -> dict[int, tuple[str, str, str]]:
    with state.sessions() as session:
        return {r.tmdb_id: (r.title, r.overview, r.poster_path) for r in session.query(RequestCandidate)}


def _as_tuple(text: CardText) -> tuple[str, str, str]:
    return (text.title, text.overview, text.poster_path)


def test_every_listed_card_is_rewritten_and_keeps_its_date(listed):
    tmdb = FakeTmdb(card_texts={i: _german(i) for i in range(1, 5)})

    assert rewrite_card_text(_with_tmdb(listed, tmdb)) == "3 card(s) rewritten"

    cards = _cards(listed)
    assert [cards[i] for i in (1, 2, 3)] == [_as_tuple(_german(i)) for i in (1, 2, 3)]
    assert cards[4] == _as_tuple(_english(4)), "a hidden card is left alone"
    assert {language for _, language in tmdb.card_text_calls} == {"de-DE"}
    with listed.sessions() as session:
        assert {r.updated_at for r in session.query(RequestCandidate)} == {LONG_AGO}


def test_going_back_to_english_restores_english(listed):
    rewrite_card_text(_with_tmdb(listed, FakeTmdb(card_texts={i: _german(i) for i in range(1, 5)})))
    with listed.sessions() as session:
        SettingsStore(session, listed.secrets).set("requests.display_language", "en-US")
        session.commit()

    rewrite_card_text(_with_tmdb(listed, FakeTmdb(card_texts={i: _english(i) for i in range(1, 5)})))

    assert _cards(listed) == {i: _as_tuple(_english(i)) for i in range(1, 5)}


def test_one_failed_title_still_writes_the_others_and_asks_for_a_retry(listed):
    tmdb = FakeTmdb(card_texts={i: _german(i) for i in range(1, 5)}, card_text_raises={2})

    with pytest.raises(RuntimeError, match="1 request card"):
        rewrite_card_text(_with_tmdb(listed, tmdb))

    cards = _cards(listed)
    assert cards[1] == _as_tuple(_german(1)) and cards[3] == _as_tuple(_german(3))
    assert cards[2] == _as_tuple(_english(2))


def test_no_tmdb_key_does_nothing(listed):
    assert "No TMDB key" in rewrite_card_text(_with_tmdb(listed, None))
    assert _cards(listed)[1] == _as_tuple(_english(1))


def test_a_language_changed_while_reading_leaves_the_cards_to_the_newer_job(listed):
    class ChangedMeanwhile(FakeTmdb):
        def card_text(self, tmdb_id, media_type, language):
            with listed.sessions() as session:
                SettingsStore(session, listed.secrets).set("requests.display_language", "fr-FR")
                session.commit()
            return _german(tmdb_id)

    assert "newer job" in rewrite_card_text(_with_tmdb(listed, ChangedMeanwhile()))
    assert _cards(listed) == {i: _as_tuple(_english(i)) for i in range(1, 5)}


def test_the_job_is_not_picked_up_until_a_run_has_finished(listed):
    tmdb = FakeTmdb(card_texts={i: _german(i) for i in range(1, 5)})
    jobs.enqueue(listed.sessions, "requests.card_text")

    # Not claimed and put back: a claimed job announces a start, once a minute for as long as the run takes.
    assert asyncio.run(jobs.run_pending(_with_tmdb(listed, tmdb, running=True))) == 0
    assert tmdb.card_text_calls == []

    assert asyncio.run(jobs.run_pending(_with_tmdb(listed, tmdb))) == 1
    assert _cards(listed)[1] == _as_tuple(_german(1))
    assert not jobs.writes_plex("requests.card_text"), "it must not hold the Plex writer lock while it reads TMDB"

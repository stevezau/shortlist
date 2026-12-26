"""The trailer row's status, through the API."""

from __future__ import annotations

from shortlist.server.db.models import Job, TrailerFile


def test_the_status_counts_clips_on_disk_and_says_when_a_preparation_is_under_way(client):
    with client.app.state.sessions() as session:
        for tmdb_id, media, state in (
            (1, "movie", "ready"),
            (2, "movie", "new"),
            (3, "movie", "failed"),
            (4, "movie", "later"),
            (5, "show", "gone"),
        ):
            session.add(TrailerFile(tmdb_id=tmdb_id, media=media, section_key="3", folder=str(tmdb_id), state=state))
        session.commit()

    status = client.get("/api/trailers").json()
    assert (status["films"], status["shows"], status["preparing"], status["last"]) == (2, 0, False, None)

    with client.app.state.sessions() as session:
        session.add(Job(kind="trailers.prepare", status="running", payload={}))
        session.commit()
    assert client.get("/api/trailers").json()["preparing"] is True

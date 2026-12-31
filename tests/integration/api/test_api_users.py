"""API contract tests: the users list, the plex.tv roster sync, and per-user rows."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import create_autospec

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.server.auth import SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Job, Server, User
from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_events_support import assert_declared
from tests.integration.api.api_plex_support import mock_plextv_reads
from tests.integration.conftest import OWNER_ID, OWNER_JSON, sync_users

# Response KEY SETS, spelled out. These endpoints declare Pydantic response models, and such a model
# does not merely describe a payload — it FILTERS it: a key the model forgets to declare is dropped
# on the way out, silently, blanking whatever the page read from it. Which is why every one of them
# sets `extra="allow"` (see `api/serializers.PASSTHROUGH`), and why these assertions name every key
# rather than the two fields a test happens to care about: strip that config, or add a default that
# INVENTS a key the handler never sent, and these are what fail instead of a page in production.

#: Every key `serializers.user_dict` renders — the shape of both `GET /users` and `PATCH /users/{id}`.
USER_KEYS = {
    "id",
    "plex_account_id",
    "username",
    "slug",
    "nickname",
    "friendly_name",
    "display_name",
    "avatar_url",
    "user_type",
    "restricted",
    "restriction_profile",
    "enabled",
    "manage_sharing",
    "email_picks",
    "email_address",
    "shown_name",
    "called",
    "cold_start",
    "request_tag",
    "requested_by_tag",
    "seerr_user_id",
    "prefs",
    "history_depth",
    "last_run_at",
    "picks_watched_30d",
    "last_pick_watched_at",
    "unhidden_rows",
    "departed",
}

#: Every key `serializers.pick_dict` renders — shared by `/users/{id}/runs` and `/users/{id}/rows`.
PICK_KEYS = {
    "rank",
    "title",
    "reason",
    "rating_key",
    "media_type",
    "collection_slug",
    "library",
    "section_key",
    "seed_title",
    "sources",
    "affinity",
    "year",
    "rating",
}


@pytest.fixture
def remove_users_rows(monkeypatch):
    """Stands in for the row takedown, which would reach Plex. Autospecced, so a changed signature fails."""
    from shortlist.server.services.people import user_sync

    spy = create_autospec(user_sync.remove_users_rows)
    monkeypatch.setattr(user_sync, "remove_users_rows", spy)
    return spy


def _removed(spy) -> list[list[str]]:
    """The slugs of each call. The sync calls it on every pass, empty when nobody left."""
    return [list(call.args[1]) for call in spy.await_args_list]


@pytest.fixture
def rename_after_nickname(monkeypatch):
    """Stands in for the Plex title reconcile, autospecced for the same reason."""
    from shortlist.server.services.people import user_sync

    spy = create_autospec(user_sync.rename_after_nickname)
    monkeypatch.setattr(user_sync, "rename_after_nickname", spy)
    return spy


def _renames(spy) -> list[dict[str, str]]:
    """The names each reconcile was given. A call with nothing renamed is not Plex work."""
    return [call.args[1] for call in spy.await_args_list if call.args[1]]


@pytest.fixture
def overseerr_knows_every_account(monkeypatch):
    """For tests about the choice itself; the read that identifies the account has its own class."""
    monkeypatch.setattr(
        "shortlist.server.api.users.fetch_seerr_identity",
        lambda state, account_id: {"created_at": "2026-01-01T00:00:00.000Z", "plex_id": None},
    )


def _ids(client: TestClient) -> dict[str, int]:
    return {u["username"]: u["id"] for u in client.get("/api/users").json()}


class TestUsersApi:
    def test_list_and_patch(self, client: TestClient):
        users = client.get("/api/users").json()
        assert [u["username"] for u in users] == ["mike", "sarah"]
        assert set(users[0]) == USER_KEYS
        target = next(u for u in users if u["username"] == "mike")
        # NB: `row_size`/`max_rating` used to live in prefs and were read by NOTHING. Per-person row
        # size is a row override (PUT /users/{id}/rows/{cid}); a maturity cap filtered no content at
        # all, so it was removed rather than left looking enforced.
        r = client.patch(f"/api/users/{target['id']}", json={"enabled": True, "prefs": {"excluded_genres": ["Horror"]}})
        assert r.status_code == 200
        assert set(r.json()) == USER_KEYS | {"queued"}, "the PATCH renders the same person as the list"
        assert r.json()["enabled"] is True
        assert r.json()["prefs"]["excluded_genres"] == ["Horror"]

    def test_the_list_reports_rows_this_account_can_see_that_are_not_its_own(self, client: TestClient):
        """Plex refuses a hide-list for a managed account with a parental profile, so for those accounts
        nothing hides other people's rows. The last run MEASURED how many each such account can see; the
        Users screen is where the owner would look, so the count has to reach it.

        This run is in the name-keyed shape stored before findings were keyed by account."""

        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add(
                Run(
                    status="ok",
                    trigger="manual",
                    started_at=datetime.now(UTC),
                    finished_at=datetime.now(UTC),
                    stats={"unhideable_rows": {"mike": [21, 22, 23]}},
                )
            )
            session.commit()

        users = {u["username"]: u for u in client.get("/api/users").json()}

        assert users["mike"]["unhidden_rows"] == 3
        assert users["sarah"]["unhidden_rows"] == 0, "an account Plex does filter is not implicated"

    def test_the_count_follows_the_plex_account_not_the_name(self, client: TestClient):
        from shortlist.server.db.models import Run, User

        with client.app.state.sessions() as session:
            account = session.query(User).filter(User.username == "mike").one().plex_account_id
            exposed = {
                str(account): {"username": "mike", "found": [21]},
                "999999": {"username": "sarah", "found": [31, 32]},
            }
            session.add(
                Run(status="ok", trigger="manual", finished_at=datetime.now(UTC), stats={"unhideable_rows": exposed})
            )
            session.commit()

        users = {u["username"]: u["unhidden_rows"] for u in client.get("/api/users").json()}

        assert users["mike"] == 1
        assert users["sarah"] == 0, "another account called sarah is exposed, not this one"

    def test_no_run_yet_is_reported_as_nothing_seen_not_as_a_missing_field(self, client: TestClient):
        """Absent evidence renders as zero, never as null: the SPA branches on the number, and a null
        would make an unmeasured account look the same as an exposed one."""
        assert all(u["unhidden_rows"] == 0 for u in client.get("/api/users").json())

    def test_the_list_counts_distinct_picks_watched_in_30_days_and_the_last_watch_ever(self, client: TestClient):
        from shortlist.server.db.models import PickRow, Run

        now = datetime.now(UTC)
        five_days_ago = now - timedelta(days=5)
        forty_days_ago = now - timedelta(days=40)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(slug="sarah").one()
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            # (tmdb_id, watched_at): 1 is picked twice (two runs' rows), 2 is old, 3 is unwatched.
            for tmdb_id, watched_at in (
                (1, five_days_ago),
                (1, five_days_ago),
                (2, forty_days_ago),
                (3, None),
                (4, now - timedelta(days=1)),
            ):
                session.add(
                    PickRow(
                        run_id=run.id,
                        user_id=sarah.id,
                        tmdb_id=tmdb_id,
                        media_type="movie",
                        rating_key=tmdb_id,
                        rank=tmdb_id,
                        collection_slug="picked",
                        section_key="1",
                        library="Movies",
                        title=f"Title {tmdb_id}",
                        watched_at=watched_at,
                    )
                )
            session.commit()

        users = {u["username"]: u for u in client.get("/api/users").json()}

        assert users["sarah"]["picks_watched_30d"] == 2, "titles 1 (once) and 4; 2 is too old, 3 unwatched"
        assert users["sarah"]["last_pick_watched_at"] == (now - timedelta(days=1)).isoformat()
        assert users["mike"]["picks_watched_30d"] is None
        assert users["mike"]["last_pick_watched_at"] is None

    def test_the_header_count_includes_shared_row_watches_like_the_dashboard(self, client: TestClient):
        """The dashboard's "watched" credits shared rows too. A header that left them out read 6 where
        the dashboard read 11 for the same person and window."""
        from shortlist.server.db.models import PickRow, Run, SharedRowWatch

        now = datetime.now(UTC)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(slug="sarah").one()
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            session.add(
                PickRow(
                    run_id=run.id,
                    user_id=sarah.id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=1,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                    title="Own pick",
                    watched_at=now - timedelta(days=5),
                )
            )
            # Title 1 is on a shared row too: one title watched, not two.
            for tmdb_id, watched_at in ((1, now - timedelta(days=4)), (2, now - timedelta(days=2))):
                session.add(
                    SharedRowWatch(
                        user_id=sarah.id,
                        collection_slug="popular",
                        tmdb_id=tmdb_id,
                        media_type="movie",
                        watched_at=watched_at,
                    )
                )
            session.commit()

        sarah_out = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")

        assert sarah_out["picks_watched_30d"] == 2
        assert sarah_out["last_pick_watched_at"] == (now - timedelta(days=2)).isoformat()

    def test_an_old_watch_sets_the_last_watched_date_but_adds_nothing_to_the_count(self, client: TestClient):
        from shortlist.server.db.models import PickRow, Run

        forty_days_ago = datetime.now(UTC) - timedelta(days=40)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(slug="sarah").one()
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            session.add(
                PickRow(
                    run_id=run.id,
                    user_id=sarah.id,
                    tmdb_id=2,
                    media_type="movie",
                    rating_key=2,
                    rank=1,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                    title="Old",
                    watched_at=forty_days_ago,
                )
            )
            session.commit()

        sarah_out = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")

        assert sarah_out["picks_watched_30d"] == 0
        assert sarah_out["last_pick_watched_at"] == forty_days_ago.isoformat()

    def test_prefs_pass_through_whatever_an_install_has_accrued(self, client: TestClient):
        """`prefs` is free-form JSON: which keys exist varies by DATA, not by branch (`history_depth`
        appears after a watch sync, `paused` only once someone is paused, and an old install's
        `blocked_seeds` is a list of bare ints). The response model must not narrow it — a declared
        shape here would either drop the keys it doesn't know or invent the ones it does."""
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(username="sarah").one()
            user.prefs = {"history_depth": 7, "blocked_seeds": [111, 222], "something_new": {"deep": True}}
            session.commit()
            user_id = user.id

        listed = next(u for u in client.get("/api/users").json() if u["id"] == user_id)

        assert listed["prefs"] == {
            "history_depth": 7,
            "blocked_seeds": [111, 222],  # the legacy bare-int shape survives the round trip
            "something_new": {"deep": True},
        }

    def test_an_explicit_null_clears_a_pref_rather_than_being_ignored(self, client: TestClient):
        """ "Don't mention it" and "set it to null" are different instructions and only the first means
        "leave it alone". The merge used to filter on `is not None`, which collapsed them — so a pref
        could be set but never removed, and unpausing stored a `false` instead of dropping the key."""
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(username="sarah").one()
            user.prefs = {"row_name_tpl": "Just for {user}", "history_depth": 7}
            session.commit()
            user_id = user.id

        r = client.patch(f"/api/users/{user_id}", json={"prefs": {"row_name_tpl": None}})

        assert r.status_code == 200
        assert "row_name_tpl" not in r.json()["prefs"], "an explicit null must clear the override"
        assert r.json()["prefs"]["history_depth"] == 7, "a key the request never mentioned is untouched"

    def test_a_pref_the_request_omits_survives_the_patch(self, client: TestClient):
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(username="sarah").one()
            user.prefs = {"excluded_genres": ["Horror"], "paused": True}
            session.commit()
            user_id = user.id

        r = client.patch(f"/api/users/{user_id}", json={"prefs": {"row_name_tpl": "Picked for {user}"}})

        assert r.status_code == 200
        assert r.json()["prefs"]["excluded_genres"] == ["Horror"]
        assert r.json()["prefs"]["paused"] is True

    def test_a_nickname_changes_the_row_title_but_never_the_label(self, client: TestClient):
        """Plex usernames are often a handle nobody uses, and `{user}` put it on a Home screen (#4).
        The slug — and so `shortlist_<slug>`, which every other account's share filter excludes —
        must not move, or the old exclusions would point at nothing and the row would go public."""
        target = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")
        assert target["display_name"] == "sarah"

        r = client.patch(f"/api/users/{target['id']}", json={"nickname": "Sarah B"})

        assert r.status_code == 200
        assert r.json()["nickname"] == "Sarah B"
        assert r.json()["display_name"] == "Sarah B"
        assert r.json()["slug"] == target["slug"], "the label must not move when someone is renamed"

    def test_a_nickname_change_retitles_the_collection_already_on_plex(self, client: TestClient, monkeypatch):
        """`{user}` renders the display name, so renaming someone gives their collections a title no
        future run will ever write. The next run then builds a SECOND one under the new name and the
        old one lives on, labelled and promoted, with nothing able to address it.

        The reconcile therefore renders the OLD name to find the collection and the NEW one to set —
        rendering the new name on both sides would match nothing and silently do nothing."""
        from unittest.mock import MagicMock

        from shortlist.engine.models import EngineConfig
        from shortlist.engine.plex.delivery import row_marker

        target = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")
        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("row.name_template", "{user}'s Picks")
            session.commit()

        renames: list[tuple[str, str]] = []
        marker = row_marker(target["plex_account_id"])
        col = MagicMock(title="sarah's Picks" + marker)
        col.editTitle.side_effect = lambda new: renames.append((col.title, new))
        plex = MagicMock()
        plex.sections.return_value = [SimpleNamespace(title="Movies", key="1", type="movie")]
        plex.find_owned_collections.side_effect = lambda s, label: [col] if label == "shortlist_sarah" else []
        ctx = SimpleNamespace(plex=plex, config=EngineConfig())
        monkeypatch.setattr(client.app.state.run_service, "build_context", lambda **kw: ctx)

        assert client.patch(f"/api/users/{target['id']}", json={"nickname": "Sarah B"}).status_code == 200

        assert renames == [("sarah's Picks" + marker, "Sarah B's Picks" + marker)]

    def test_clearing_a_nickname_falls_back_to_tautullis_name_then_plex(self, client: TestClient):

        target = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")
        with client.app.state.sessions() as session:
            session.get(User, target["id"]).friendly_name = "Sazza"
            session.commit()

        client.patch(f"/api/users/{target['id']}", json={"nickname": "Sarah B"})
        assert self._one(client, target["id"])["display_name"] == "Sarah B"

        cleared = client.patch(f"/api/users/{target['id']}", json={"nickname": ""}).json()

        assert cleared["nickname"] == ""
        assert cleared["display_name"] == "Sazza", "a blank nickname falls back to Tautulli's name"

    def test_a_nickname_that_collides_with_someone_else_is_refused(self, client: TestClient):
        """Two people with one display name cannot be told apart in Shortlist's lists, or in a `{user}` row
        name. Plex does not mind: every per-person title ends in a marker unique to the account."""
        users = client.get("/api/users").json()
        sarah = next(u for u in users if u["username"] == "sarah")
        other = next(u for u in users if u["id"] != sarah["id"])
        client.patch(f"/api/users/{sarah['id']}", json={"nickname": "The Boss"})

        r = client.patch(f"/api/users/{other['id']}", json={"nickname": "the boss"})

        assert r.status_code == 409, "case differences still collide — Plex titles are not case-sensitive"
        assert "already shows up as" in r.json()["detail"]
        assert self._one(client, other["id"])["nickname"] == "", "the rejected name must not be stored"

    @pytest.mark.parametrize("source", ["friendly_name", "username"])
    def test_a_clash_is_caught_whichever_name_the_other_person_shows_under(self, client: TestClient, source: str):
        """display_name has three sources (nickname → Tautulli → Plex) and any of them can be the
        thing you collide with — the Tautulli one especially, now that a sync adopts it."""

        users = client.get("/api/users").json()
        sarah = next(u for u in users if u["username"] == "sarah")
        other = next(u for u in users if u["id"] != sarah["id"])
        if source == "friendly_name":
            with client.app.state.sessions() as session:
                session.get(User, sarah["id"]).friendly_name = "Sazza"
                session.commit()
            taken = "Sazza"
        else:
            taken = sarah["username"]

        r = client.patch(f"/api/users/{other['id']}", json={"nickname": taken})

        assert r.status_code == 409
        assert f"already shows up as “{taken}”" in r.json()["detail"], "the message names what THEY show as"

    def test_clearing_a_nickname_into_someone_elses_name_is_also_refused(self, client: TestClient):
        """Clearing is the one input that reaches a colliding name without anyone typing it."""

        users = client.get("/api/users").json()
        sarah = next(u for u in users if u["username"] == "sarah")
        other = next(u for u in users if u["id"] != sarah["id"])
        client.patch(f"/api/users/{other['id']}", json={"nickname": "Distinct Name"})
        with client.app.state.sessions() as session:
            session.get(User, other["id"]).friendly_name = sarah["username"]
            session.commit()

        r = client.patch(f"/api/users/{other['id']}", json={"nickname": ""})

        assert r.status_code == 409

    def test_a_nickname_can_be_re_saved_without_colliding_with_itself(self, client: TestClient):
        target = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")
        client.patch(f"/api/users/{target['id']}", json={"nickname": "Sarah B"})

        r = client.patch(f"/api/users/{target['id']}", json={"nickname": "Sarah B"})

        assert r.status_code == 200

    def _one(self, client: TestClient, user_id: int) -> dict:
        return next(u for u in client.get("/api/users").json() if u["id"] == user_id)

    def test_watch_history_depth_is_read_from_prefs_not_gated_on_a_run(self, client: TestClient):
        """`history_depth` is refreshed for EVERY enabled user by the daily watch sync (the share-token
        read returns one item per distinct title, so a binge is one). It must surface without waiting
        for a run to PROCESS someone — a skipped or never-run user used to read "0 titles" forever (the
        beta bug that reported 0 for all 42 accounts while the log showed watches synced)."""

        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(username="sarah").one()
            # The sync writes the distinct-title count the share-token source returned; no run yet.
            user.prefs = {**(user.prefs or {}), "history_depth": 2}
            session.commit()
            user_id = user.id

        listed = next(u for u in client.get("/api/users").json() if u["id"] == user_id)
        assert listed["history_depth"] == 2, "a binge is one title, and it must not need a run to show"

        # The PATCH response carries the same real number, not a stale zero.
        patched = client.patch(f"/api/users/{user_id}", json={"enabled": True}).json()
        assert patched["history_depth"] == 2

    def test_patch_unknown_user_404(self, client: TestClient):
        assert client.patch("/api/users/9999", json={"enabled": True}).status_code == 404

    def test_history_carries_every_field_the_watch_source_records(self, client: TestClient, monkeypatch):
        """Both media cells: a movie has no season/episode, an episode watch carries all three. The
        episode detail is the whole reason the list is readable ("S2E4 — The Ceiling"), and `tmdb_id`
        is the only thing "block this seed" can key on — none of them may be filtered out."""
        uid = next(u["id"] for u in client.get("/api/users").json() if u["slug"] == "sarah")
        watches = [
            {
                "title": "Paddington 2",
                "tmdb_id": 346648,
                "media_type": "movie",
                "watched_at": "2026-07-30T09:00:00+00:00",
                "year": 2017,
                "season": None,
                "episode": None,
                "episode_title": None,
            },
            {
                "title": "Severance",
                "tmdb_id": None,  # nothing with a tmdb:// GUID — the UI must not offer to block it
                "media_type": "show",
                "watched_at": "2026-07-29T21:15:00+00:00",
                "year": 2022,
                "season": 2,
                "episode": 4,
                "episode_title": "Woe's Hollow",
            },
        ]
        monkeypatch.setattr(client.app.state.run_service, "user_history", lambda user_id, limit: watches)

        body = client.get(f"/api/users/{uid}/history").json()

        assert set(body[0]) == {
            "title",
            "tmdb_id",
            "media_type",
            "watched_at",
            "year",
            "season",
            "episode",
            "episode_title",
        }
        assert body == watches

    def test_disabling_a_user_removes_their_rows_from_plex(self, client: TestClient, monkeypatch):
        """Turning a user off deletes every collection under their label — not just stops delivery.

        One user_type suffices: cleanup is by the user's whole label (displays=None), so it's agnostic
        to shared/managed/owner; enable and no-op transitions are guarded by `user.enabled and False`.
        """
        from unittest.mock import MagicMock

        from shortlist.engine.models import EngineConfig
        from shortlist.engine.plex.delivery import row_marker

        target = next(u for u in client.get("/api/users").json() if u["username"] == "mike")
        client.patch(f"/api/users/{target['id']}", json={"enabled": True})  # ensure the transition is off->on->off
        with client.app.state.sessions() as session:
            slug = session.get(User, target["id"]).slug

        deleted: list[str] = []
        plex = MagicMock()
        plex.sections.return_value = [SimpleNamespace(title="Movies", key="1", type="movie")]
        plex.find_owned_collections.side_effect = lambda s, label: (
            [SimpleNamespace(title="✨ Picked for You" + row_marker(0))] if label == f"shortlist_{slug}" else []
        )
        plex.delete_owned_collection.side_effect = lambda c: deleted.append(c.title)
        ctx = SimpleNamespace(plex=plex, config=EngineConfig())
        monkeypatch.setattr(client.app.state.run_service, "build_context", lambda **kw: ctx)

        r = client.patch(f"/api/users/{target['id']}", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        assert len(deleted) == 1  # their collection was removed by their whole label

    def test_leaving_a_users_sharing_alone_is_saved_and_queues_the_filter_pass(self, client: TestClient, monkeypatch):
        """PATCH manage_sharing=false persists AND fires the pass that takes our excludes back out.

        Storing the flag without queueing anything would leave the account exactly as polluted as
        before until the next nightly run — the "settings PATCH was inert" shape.
        """
        from shortlist.server.services import jobs

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)

        def privacy_steps():
            with client.app.state.sessions() as session:
                return [
                    step
                    for job in session.query(Job).filter_by(kind="assistant.converge")
                    for step in job.payload["steps"]
                    if step["kind"] == "privacy.sync"
                ]

        target = next(u for u in client.get("/api/users").json() if u["username"] == "mike")
        assert target["manage_sharing"] is True
        before = len(privacy_steps())
        r = client.patch(f"/api/users/{target['id']}", json={"manage_sharing": False})
        assert r.status_code == 200 and r.json()["manage_sharing"] is False
        assert len(privacy_steps()) == before + 1
        r = client.patch(f"/api/users/{target['id']}", json={"manage_sharing": True})
        assert r.json()["manage_sharing"] is True
        assert len(privacy_steps()) == before + 2
        client.patch(f"/api/users/{target['id']}", json={"manage_sharing": True, "nickname": "Michael"})
        assert len(privacy_steps()) == before + 2

    def test_leaving_a_users_sharing_alone_clears_the_verified_group_code(self, client: TestClient, monkeypatch):
        """Their filter is about to lose our group excludes, so the record that vouched for them goes with it."""
        from shortlist.server.services import jobs

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)
        target = next(u for u in client.get("/api/users").json() if u["username"] == "mike")
        with client.app.state.sessions() as session:
            user = session.get(User, target["id"])
            user.group_code, user.group_verified_code = 5, 5
            session.commit()

        client.patch(f"/api/users/{target['id']}", json={"manage_sharing": False})

        with client.app.state.sessions() as session:
            user = session.get(User, target["id"])
            assert (user.group_code, user.group_verified_code) == (5, None)

    def test_the_owner_cannot_be_marked_left_alone(self, client: TestClient):
        """Plex has no share filters for the account that owns the server (rule 5), so the flag can
        never mean anything for them. The UI hides the switch; the API has to agree, or the Users
        list badges the owner with a state that does not exist."""
        with client.app.state.sessions() as session:
            owner = session.query(User).filter_by(username="sarah").one()
            owner.user_type = "owner"
            session.commit()
            owner_id = owner.id

        r = client.patch(f"/api/users/{owner_id}", json={"manage_sharing": False})

        assert r.status_code == 200
        assert r.json()["manage_sharing"] is True, "the owner is always 'managed', because there is nothing to manage"

    def test_leaving_sharing_alone_is_independent_of_the_enabled_switch(self, client: TestClient):
        """The two are different axes, not three states of one control: a user can have a row AND
        untouched sharing. If this ever collapses into one flag, someone disabled months ago for an
        unrelated reason silently becomes able to see every private row on the server."""
        target = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")

        client.patch(f"/api/users/{target['id']}", json={"enabled": True, "manage_sharing": False})
        after = next(u for u in client.get("/api/users").json() if u["username"] == "sarah")

        assert after["enabled"] is True
        assert after["manage_sharing"] is False

    def test_set_all_users_enabled_toggles_everyone_and_cleans_up_on_disable(self, client: TestClient, monkeypatch):
        from unittest.mock import MagicMock

        from shortlist.engine.models import EngineConfig

        # Record the actual Plex removals, keyed by the shortlist label they came in on.
        removed_labels: list[str] = []
        plex = MagicMock()
        plex.sections.return_value = [SimpleNamespace(title="Movies", key="1", type="movie")]
        plex.find_owned_collections.side_effect = lambda section, label: [SimpleNamespace(title=label, _label=label)]
        plex.delete_owned_collection.side_effect = lambda collection: removed_labels.append(collection._label)
        ctx = SimpleNamespace(plex=plex, config=EngineConfig())
        monkeypatch.setattr(client.app.state.run_service, "build_context", lambda **kw: ctx)

        # Enable all -> everyone on, and NOTHING removed from Plex.
        r = client.post("/api/users/set-enabled", json={"enabled": True})
        assert r.status_code == 200 and r.json()["enabled"] is True
        assert set(r.json()) == {"updated", "cleaned", "enabled", "queued"}
        assert all(u["enabled"] for u in client.get("/api/users").json())
        assert removed_labels == []  # enabling never triggers a Plex write

        # Disable all -> everyone off, and BOTH users' rows actually removed (by their own label).
        r = client.post("/api/users/set-enabled", json={"enabled": False})
        assert r.status_code == 200 and r.json()["cleaned"] == 2
        assert set(removed_labels) == {"shortlist_sarah", "shortlist_mike"}
        assert not any(u["enabled"] for u in client.get("/api/users").json())

    @pytest.mark.parametrize("gone", ["departed_at", "removed_at"])
    def test_someone_who_left_the_server_cannot_be_switched_on_one_at_a_time(self, client: TestClient, gone: str):
        uid = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")
        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            user.enabled = False
            setattr(user, gone, datetime.now(UTC))
            session.commit()

        r = client.patch(f"/api/users/{uid}", json={"enabled": True})

        assert r.status_code == 409 and "no longer on this Plex server" in r.json()["detail"]
        with client.app.state.sessions() as session:
            assert session.get(User, uid).enabled is False
        assert client.patch(f"/api/users/{uid}", json={"enabled": False}).status_code == 200


class TestUserSync:
    """`POST /users/sync` — the roster from plex.tv, PLUS the owner, who is never in that list.

    Covers the `user_type` matrix's owner cell: without this the person running Shortlist has no
    user row at all, so a one-person server gets no rows (issue #1).
    """

    @pytest.fixture
    def plextv(self, client: TestClient):
        """Both plex.tv reads at the HTTP boundary, so the response SHAPES are under test too —
        the roster from the recorded fixture, the owner from the payload above."""

        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")
            session.commit()

        users_xml = (Path(__file__).parent.parent.parent / "fixtures" / "plextv_users.xml.txt").read_text()
        with respx.mock:
            yield mock_plextv_reads(users_xml)

    def _users(self, client: TestClient) -> dict[str, dict]:
        return {u["username"]: u for u in client.get("/api/users").json()}

    def test_a_tautulli_rename_does_no_plex_work_when_rows_show_the_plex_username(
        self, client: TestClient, plextv, rename_after_nickname, monkeypatch
    ):
        """Under "username" the rows never showed the friendly name, so there is no title to change."""
        from shortlist.server.services.people import user_sync

        monkeypatch.setattr(
            user_sync.TautulliClient, "friendly_names", lambda self: {555000100: "Sazza"}, raising=False
        )

        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("tautulli.url", "http://tautulli:8181")
            store.set("row.user_name", "username")
            session.commit()

        sync_users(client)

        assert self._users(client)["sarah"]["display_name"] == "Sazza"
        assert not [names for names in _renames(rename_after_nickname) if "sarah" in names]

    def test_a_tautulli_rename_triggers_the_same_row_reconcile_a_nickname_does(
        self, client: TestClient, plextv, rename_after_nickname, monkeypatch
    ):
        """`{user}` renders the friendly name, so a Tautulli rename changes every row title — and the
        collections already on Plex still carry the old one. Without this reconcile a multi-row user
        keeps the stale copy alongside the new one forever: `remove_row` matches by rendered title,
        so no sweep ever collects it."""
        from shortlist.server.services.people import user_sync

        monkeypatch.setattr(
            user_sync.TautulliClient, "friendly_names", lambda self: {555000100: "Sazza"}, raising=False
        )

        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("tautulli.url", "http://tautulli:8181")
            session.commit()

        sync_users(client)

        assert self._users(client)["sarah"]["display_name"] == "Sazza"
        calls = _renames(rename_after_nickname)
        assert len(calls) == 1, "a changed display name must reconcile the rows already on Plex"
        # The PREVIOUS name goes with it. It is what their collections are still titled with, and
        # rendering `{user}` from the NEW name on both sides matches nothing — leaving the stale
        # collection in place for the next run to duplicate.
        assert calls[0]["sarah"] == "sarah"

    def test_sync_streams_a_fetch_phase_then_a_save_bar_and_a_finish(self, client: TestClient, plextv, monkeypatch):
        """The Tools page bar reads these events: one indeterminate `fetch`, a determinate `save`
        count, then `sync.finished` echoing the same counts the POST returns."""
        published: list[tuple[str, dict]] = []
        real_publish = client.app.state.bus.publish
        monkeypatch.setattr(
            client.app.state.bus,
            "publish",
            lambda event, data: (published.append((event, data)), real_publish(event, data))[0],
        )

        body = sync_users(client).json()

        events = [(e, d) for e, d in published if e in ("sync.progress", "sync.finished")]
        assert all(d["kind"] == "users" for _, d in events), "every sync event must be tagged for the users card"
        phases = [d.get("phase") for e, d in events if e == "sync.progress"]
        assert phases[0] == "fetch", "the opaque plex.tv call is announced as an indeterminate fetch first"
        assert "save" in phases, "the roster upsert drives a determinate save bar"
        save_events = [d for e, d in events if e == "sync.progress" and d.get("phase") == "save"]
        assert save_events[-1]["done"] == save_events[-1]["total"], "the save bar reaches 100%"
        # The finish event carries the same numbers the HTTP response does, so the bar can settle on them.
        finished = next(d for e, d in events if e == "sync.finished")
        assert finished["ok"] is True
        assert {k: finished[k] for k in ("added", "updated", "total")} == {
            k: body[k] for k in ("added", "updated", "total")
        }

        # These payloads are declared in `api/schemas_events.py` so the SPA can generate them rather
        # than hand-write them, and this is what keeps the declaration honest against the REAL frames.
        from shortlist.server.api.schemas_events import SyncFinishedEvent, SyncProgressEvent

        for event, data in events:
            model = SyncProgressEvent if event == "sync.progress" else SyncFinishedEvent
            assert_declared(model, data)

    def test_a_sync_that_changes_no_name_does_no_plex_work(self, client: TestClient, plextv, rename_after_nickname):
        """The reconcile does Plex I/O — it must not fire on every routine sync."""
        sync_users(client)  # plex.tv calls account 555000200 `kid`, so this one DOES reconcile
        assert _renames(rename_after_nickname) == [{"mike": "mike"}]
        rename_after_nickname.reset_mock()

        response = sync_users(client)

        assert response.json()["queued"] is False, "the job must have finished, not failed into a retry"
        assert _renames(rename_after_nickname) == []

    def test_a_sync_that_finds_new_accounts_queues_the_share_filter_pass(self, client: TestClient, plextv):
        """A brand-new account has NO excludes while every existing row is already on Shared Home,
        so until its filter is written it sees EVERY user's private row. Waiting for the nightly run
        leaves that open for up to a day.

        Asserted at the JOB boundary, not by spying on the helper: the whole mechanism lives inside
        that helper, so mocking it would let the enqueue be deleted with the test still green — and
        the leak would be back.
        """
        sync_users(client)  # first sync -> the whole roster is new

        # `sync.users` is in the list because the endpoint goes through the queue now — that is the
        # point: it is a WRITER, so it must take the writer lock and defer to an in-flight run like
        # every other writer. `privacy.sync` is the pass it queues on finding new accounts.
        assert sorted(j["kind"] for j in client.get("/api/system/jobs").json()) == [
            "privacy.sync",
            "sync.users",
        ]

    def test_a_sync_that_adds_nobody_writes_no_filters(self, client: TestClient, plextv, monkeypatch):
        """Filter writes are throttled plex.tv traffic across every account — a routine no-change
        sync must not trigger a server-wide pass."""
        from shortlist.server.services.people import user_sync

        calls: list = []

        async def spy(state, accounts, also):
            calls.append(accounts)

        monkeypatch.setattr(user_sync, "_hide_existing_rows_from_new_accounts", spy)

        sync_users(client)
        assert calls, "the spy must see the first sync, or its silence on the second proves nothing"
        calls.clear()
        sync_users(client)  # everyone already known

        assert calls == []

    def test_a_failure_to_write_the_new_filters_never_fails_the_sync(self, client: TestClient, plextv, monkeypatch):
        """The accounts are already saved and the nightly run is still the backstop, so a Plex
        outage here must not fail the sync the operator asked for."""

        attempts: list[bool] = []

        def explode(**kwargs):
            attempts.append(True)
            raise RuntimeError("Plex is down")

        monkeypatch.setattr(client.app.state.run_service, "build_context", explode)

        response = sync_users(client)

        assert response.status_code == 200

        # The sync queues the share-filter job, and a drain of its own picks it up in the background as
        # soon as the sync's drain ends. The job must reach `build_context`, fail there, and go back to the
        # queue for a retry: not read as done, and not take the drain down.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self._attempted_jobs(client, "privacy.sync"):
            time.sleep(0.05)
        assert attempts, "the share-filter job never reached build_context"
        assert [job.status for job in self._attempted_jobs(client, "privacy.sync")] == ["queued"]
        assert client.post("/api/system/jobs", json={"kind": "sync.check"}).status_code == 200
        # The queue still works after the failure: the next job is attempted, fails on the same Plex and is queued
        # for its retry. The POST can return before that happens, so wait for it.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self._attempted_jobs(client, "sync.check"):
            time.sleep(0.05)
        assert [job.status for job in self._attempted_jobs(client, "sync.check")] == ["queued"]

    @staticmethod
    def _attempted_jobs(client: TestClient, kind: str) -> list[Job]:
        """Jobs of `kind` that have finished at least one attempt."""
        with client.app.state.sessions() as session:
            jobs = session.query(Job).filter(Job.kind == kind).all()
            return [job for job in jobs if job.attempts and job.status != "running"]

    def test_a_home_read_blip_never_wipes_a_stored_restriction_profile(self, client: TestClient, plextv, monkeypatch):
        """`/api/home/users` is a best-effort enrichment: when it fails, every profile comes back "".
        Saving that blindly WIPED correct values for everyone — the UI badge vanished and rows got
        built for parental-controlled kids until the next sync happened to heal it.

        A profile we could not read is unknown, and unknown must not overwrite what we already knew.
        """
        import shortlist.engine.clients.plextv as plextv_mod

        # A healthy Home read: the kid's profile is known and gets stored.
        monkeypatch.setattr(
            plextv_mod.PlexTvClient, "home_restriction_profiles", lambda self: {555000200: "little_kid"}
        )
        monkeypatch.setattr(plextv_mod.PlexTvClient, "home_profile_known", lambda self, account_id: True)
        sync_users(client)
        with client.app.state.sessions() as session:
            kid = session.query(User).filter_by(plex_account_id=555000200).one()
            assert kid.restriction_profile == "little_kid", "precondition: the profile was stored"

        # Now the Home endpoint goes down. list_users() still returns everyone, profiles all blank.
        monkeypatch.setattr(plextv_mod.PlexTvClient, "home_restriction_profiles", lambda self: {})
        monkeypatch.setattr(plextv_mod.PlexTvClient, "home_profile_known", lambda self, account_id: False)

        assert sync_users(client).status_code == 200

        with client.app.state.sessions() as session:
            kid = session.query(User).filter_by(plex_account_id=555000200).one()
            assert kid.restriction_profile == "little_kid", "a failed read must not erase a known profile"

    def test_a_sync_pressed_during_a_run_waits_instead_of_renaming_mid_converge(self, client: TestClient, monkeypatch):
        """`sync.users` is a WRITER — it renames Shortlist collections when a display name drifts.

        This endpoint used to call it directly, bypassing the two things that make it safe: the claim
        gate that refuses to start a writer while a run is in flight, and the writer lock. A rename
        landing mid-converge makes a live collection look orphaned to a run matching by rendered
        title, and converge DELETES orphans.
        """

        # Exactly what `_plex_busy` reads.
        monkeypatch.setattr(client.app.state.run_service, "is_running", lambda: True)

        r = client.post("/api/users/sync")

        assert r.status_code == 200
        assert r.json()["queued"] is True, "a sync pressed during a run must defer, not run now"
        with client.app.state.sessions() as session:
            job = session.query(Job).filter(Job.kind == "sync.users").one()
        assert job.status == "queued", "the job must still be waiting, not have run against a live run"
        assert job.started_at is None

    @staticmethod
    def _roster_without(*usernames: str) -> str:
        """The recorded roster with some accounts removed — the shape of an unfriend or a truncated read.

        Parsed and re-serialised rather than string-spliced, so the test cannot pass by accidentally
        producing XML that means something other than intended.
        """
        import xml.etree.ElementTree as ET

        tree = ET.fromstring((Path(__file__).parent.parent.parent / "fixtures" / "plextv_users.xml.txt").read_text())
        for user in list(tree):
            if user.get("title") in usernames or user.get("username") in usernames:
                tree.remove(user)
        return ET.tostring(tree, encoding="unicode")

    def _enable_everyone(self, client: TestClient) -> list[str]:
        """Turn on every non-owner account and return their usernames. The fixture roster leaves the
        managed accounts off, and a departure sweep only ever considers ENABLED users — so without
        this the guards below have a population of one and cannot be exercised at all."""
        for user in client.get("/api/users").json():
            if user["user_type"] != "owner":
                client.patch(f"/api/users/{user['id']}", json={"enabled": True})
        return [u["username"] for u in client.get("/api/users").json() if u["user_type"] != "owner"]

    def test_someone_who_left_the_share_is_turned_off_and_their_rows_removed(
        self, client: TestClient, plextv, remove_users_rows
    ):
        """Losing access to the server must take the row with it. Left enabled, their collection stays
        on the PMS carrying their label, every other account keeps excluding a row for a person who is
        gone, and the next run keeps rebuilding it."""

        sync_users(client)
        self._enable_everyone(client)
        remove_users_rows.reset_mock()

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)

        after = self._users(client)
        assert after["sarah"]["enabled"] is False, "a departed user must not keep getting rows"
        assert any("sarah" in batch for batch in _removed(remove_users_rows)), (
            "their collection must come off the server too"
        )
        assert after["teen"]["enabled"] is True, "nobody else is touched"

    @pytest.mark.usefixtures("remove_users_rows")
    def test_a_departure_is_recorded_as_such_not_just_as_switched_off(self, client: TestClient, plextv):
        """`enabled=0` means two unrelated things — the owner turned them off, or Plex no longer has
        them. Rendered identically, a departed account is an unexplained row nobody can act on, and
        the excludes for their deleted collection sit in every other filter with nothing to prompt a
        clean-up. `departed_at` is the difference."""

        sync_users(client)
        self._enable_everyone(client)

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)

        with client.app.state.sessions() as session:
            gone = session.query(User).filter_by(slug="sarah").one()
            stayed = session.query(User).filter_by(slug="teen").one()
            assert gone.departed_at is not None, "a departure must be distinguishable from a manual toggle"
            assert stayed.departed_at is None, "nobody still on the roster is marked as gone"

    @pytest.mark.usefixtures("remove_users_rows")
    def test_someone_who_comes_back_stops_being_marked_as_gone(self, client: TestClient, plextv):
        """A re-invite — or a roster blip that slipped past both guards — must heal on the next sync
        rather than needing a hand. The flag is a FACT about the roster, so it is re-derived, never
        latched."""

        sync_users(client)
        self._enable_everyone(client)
        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)

        plextv.roster.mock(
            return_value=httpx.Response(
                200, text=(Path(__file__).parent.parent.parent / "fixtures" / "plextv_users.xml.txt").read_text()
            )
        )
        sync_users(client)

        with client.app.state.sessions() as session:
            back = session.query(User).filter_by(slug="sarah").one()
            assert back.departed_at is None, "they are on the roster again — the mark must clear itself"

    def test_an_empty_roster_never_disables_the_whole_server(self, client: TestClient, plextv, remove_users_rows):
        """This sweep runs UNATTENDED daily and deletes collections. "plex.tv returned nothing" and
        "nobody shares this server any more" are the same bytes, and only one of them means act —
        so an empty read must do nothing rather than switch off every account on the server."""

        sync_users(client)
        enabled = self._enable_everyone(client)
        remove_users_rows.reset_mock()

        plextv.roster.mock(return_value=httpx.Response(200, text="<MediaContainer/>"))
        sync_users(client)

        after = self._users(client)
        assert all(after[name]["enabled"] for name in enabled), "an empty read must not switch anyone off"
        assert not any(_removed(remove_users_rows)), "an empty roster must delete nothing"

    def test_most_of_the_server_leaving_at_once_is_refused_and_recorded(
        self, client: TestClient, plextv, remove_users_rows
    ):
        """One person leaving is routine. Most of them leaving in one poll is a truncated read, and
        acting on it costs every one of them a manual re-enable and a full LLM rebuild. Refused —
        but recorded as an event, so a genuine mass removal is still visible to the owner."""
        from shortlist.server.db.models import Event

        sync_users(client)
        enabled = self._enable_everyone(client)
        remove_users_rows.reset_mock()

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah", "kid")))
        sync_users(client)

        after = self._users(client)
        assert all(after[name]["enabled"] for name in enabled), "a suspected partial read must switch nobody off"
        assert not any(_removed(remove_users_rows)), "a suspected partial read must delete no collections"
        with client.app.state.sessions() as session:
            refusals = session.query(Event).filter_by(scope="user.departed.refused").all()
            assert refusals, "silently doing nothing would hide a real mass removal"
            assert all(r.level == "error" for r in refusals)
            # One per DECISION declined. The two are guarded independently — a marking refusal must
            # never be able to veto the row takedown — so the audit has to say which one was refused.
            assert {r.message["half"] for r in refusals} == {"mark", "disable"}

    @pytest.mark.usefixtures("remove_users_rows")
    def test_removing_a_departed_person_clears_their_history_but_keeps_the_snapshot(self, client: TestClient, plextv):
        """Remove frees the list and the filters; it does NOT delete the users row.

        `restriction_snapshots` is RESTRICT-keyed to `users.id` (migration 0055) and holds the only
        copy of that account's share filters as they were BEFORE Shortlist — what uninstall restores
        from (plex-safety rule 2). Uninstall skips any snapshot whose user row has gone, so deleting
        the row would silently cost that person their restore. Archive, don't delete."""
        from shortlist.server.db.models import PickRow, RestrictionSnapshotRow

        sync_users(client)
        self._enable_everyone(client)
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(slug="sarah").one()
            uid = user.id
            session.add(
                PickRow(
                    user_id=uid, run_id=None, rank=1, title="Old Pick", tmdb_id=1, media_type="movie", rating_key=9001
                )
            )
            session.add(RestrictionSnapshotRow(user_id=uid, reason="initial", filters_before={"filterMovies": "x"}))
            session.commit()

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)

        r = client.delete(f"/api/users/{uid}")

        assert r.status_code == 200
        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            assert user is not None, "the row must survive — the snapshot is keyed to it"
            assert user.removed_at is not None
            assert session.query(PickRow).filter_by(user_id=uid).count() == 0, "history is dropped"
            assert session.query(RestrictionSnapshotRow).filter_by(user_id=uid).count() == 1, (
                "the pre-Shortlist filters are the one record with no second copy — uninstall needs them"
            )
        assert "sarah" not in self._users(client), "a removed person leaves the Users list"

    @pytest.mark.usefixtures("remove_users_rows")
    def test_a_removed_person_who_is_re_invited_comes_back(self, client: TestClient, plextv):
        """The lifecycle row that is easy to miss: departed -> removed -> re-invited. The list filters
        on `removed_at`, no PATCH field can clear it, and DELETE now 409s because they are no longer
        departed — so left latched, a returning person is invisible for ever and only a hand-edit of
        the database brings them back."""

        sync_users(client)
        self._enable_everyone(client)
        uid = self._users(client)["sarah"]["id"]

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)
        assert client.delete(f"/api/users/{uid}").status_code == 200
        assert "sarah" not in self._users(client)

        plextv.roster.mock(
            return_value=httpx.Response(
                200, text=(Path(__file__).parent.parent.parent / "fixtures" / "plextv_users.xml.txt").read_text()
            )
        )
        sync_users(client)

        back = self._users(client)
        assert "sarah" in back, "they are on the share again — the archive no longer applies"
        assert back["sarah"]["departed"] is False

    def test_removing_somebody_who_is_still_on_the_share_is_refused(self, client: TestClient, plextv, monkeypatch):
        """Remove is for people Plex no longer has. Offered on an active account it would read as
        'delete this user', silently dropping their whole pick history while their row keeps being
        rebuilt every night."""
        sync_users(client)
        self._enable_everyone(client)
        uid = self._users(client)["sarah"]["id"]

        r = client.delete(f"/api/users/{uid}")

        assert r.status_code == 409
        assert "sarah" in self._users(client)

    @pytest.mark.usefixtures("remove_users_rows")
    def test_a_departed_person_is_flagged_in_the_list_until_removed(self, client: TestClient, plextv):
        """The Users list has to say WHY somebody is switched off, or a departed account is an
        unexplained row with no action attached to it."""

        sync_users(client)
        self._enable_everyone(client)
        assert self._users(client)["sarah"]["departed"] is False

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)

        listed = self._users(client)
        assert listed["sarah"]["departed"] is True
        assert listed["teen"]["departed"] is False

    def test_a_removed_person_left_switched_on_is_turned_off_and_cleaned_up(
        self, client: TestClient, plextv, remove_users_rows
    ):
        """An older bulk enable could switch on someone the owner had removed. No run builds for them any
        more, so only this sweep can take their rows down, and the mass-departure guard must not refuse it."""
        sync_users(client)
        self._enable_everyone(client)
        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("sarah")))
        sync_users(client)
        assert client.delete(f"/api/users/{self._users(client)['sarah']['id']}").status_code == 200
        with client.app.state.sessions() as session:
            # Everyone else off, so the removed person is 1 of 1 enabled.
            session.query(User).update({User.enabled: User.slug == "sarah"})
            session.commit()
        remove_users_rows.reset_mock()

        sync_users(client)

        with client.app.state.sessions() as session:
            assert session.query(User).filter_by(slug="sarah").one().enabled is False
        assert any("sarah" in batch for batch in _removed(remove_users_rows))

    def test_an_old_unfiled_departure_cannot_veto_todays_real_one(self, client: TestClient, plextv, remove_users_rows):
        """The regression that made the two guards one `or`-ed check.

        `gone` is a STOCK, not a rate: an account marked on an earlier sync stays in the population
        until the owner presses Remove, so it never leaves `gone`. Measured against everyone known,
        that ratio only ever climbs — and because it also gated the destructive half, a couple of old
        departures nobody had filed away could permanently refuse to take down the rows of someone
        who left today. Silent, self-perpetuating, and it re-creates the exact condition the sweep
        exists to end: they stay enabled, every run keeps trying their dead share token, and their
        collection sits promoted to Shared Home.
        """

        sync_users(client)
        self._enable_everyone(client)

        # An old departure nobody filed away: 'kid' left a while ago and is already marked gone.
        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("kid")))
        sync_users(client)
        assert self._users(client)["kid"]["departed"] is True
        remove_users_rows.reset_mock()

        # Today, ONE more person genuinely leaves. The enabled ratio alone would act immediately.
        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("kid", "sarah")))
        sync_users(client)

        after = self._users(client)
        assert after["sarah"]["enabled"] is False, "an old, already-filed departure must not veto a new one"
        assert any("sarah" in batch for batch in _removed(remove_users_rows)), "their rows must still come down"
        assert after["sarah"]["departed"] is True

    def test_someone_who_left_while_switched_off_is_still_marked_as_gone(
        self, client: TestClient, plextv, remove_users_rows
    ):
        """Being switched off does not make somebody present.

        The sweep only ever compared ENABLED accounts against the roster, so a user who was off when
        they left Plex was stuck twice over: nothing explained the blank row, and Remove refuses
        anyone not marked departed (409) — so they could not be filed away either. Recorded from a
        live server, where five deleted Home accounts sat in the Users list with no way to act on them.
        """

        sync_users(client)  # new accounts land disabled — "kid" is never switched on
        uid = self._users(client)["kid"]["id"]
        assert self._users(client)["kid"]["enabled"] is False
        remove_users_rows.reset_mock()

        plextv.roster.mock(return_value=httpx.Response(200, text=self._roster_without("kid")))
        sync_users(client)

        listed = self._users(client)
        assert listed["kid"]["departed"] is True, "off is not the same as gone — the list must say which"
        assert listed["teen"]["departed"] is False, "still on the roster, just switched off"
        assert not any(_removed(remove_users_rows)), "somebody who was already off has no rows on Plex to take down"
        assert client.delete(f"/api/users/{uid}").status_code == 200, "and now they can be filed away"

    def test_sync_adds_the_owner_disabled_and_badged(self, client: TestClient, plextv):
        r = sync_users(client)
        assert r.status_code == 200
        # Two of the fixture's three accounts are already in the DB (sarah, and 555000200 whom
        # plex.tv now calls "kid"). ADDED are the owner plex.tv never returns, plus 555000300 —
        # the issue-#20 account: managed with no parental profile.
        # `detail` and `queued` come from the JOB the endpoint now goes through — the counts are
        # unchanged, and `queued: False` says the sync actually ran rather than deferring behind a run.
        assert r.json() == {
            "added": 2,
            "updated": 2,
            "total": 4,
            "detail": "Synced 4 accounts: 2 new, 2 updated",
            "queued": False,
        }

        owner = self._users(client)["steve"]
        assert owner["user_type"] == "owner"
        assert owner["plex_account_id"] == OWNER_ID
        assert owner["slug"] == "steve"
        assert owner["avatar_url"] == "https://plex.tv/users/abc/avatar"
        # Off by default: an existing install gains a user to switch on, not a row that turns up on
        # the owner's Home unannounced.
        assert owner["enabled"] is False

    def test_the_owner_lookup_is_authenticated_as_the_stored_plex_token(self, client: TestClient, plextv):
        """The token decides WHOSE account comes back, so sending the wrong one (or none) would
        either 401 or identify somebody else entirely."""
        sync_users(client)

        headers = plextv.whoami.calls.last.request.headers
        assert headers["X-Plex-Token"] == "owner-token"
        assert headers["X-Plex-Client-Identifier"] == client.app.state.client_id

    def test_re_syncing_updates_the_owner_instead_of_duplicating_them(self, client: TestClient, plextv):
        sync_users(client)
        plextv.whoami.mock(return_value=httpx.Response(200, json={**OWNER_JSON, "username": "steve-renamed"}))

        r = sync_users(client)

        assert r.json()["added"] == 0  # nobody new the second time
        by_name = self._users(client)
        assert "steve" not in by_name
        assert by_name["steve-renamed"]["user_type"] == "owner"
        with client.app.state.sessions() as session:
            assert session.query(User).filter_by(plex_account_id=OWNER_ID).count() == 1

    def test_a_token_belonging_to_another_account_never_becomes_the_owner(self, client: TestClient, plextv):
        """Fail-safe: building a row from this account's history and labelling it the owner's would
        hand one person another's picks, so a mismatched token syncs the shared users and stops."""
        plextv.whoami.mock(return_value=httpx.Response(200, json={**OWNER_JSON, "id": 999999}))

        r = sync_users(client)

        assert r.status_code == 200
        assert r.json()["total"] == 3  # the fixture's shared users only
        names = self._users(client)
        assert not any(u["user_type"] == "owner" for u in names.values())

    def test_a_re_link_under_a_new_admin_demotes_the_previous_owner(self, client: TestClient, plextv):
        """`owner` is the type `sync_user_restrictions` skips, so a stale one keeps an account
        exempt from restriction on a server it only shares."""
        sync_users(client)
        with client.app.state.sessions() as session:
            session.query(Server).first().owner_account_id = 555000999
            session.commit()
        # Re-linking re-homes the whole instance: the previous admin's session stops being the
        # owner's session, so the new admin signs in before anything else happens.
        client.cookies.set(
            SESSION_COOKIE,
            session_serializer(client.app.state.session_secret).dumps(
                {"account_id": 555000999, "username": "new-admin"}
            ),
        )
        plextv.whoami.mock(
            return_value=httpx.Response(200, json={**OWNER_JSON, "id": 555000999, "username": "new-admin"})
        )

        sync_users(client)

        by_name = self._users(client)
        assert by_name["new-admin"]["user_type"] == "owner"
        assert by_name["steve"]["user_type"] == "shared"  # the old owner keeps their row, loses the exemption

    def test_a_re_link_back_brings_a_departed_and_removed_owner_back(self, client: TestClient, plextv):
        def link(account_id: int, username: str) -> None:
            with client.app.state.sessions() as session:
                session.query(Server).first().owner_account_id = account_id
                session.commit()
            client.cookies.set(
                SESSION_COOKIE,
                session_serializer(client.app.state.session_secret).dumps(
                    {"account_id": account_id, "username": username}
                ),
            )
            plextv.whoami.mock(
                return_value=httpx.Response(200, json={**OWNER_JSON, "id": account_id, "username": username})
            )

        sync_users(client)
        link(555000999, "new-admin")
        sync_users(client)  # demotes steve
        sync_users(client)  # steve is off the share, so he is marked gone
        with client.app.state.sessions() as session:
            old_owner = session.query(User).filter_by(plex_account_id=OWNER_ID).one()
            assert old_owner.departed_at is not None
            old_owner.removed_at = old_owner.departed_at
            session.commit()

        link(OWNER_ID, "steve")
        sync_users(client)

        steve = self._users(client)["steve"]
        assert steve["user_type"] == "owner"
        assert steve["departed"] is False

    @pytest.mark.parametrize(
        ("response", "why"),
        [
            (httpx.Response(500, text="plex.tv is having a day"), "plex.tv errors"),
            (httpx.Response(200, json={"subscription": {"active": True}}), "the payload has no id"),
        ],
    )
    def test_shared_users_still_sync_when_the_owner_lookup_fails(self, client: TestClient, plextv, response, why):
        """The owner is a bonus on top of the roster — a bad answer on that one call must not leave
        everybody else's list stale, whether it fails at the wire or at the payload."""
        plextv.whoami.mock(return_value=response)

        r = sync_users(client)

        assert r.status_code == 200, why
        assert r.json()["total"] == 3, why  # every shared user still landed
        assert "sarah" in self._users(client), why
        assert not any(u["user_type"] == "owner" for u in self._users(client).values()), why


class TestUserRowsApi:
    def _sarah_id(self, client: TestClient) -> int:
        return next(u["id"] for u in client.get("/api/users").json() if u["slug"] == "sarah")

    def test_override_write_uses_configured_audience_even_before_activation(self, client: TestClient):
        from shortlist.server.db.models import Collection, CollectionAudience, CollectionUserOverride

        member_id = self._sarah_id(client)
        outsider_id = next(user["id"] for user in client.get("/api/users").json() if user["id"] != member_id)
        with client.app.state.sessions() as session:
            row = Collection(slug="subset-override", name="Subset override", audience="subset", enabled=True)
            session.add(row)
            session.flush()
            row_id = row.id
            session.add(CollectionAudience(collection_id=row_id, user_id=member_id))
            session.commit()
            jobs_before = session.query(Job).count()

        assert row_id not in {row["collection_id"] for row in client.get(f"/api/users/{outsider_id}/rows").json()}
        rejected = client.put(f"/api/users/{outsider_id}/rows/{row_id}", json={"muted": True, "row_size": 20})
        assert rejected.status_code == 422
        with client.app.state.sessions() as session:
            assert session.get(CollectionUserOverride, (row_id, outsider_id)) is None
            assert session.query(Job).count() == jobs_before
            session.get(Collection, row_id).enabled = False
            session.get(User, member_id).enabled = False
            session.commit()

        assert row_id not in {row["collection_id"] for row in client.get(f"/api/users/{member_id}/rows").json()}
        saved = client.put(f"/api/users/{member_id}/rows/{row_id}", json={"row_size": 20, "recent_count": 6})
        assert saved.status_code == 200, saved.text
        assert saved.json() == {
            "collection_id": row_id,
            "muted": False,
            "row_size": 20,
            "recent_count": 6,
            "favourite_count": None,
            "older_count": None,
        }
        with client.app.state.sessions() as session:
            stored = session.get(CollectionUserOverride, (row_id, member_id))
            assert (stored.muted, stored.row_size, stored.recent_count) == (False, 20, 6)
            assert session.query(Job).count() == jobs_before

    def test_one_persons_size_follows_the_kind_of_row(self, client: TestClient):
        uid = self._sarah_id(client)
        body = {"name": "Their list", "build": "per_person", "watchlist_row": True}
        listed = client.post("/api/collections", json=body).json()["id"]
        rows = {row["collection_id"]: row for row in client.get(f"/api/users/{uid}/rows").json()}
        picked = next(row_id for row_id, row in rows.items() if row["is_default"])
        assert (rows[picked]["max_size"], rows[listed]["max_size"]) == (40, 200)

        assert client.put(f"/api/users/{uid}/rows/{listed}", json={"row_size": 200}).status_code == 200
        assert client.put(f"/api/users/{uid}/rows/{picked}", json={"row_size": 40}).status_code == 200
        refused = client.put(f"/api/users/{uid}/rows/{picked}", json={"row_size": 41})
        assert refused.status_code == 422 and "up to 40 titles" in refused.text

    def test_rows_lists_the_default_row_with_no_picks_yet(self, client: TestClient):
        uid = self._sarah_id(client)
        rows = client.get(f"/api/users/{uid}/rows").json()
        assert [r["slug"] for r in rows] == ["picked"]
        assert set(rows[0]) == {
            "collection_id",
            "slug",
            "name",
            "media",
            "library",
            "section_key",
            "size",
            "max_size",
            "recent_count",
            "favourite_count",
            "older_count",
            "is_default",
            "muted",
            "override",
            "picks",
            "empty_reason",
            "missing_media",
        }
        assert set(rows[0]["override"]) == {"row_size", "recent_count", "favourite_count", "older_count"}
        assert rows[0]["is_default"] is True
        assert rows[0]["muted"] is False
        assert rows[0]["picks"] == []

    def test_an_empty_row_says_why_the_last_run_that_tried_it_got_nothing(self, client: TestClient):
        from shortlist.server.db.models import Collection, Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            session.query(Collection).filter_by(slug="picked").update({"media": "movie"})
            session.commit()
        assert client.get(f"/api/users/{uid}/rows").json()[0]["empty_reason"] is None, "no run has tried it"

        with client.app.state.sessions() as session:
            run = Run(trigger="schedule", status="ok", finished_at=datetime.now(UTC))
            session.add(run)
            session.flush()
            watched = {"history": {"watched_by_library": {"TV Shows": {"movie": 0, "show": 12}}}}
            session.add(
                RunUser(run_id=run.id, user_id=uid, status="ok", rows_considered={"picked": "due"}, trace=watched)
            )
            session.commit()

        assert client.get(f"/api/users/{uid}/rows").json()[0]["empty_reason"] == "no_movies"
        users = client.get(f"/api/runs/{run.id}").json()["users"]
        assert users[0]["empty_reasons"] == {"picked": "no_movies"}

    def test_a_row_hidden_for_too_few_titles_says_so(self, client: TestClient):
        from shortlist.server.db.models import Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            run = Run(trigger="schedule", status="ok", finished_at=datetime.now(UTC))
            session.add(run)
            session.flush()
            selection = [{"row": "picked", "delivered": 0, "below_min": {"found": 1, "needed": 5}}]
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=uid,
                    status="ok",
                    rows_considered={"picked": "due"},
                    trace={"selection": selection},
                )
            )
            session.commit()

        assert client.get(f"/api/users/{uid}/rows").json()[0]["empty_reason"] == "too_few"
        assert client.get(f"/api/runs/{run.id}").json()["users"][0]["empty_reasons"] == {"picked": "too_few"}

    def test_a_both_kinds_row_says_which_kind_they_have_watched_none_of(self, client: TestClient):
        from shortlist.server.db.models import Delivery, PickRow, Run, RunUser
        from tests.watch_fixtures import personal_delivery

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            mike = session.query(User).filter_by(slug="mike").one().id
            run = Run(trigger="schedule", status="ok", finished_at=datetime.now(UTC))
            session.add(run)
            session.flush()
            session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="2", rating_key=42))
            watched = {"history": {"watched_by_library": {"TV Shows": {"movie": 0, "show": 12}}}}
            session.add(
                RunUser(run_id=run.id, user_id=uid, status="ok", rows_considered={"picked": "due"}, trace=watched)
            )
            for user_id, kind in ((uid, "show"), (mike, "movie")):
                session.add(
                    PickRow(
                        run_id=run.id,
                        user_id=user_id,
                        tmdb_id=1,
                        media_type=kind,
                        rating_key=42,
                        rank=1,
                        collection_slug="picked",
                        section_key="2" if kind == "show" else "1",
                        title="Severance",
                    )
                )
            personal_delivery(session, run.id, user_id=uid, library="2")
            session.commit()

        row = client.get(f"/api/users/{uid}/rows").json()[0]

        assert row["picks"], "their TV half is there"
        assert row["missing_media"] == "movie"

    def test_last_run_is_the_latest_finished_one_while_another_is_queued(self, client: TestClient):
        from shortlist.server.db.models import Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            done = Run(trigger="manual", status="ok", finished_at=datetime(2026, 5, 1, 3, 0, tzinfo=UTC))
            queued = Run(trigger="manual", status="queued")
            session.add_all([done, queued])
            session.flush()
            for run in (done, queued):
                session.add(RunUser(run_id=run.id, user_id=uid, status="ok"))
            session.commit()

        users = {u["username"]: u for u in client.get("/api/users").json()}

        assert users["sarah"]["last_run_at"].startswith("2026-05-01T03:00:00")

    def test_a_run_that_skipped_someone_is_not_their_last_run(self, client: TestClient):
        from shortlist.server.db.models import Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            for day, status in ((1, "ok"), (2, "skipped")):
                run = Run(trigger="manual", status="ok", finished_at=datetime(2026, 5, day, 3, 0, tzinfo=UTC))
                session.add(run)
                session.flush()
                session.add(RunUser(run_id=run.id, user_id=uid, status=status))
            session.commit()

        users = {u["username"]: u for u in client.get("/api/users").json()}

        assert users["sarah"]["last_run_at"].startswith("2026-05-01T03:00:00")

    def test_rows_keep_the_last_built_picks_when_a_later_run_built_nothing(self, client: TestClient):
        """A dry run, or a run cancelled before this person's turn, writes a `run_users` row but no
        picks. Plex still holds the last real run's titles, so that is what the page shows — not
        "No picks in this row yet" for every person after one cancelled dry run."""
        from shortlist.server.db.models import Delivery, PickRow, Run, RunUser
        from tests.watch_fixtures import personal_delivery

        uid = self._sarah_id(client)

        def pick(run_id: int, title: str) -> PickRow:
            return PickRow(
                run_id=run_id,
                user_id=uid,
                tmdb_id=329865,
                media_type="movie",
                rating_key=42,
                rank=1,
                collection_slug="picked",
                section_key="1",
                library="Movies",
                title=title,
            )

        with client.app.state.sessions() as session:
            # The ledger entry a real delivery leaves behind; `live_pick_ids` requires it.
            session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=42))
            built = Run(trigger="schedule", status="ok")
            session.add(built)
            session.flush()
            session.add(RunUser(run_id=built.id, user_id=uid, status="ok"))
            session.add(pick(built.id, "Arrival"))
            personal_delivery(session, built.id, user_id=uid)
            cancelled_dry = Run(trigger="manual", status="aborted", dry_run=True)
            session.add(cancelled_dry)
            session.flush()
            session.add(RunUser(run_id=cancelled_dry.id, user_id=uid, status="skipped"))
            session.commit()

        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert [p["title"] for p in row["picks"]] == ["Arrival"]
        assert (row["library"], row["section_key"]) == ("Movies", "1")

        with client.app.state.sessions() as session:
            rebuilt = Run(trigger="schedule", status="ok")
            session.add(rebuilt)
            session.flush()
            session.add(RunUser(run_id=rebuilt.id, user_id=uid, status="ok"))
            session.add(pick(rebuilt.id, "Contact"))
            personal_delivery(session, rebuilt.id, user_id=uid)
            session.commit()

        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert [p["title"] for p in row["picks"]] == ["Contact"], "a newer build replaces the older one"

    def test_rows_keep_each_rows_own_last_build_when_a_later_run_built_one_row(self, client: TestClient):
        """Rows have their own crons, so the newest run is often scoped to ONE row. The other row's
        picks are still on Plex, so the page must show them, not "No picks in this row yet"."""
        from shortlist.server.db.models import Collection, Delivery, PickRow, Run, RunUser
        from tests.watch_fixtures import personal_delivery

        uid = self._sarah_id(client)

        def pick(run_id: int, slug: str, title: str) -> PickRow:
            return PickRow(
                run_id=run_id,
                user_id=uid,
                tmdb_id=329865,
                media_type="movie",
                rating_key=42,
                rank=1,
                collection_slug=slug,
                section_key="1",
                library="Movies",
                title=title,
            )

        with client.app.state.sessions() as session:
            session.add(
                Collection(
                    slug="weekend", name="Weekend", build="per_person", audience="everyone", enabled=True, sort_order=99
                )
            )
            for slug in ("picked", "weekend"):
                session.add(Delivery(collection_slug=slug, user_slug="sarah", library_key="1", rating_key=42))
            run_a = Run(trigger="schedule", status="ok")
            run_b = Run(trigger="schedule", status="ok")
            session.add_all([run_a, run_b])
            session.flush()
            for run in (run_a, run_b):
                session.add(RunUser(run_id=run.id, user_id=uid, status="ok"))
            session.add(pick(run_a.id, "picked", "A picked"))
            session.add(pick(run_a.id, "weekend", "A weekend"))
            session.add(pick(run_b.id, "picked", "B picked"))
            personal_delivery(session, run_a.id, user_id=uid)
            personal_delivery(session, run_a.id, user_id=uid, slug="weekend")
            personal_delivery(session, run_b.id, user_id=uid)
            session.commit()

        rows = {r["slug"]: r for r in client.get(f"/api/users/{uid}/rows").json()}
        assert [p["title"] for p in rows["picked"]["picks"]] == ["B picked"]
        assert [p["title"] for p in rows["weekend"]["picks"]] == ["A weekend"]

    def test_override_mute_and_resize_round_trip(self, client: TestClient):
        uid = self._sarah_id(client)
        cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]
        r = client.put(f"/api/users/{uid}/rows/{cid}", json={"muted": True, "row_size": 20})
        assert r.status_code == 200
        assert set(r.json()) == {
            "collection_id",
            "muted",
            "row_size",
            "recent_count",
            "favourite_count",
            "older_count",
        }
        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert row["muted"] is True
        assert row["override"]["row_size"] == 20

    def test_size_override_can_be_reset_to_default(self, client: TestClient):
        uid = self._sarah_id(client)
        cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]
        client.put(f"/api/users/{uid}/rows/{cid}", json={"row_size": 20})
        assert client.get(f"/api/users/{uid}/rows").json()[0]["override"]["row_size"] == 20
        # Sending an explicit null (the "Default" choice) must clear it, not be ignored.
        client.put(f"/api/users/{uid}/rows/{cid}", json={"row_size": None})
        assert client.get(f"/api/users/{uid}/rows").json()[0]["override"]["row_size"] is None

    def test_mute_toggle_preserves_a_saved_size(self, client: TestClient):
        uid = self._sarah_id(client)
        cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]
        client.put(f"/api/users/{uid}/rows/{cid}", json={"row_size": 20})
        # A mute toggle sends only {muted}; the saved size must survive it.
        client.put(f"/api/users/{uid}/rows/{cid}", json={"muted": True})
        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert row["muted"] is True
        assert row["override"]["row_size"] == 20

    def test_recent_count_override_round_trips_and_resets(self, client: TestClient):
        uid = self._sarah_id(client)
        row0 = client.get(f"/api/users/{uid}/rows").json()[0]
        cid = row0["collection_id"]
        # The row reports its own effective depth (the global default) so the UI knows what "default" means.
        assert row0["recent_count"] == 10
        assert row0["override"]["recent_count"] is None

        client.put(f"/api/users/{uid}/rows/{cid}", json={"recent_count": 3})
        assert client.get(f"/api/users/{uid}/rows").json()[0]["override"]["recent_count"] == 3
        # An explicit null clears it back to the row's own depth, exactly like the size override.
        client.put(f"/api/users/{uid}/rows/{cid}", json={"recent_count": None})
        assert client.get(f"/api/users/{uid}/rows").json()[0]["override"]["recent_count"] is None

    def test_recent_count_and_size_overrides_are_independent(self, client: TestClient):
        uid = self._sarah_id(client)
        cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]
        client.put(f"/api/users/{uid}/rows/{cid}", json={"row_size": 20})
        # A recent_count-only PUT must not clobber the saved size (server writes only fields it's sent).
        client.put(f"/api/users/{uid}/rows/{cid}", json={"recent_count": 5})
        override = client.get(f"/api/users/{uid}/rows").json()[0]["override"]
        assert override == {"row_size": 20, "recent_count": 5, "favourite_count": None, "older_count": None}

    def test_recent_count_override_is_bounded(self, client: TestClient):
        uid = self._sarah_id(client)
        cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]
        # Same 1..25 bounds the global/row settings validate — out of range is a 422, not a bad save.
        assert client.put(f"/api/users/{uid}/rows/{cid}", json={"recent_count": 0}).status_code == 422
        assert client.put(f"/api/users/{uid}/rows/{cid}", json={"recent_count": 26}).status_code == 422

    def test_override_on_unknown_user_or_row_404(self, client: TestClient):
        assert client.put("/api/users/9999/rows/1", json={"muted": True}).status_code == 404
        uid = self._sarah_id(client)
        assert client.put(f"/api/users/{uid}/rows/9999", json={"muted": True}).status_code == 404

    def test_runs_empty_then_unknown_user_404(self, client: TestClient):
        uid = self._sarah_id(client)
        assert client.get(f"/api/users/{uid}/runs").json() == []
        assert client.get("/api/users/9999/runs").status_code == 404

    def test_user_runs_carry_their_own_outcome_not_the_runs(self, client: TestClient):
        """A run is server-wide: its status says whether the RUN succeeded, which says nothing about
        whether this person got a row. `skipped` with a reason is healthy and must read that way."""
        from shortlist.server.db.models import Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=uid,
                    status="skipped",
                    reason="no watch history yet",
                    duration_ms=1200,
                )
            )
            session.commit()

        entry = client.get(f"/api/users/{uid}/runs").json()[0]
        assert entry["status"] == "skipped"
        assert entry["reason"] == "no watch history yet"
        assert entry["duration_ms"] == 1200
        assert entry["run_status"] == "ok"  # the run itself was fine

    def test_a_users_run_entry_carries_its_diff_and_every_picks_field(self, client: TestClient):
        """The run entry and its picks are what the user page renders — provenance (`sources`,
        `affinity`, `seed_title`) included, which is the whole "why is this here?" answer."""
        from shortlist.server.db.models import PickRow, Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=uid, status="ok", diff={"added": ["Arrival"]}))
            session.add(
                PickRow(
                    run_id=run.id,
                    user_id=uid,
                    tmdb_id=329865,
                    media_type="movie",
                    rating_key=42,
                    rank=1,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                    title="Arrival",
                    reason="because you watched Interstellar",
                    sources="tmdb_similar,llm_web",
                    affinity=0.8,
                    seed_title="Interstellar",
                )
            )
            session.commit()

        entry = client.get(f"/api/users/{uid}/runs").json()[0]

        assert set(entry) == {
            "run_id",
            "started_at",
            "finished_at",
            "status",
            "error",
            "reason",
            "duration_ms",
            "run_status",
            "dry_run",
            "diff",
            "picks",
        }
        assert entry["diff"] == {"added": ["Arrival"]}, "a free-form diff passes through as stored"
        assert set(entry["picks"][0]) == PICK_KEYS
        assert entry["picks"][0]["sources"] == ["tmdb_similar", "llm_web"]
        assert entry["picks"][0]["affinity"] == 0.8
        assert entry["picks"][0]["seed_title"] == "Interstellar"

    def test_user_runs_summary_counts_the_runs_that_left_them_out(self, client: TestClient):
        """Six entries on a person's page read as "the server ran six times" without this."""
        from shortlist.server.db.models import Run, RunUser

        uid = self._sarah_id(client)
        with client.app.state.sessions() as session:
            included = Run(trigger="manual", status="ok")
            session.add_all([included, Run(trigger="manual", status="ok"), Run(trigger="manual", status="ok")])
            session.flush()
            session.add(RunUser(run_id=included.id, user_id=uid, status="ok"))
            session.commit()

        assert client.get(f"/api/users/{uid}/runs/summary").json() == {"included": 1, "total": 3}
        assert client.get("/api/users/9999/runs/summary").status_code == 404


class TestUserTypeIsTheEnginesOwnEnum:
    """`user_type` is typed on the response as the engine's `UserType`, not a bare `str`.

    That closes the set in the OpenAPI schema (so the SPA stops re-declaring it), but it also means
    the value is validated on the way OUT: a `users.user_type` outside the enum would raise rather
    than degrade, and 500 the whole users list. Every member therefore gets pushed through the real
    endpoint here, and the set is taken from `UserType` itself so a new member cannot be forgotten.
    """

    def test_every_user_type_the_engine_defines_serializes_as_its_plain_word(self, client: TestClient):
        from shortlist.engine.models import UserType

        with client.app.state.sessions() as session:
            for i, member in enumerate(UserType):
                session.add(
                    User(
                        plex_account_id=555009000 + i,
                        username=f"u{member.value}",
                        slug=f"u-{member.value}",
                        user_type=member.value,
                    )
                )
            session.commit()

        by_slug = {u["slug"]: u for u in client.get("/api/users").json()}

        for member in UserType:
            # The plain word, not "UserType.SHARED": a StrEnum must not change the payload the SPA
            # already reads, only the schema that describes it.
            assert by_slug[f"u-{member.value}"]["user_type"] == member.value


class TestAPerUserRowNameCannotFollowAWatch:
    def test_a_top_seed_override_is_refused_because_it_has_no_fallback(self, client: TestClient):
        """A `{top_seed}` name needs a fallback for people with nothing watched, and that field lives
        on the ROW. Set per USER there is nowhere to put one — so this override would leave exactly
        the person who set it with a default row that quietly stops being built while their history
        is thin, no field anywhere to fix it, and no alert naming them (the notification reads rows,
        not user prefs)."""
        users = client.get("/api/users").json()
        uid = users[0]["id"]

        bad = client.patch(f"/api/users/{uid}", json={"prefs": {"row_name_tpl": "Because you watched {top_seed}"}})

        assert bad.status_code == 422, bad.text
        ok = client.patch(f"/api/users/{uid}", json={"prefs": {"row_name_tpl": "✨ Just for {user}"}})
        assert ok.status_code < 300, ok.text


class TestAPerUserRowNameCannotFollowASeason:
    def test_a_season_override_is_refused(self, client: TestClient):
        """The override names the default row, which follows no season — the name could never be filled."""
        uid = client.get("/api/users").json()[0]["id"]
        bad = client.patch(f"/api/users/{uid}", json={"prefs": {"row_name_tpl": "{season} for {user}"}})
        assert bad.status_code == 422, bad.text


class TestUserPickOutcomes:
    """`/api/users/{id}/outcomes` — what this person did with the picks they were given.

    The page could already show what Shortlist DELIVERED and what they had watched on Plex, but not
    the join of the two: whether the recommendations were actually seen out. Finished, part-watched
    and abandoned are the three answers the dashboard gives for the whole server, and they are at
    least as interesting for one person.
    """

    def _pick(self, client, uid: int, **kw):
        from shortlist.server.db.models import PickRow

        with client.app.state.sessions() as session:
            session.add(
                PickRow(
                    user_id=uid,
                    run_id=None,
                    rank=1,
                    section_key="1",
                    library="Movies",
                    media_type="movie",
                    created_at=datetime.now(UTC) - timedelta(days=30),
                    **{"collection_slug": "picked", **kw},
                )
            )
            session.commit()

    def _uid(self, client) -> int:
        return next(u["id"] for u in client.get("/api/users").json())

    def test_it_separates_finished_from_part_watched_from_abandoned(self, client: TestClient):
        uid = self._uid(client)
        settled = datetime.now(UTC) - timedelta(days=3)
        self._pick(client, uid, tmdb_id=1, rating_key=1, title="Seen It Out", watched_at=settled, finished_at=settled)
        self._pick(client, uid, tmdb_id=2, rating_key=2, title="Gave Up Late", watched_at=settled, max_percent=40)
        self._pick(client, uid, tmdb_id=3, rating_key=3, title="Barely Started", watched_at=settled, max_percent=2)

        body = client.get(f"/api/users/{uid}/outcomes").json()

        by_title = {row["title"]: row for row in body}
        assert by_title["Seen It Out"]["outcome"] == "finished"
        assert by_title["Gave Up Late"]["outcome"] == "dropped"
        assert by_title["Gave Up Late"]["percent"] == 40
        assert by_title["Barely Started"]["outcome"] == "bounced"

    def test_a_watch_too_recent_to_judge_reads_as_watching(self, client: TestClient):
        """The same settling rule the dashboard uses — one classification, not two."""
        uid = self._uid(client)
        self._pick(
            client,
            uid,
            tmdb_id=4,
            rating_key=4,
            title="Started Tonight",
            watched_at=datetime.now(UTC) - timedelta(minutes=20),
            max_percent=8,
        )

        body = client.get(f"/api/users/{uid}/outcomes").json()

        assert [r["outcome"] for r in body] == ["watching"]

    def test_it_names_the_row_that_was_showing_it(self, client: TestClient):
        from shortlist.server.db.models import Collection

        uid = self._uid(client)
        with client.app.state.sessions() as session:
            session.add(Collection(slug="gems", name="{library_name} Gems", build="per_person"))
            session.commit()
        self._pick(
            client,
            uid,
            tmdb_id=5,
            rating_key=5,
            title="From A Row",
            collection_slug="gems",
            watched_at=datetime.now(UTC) - timedelta(days=3),
            finished_at=datetime.now(UTC) - timedelta(days=3),
        )

        row = client.get(f"/api/users/{uid}/outcomes").json()[0]

        # Not the default row, so a label that always named the default would fail here.
        assert row["row"] == "Movies Gems"

    def test_a_delivered_pick_nobody_played_is_not_an_outcome(self, client: TestClient):
        """Delivered is not watched. This endpoint answers what they DID, and the rows page already
        answers what they were given."""
        uid = self._uid(client)
        self._pick(client, uid, tmdb_id=6, rating_key=6, title="Never Touched")

        assert client.get(f"/api/users/{uid}/outcomes").json() == []

    def test_it_returns_only_THIS_person(self, client: TestClient):
        """The gate that matters. With one person seeded, an endpoint that dropped its user filter would
        still pass, and would serve the whole server's watch history on one person's page."""
        users = client.get("/api/users").json()
        mine, theirs = users[0]["id"], users[1]["id"]
        settled = datetime.now(UTC) - timedelta(days=3)
        self._pick(client, mine, tmdb_id=11, rating_key=11, title="Mine", watched_at=settled, finished_at=settled)
        self._pick(client, theirs, tmdb_id=22, rating_key=22, title="Theirs", watched_at=settled, finished_at=settled)

        titles = [r["title"] for r in client.get(f"/api/users/{mine}/outcomes").json()]

        assert titles == ["Mine"], f"leaked another person's watches onto this page: {titles}"

    def test_newest_first(self, client: TestClient):
        """ "What did they just watch" is the question; "what did they watch in 2019" is not.

        Includes an entry with NO `watched_at` — finished but never separately credited, the one
        class this endpoint admits since it stopped filtering on `watched_at`. Sorting on
        `str(watched_at)` put it FIRST, because "None" compares above every "2026-…": an
        untimestamped row from any era announced as the most recent thing they watched.
        """
        uid = self._uid(client)
        for n, days in ((1, 30), (2, 2), (3, 10)):
            when = datetime.now(UTC) - timedelta(days=days)
            self._pick(client, uid, tmdb_id=n, rating_key=n, title=f"T{days}", watched_at=when, finished_at=when)
        self._pick(
            client,
            uid,
            tmdb_id=4,
            rating_key=4,
            title="NoWatchStamp",
            watched_at=None,
            finished_at=datetime.now(UTC) - timedelta(days=20),
            # `max_percent` is what gets a row with no `watched_at` into `resolve_outcomes` at all —
            # its query selects on `watched_at IS NOT NULL OR max_percent IS NOT NULL`. A bare
            # finish with neither never reaches the sort, so this is the shape that actually does.
            max_percent=100,
        )

        titles = [r["title"] for r in client.get(f"/api/users/{uid}/outcomes").json()]

        assert titles == ["T2", "T10", "NoWatchStamp", "T30"], f"not newest-first: {titles}"

    def test_the_watch_time_and_the_finish_time_are_not_the_same_field(self, client: TestClient):
        """A series watched over a month has a credit and a completion weeks apart, and the page
        prints the credit. Reporting one as the other was invisible to every test here."""
        uid = self._uid(client)
        watched = datetime.now(UTC) - timedelta(days=30)
        finished = datetime.now(UTC) - timedelta(days=2)
        self._pick(client, uid, tmdb_id=9, rating_key=9, title="Long Series", watched_at=watched, finished_at=finished)

        row = client.get(f"/api/users/{uid}/outcomes").json()[0]

        assert row["watched_at"].startswith(watched.strftime("%Y-%m-%d"))
        assert row["finished_at"].startswith(finished.strftime("%Y-%m-%d"))
        assert row["watched_at"] != row["finished_at"]

    def test_an_unknown_user_is_a_404(self, client: TestClient):
        assert client.get("/api/users/999999/outcomes").status_code == 404


def test_requested_by_tag_round_trips(client: TestClient):
    """The tag Overseerr/Radarr/Sonarr put on what this person asked for (issue #127) — stored
    trimmed, and rendered back by the same serializer the Users list reads."""
    users = client.get("/api/users").json()
    uid = users[0]["id"]
    r = client.patch(f"/api/users/{uid}", json={"requested_by_tag": " children "})
    assert r.status_code == 200 and r.json()["requested_by_tag"] == "children"
    assert next(u for u in client.get("/api/users").json() if u["id"] == uid)["requested_by_tag"] == "children"


@pytest.mark.usefixtures("overseerr_knows_every_account")
class TestChosenOverseerrAccount:
    """The Overseerr account the owner picks for a person (issue #181); 0 = automatic."""

    def test_it_round_trips_and_zero_clears_it(self, client: TestClient):
        uid = _ids(client)["sarah"]
        assert client.get("/api/users").json()[0]["seerr_user_id"] == 0

        r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 12})
        assert r.status_code == 200 and r.json()["seerr_user_id"] == 12
        assert next(u for u in client.get("/api/users").json() if u["id"] == uid)["seerr_user_id"] == 12

        r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 0})
        assert r.status_code == 200 and r.json()["seerr_user_id"] == 0

    def test_a_negative_id_is_refused(self, client: TestClient):
        uid = _ids(client)["sarah"]
        assert client.patch(f"/api/users/{uid}", json={"seerr_user_id": -1}).status_code == 422

    def test_an_account_another_person_holds_is_refused_naming_them(self, client: TestClient):
        ids = _ids(client)
        assert client.patch(f"/api/users/{ids['sarah']}", json={"seerr_user_id": 12}).status_code == 200

        r = client.patch(f"/api/users/{ids['mike']}", json={"seerr_user_id": 12})

        assert r.status_code == 409
        assert r.json()["detail"] == "That Overseerr account is already linked to sarah."
        assert next(u for u in client.get("/api/users").json() if u["id"] == ids["mike"])["seerr_user_id"] == 0

    def test_saving_your_own_account_again_is_not_a_clash(self, client: TestClient):
        uid = _ids(client)["sarah"]
        client.patch(f"/api/users/{uid}", json={"seerr_user_id": 12})
        assert client.patch(f"/api/users/{uid}", json={"seerr_user_id": 12}).status_code == 200

    @pytest.mark.parametrize("gone", ["departed_at", "removed_at"])
    def test_a_departed_or_removed_holder_gives_the_account_up(self, client: TestClient, gone: str):
        ids = _ids(client)
        client.patch(f"/api/users/{ids['sarah']}", json={"seerr_user_id": 12})
        with client.app.state.sessions() as session:
            session.get(User, ids["sarah"]).__setattr__(gone, datetime.now(UTC))
            session.commit()

        r = client.patch(f"/api/users/{ids['mike']}", json={"seerr_user_id": 12})

        assert r.status_code == 200 and r.json()["seerr_user_id"] == 12
        with client.app.state.sessions() as session:
            assert session.get(User, ids["sarah"]).seerr_user_id == 0


@pytest.mark.usefixtures("overseerr_knows_every_account")
class TestUserUpdateEvents:
    """Rule 10: who changed which field of whose account is answerable from Activity."""

    @staticmethod
    def _events(client: TestClient) -> list[dict]:
        from shortlist.server.db.models import Event

        with client.app.state.sessions() as session:
            rows = session.query(Event).filter_by(scope="users.update").order_by(Event.id).all()
            messages = [dict(row.message) for row in rows]
        # Every change here is the owner's; the rest of the message is what each test compares.
        assert all(message.pop("actor")["account_id"] == OWNER_ID for message in messages)
        return messages

    def test_patch_user_writes_one_event_per_changed_field(self, client: TestClient):
        uid = _ids(client)["sarah"]
        was_enabled = next(u for u in client.get("/api/users").json() if u["id"] == uid)["enabled"]

        r = client.patch(
            f"/api/users/{uid}",
            json={
                "enabled": not was_enabled,
                "nickname": "Sal",
                "seerr_user_id": 12,
                "prefs": {"excluded_genres": ["Horror"]},
                "request_tag": "kids",
                "requested_by_tag": "12-x",
                "manage_sharing": False,
            },
        )

        assert r.status_code == 200
        events = sorted(self._events(client), key=lambda m: m["field"])
        assert events == [
            {"user_id": uid, "slug": "sarah", "field": "enabled", "before": was_enabled, "after": not was_enabled},
            {"user_id": uid, "slug": "sarah", "field": "manage_sharing", "before": True, "after": False},
            {"user_id": uid, "slug": "sarah", "field": "nickname", "before": "", "after": "Sal"},
            {"user_id": uid, "slug": "sarah", "field": "prefs.excluded_genres", "before": None, "after": ["Horror"]},
            {"user_id": uid, "slug": "sarah", "field": "request_tag", "before": "", "after": "kids"},
            {"user_id": uid, "slug": "sarah", "field": "requested_by_tag", "before": "", "after": "12-x"},
            {"user_id": uid, "slug": "sarah", "field": "seerr_user_id", "before": 0, "after": 12},
        ]

    def test_patch_user_writes_no_event_when_nothing_changed(self, client: TestClient):
        uid = _ids(client)["sarah"]
        assert client.patch(f"/api/users/{uid}", json={"seerr_user_id": 12, "nickname": "Sal"}).status_code == 200
        before = len(self._events(client))

        r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 12, "nickname": "Sal", "prefs": {}})

        assert r.status_code == 200
        assert len(self._events(client)) == before

    def test_releasing_a_departed_persons_overseerr_account_is_logged(self, client: TestClient):
        ids = _ids(client)
        client.patch(f"/api/users/{ids['sarah']}", json={"seerr_user_id": 12})
        with client.app.state.sessions() as session:
            session.get(User, ids["sarah"]).departed_at = datetime.now(UTC)
            session.commit()

        assert client.patch(f"/api/users/{ids['mike']}", json={"seerr_user_id": 12}).status_code == 200

        assert {
            "user_id": ids["sarah"],
            "slug": "sarah",
            "field": "seerr_user_id",
            "before": 12,
            "after": 0,
            "released_for": "mike",
        } in self._events(client)
        assert {"user_id": ids["mike"], "slug": "mike", "field": "seerr_user_id", "before": 0, "after": 12} in (
            self._events(client)
        )


def _seed_user_with_runs(session, slug: str, finished: datetime, *, account_id: int) -> None:
    """A user with two runs, the later of which finished a day before ``finished``."""
    from shortlist.server.db.models import Run, RunUser

    user = User(plex_account_id=account_id, username=slug, slug=slug)
    session.add(user)
    session.flush()
    for offset in (2, 1):
        run = Run(trigger="manual", status="ok", finished_at=finished - timedelta(days=offset))
        session.add(run)
        session.flush()
        session.add(RunUser(run_id=run.id, user_id=user.id, status="ok"))


class TestUsersListQueries:
    def test_the_list_reports_last_run_time_per_person(self, client: TestClient):
        finished = datetime(2026, 6, 1, 12, tzinfo=UTC)
        with client.app.state.sessions() as session:
            seeded = ("ann", "bob", "cy")
            for account_id, slug in enumerate(seeded, start=900000):
                _seed_user_with_runs(session, slug, finished, account_id=account_id)
            session.commit()

        users = {u["username"]: u for u in client.get("/api/users").json()}

        for slug in seeded:
            assert users[slug]["last_run_at"] == (finished - timedelta(days=1)).isoformat()
        for slug in ("sarah", "mike"):
            assert users[slug]["last_run_at"] is None

    def test_the_number_of_queries_does_not_grow_with_the_number_of_people(self, client: TestClient):
        from sqlalchemy import event

        engine = client.app.state.sessions.kw["bind"]
        finished = datetime(2026, 6, 1, 12, tzinfo=UTC)

        def statements_for_list() -> int:
            count = 0

            def bump(*_args) -> None:
                nonlocal count
                count += 1

            event.listen(engine, "before_cursor_execute", bump)
            try:
                assert client.get("/api/users").status_code == 200
            finally:
                event.remove(engine, "before_cursor_execute", bump)
            return count

        with client.app.state.sessions() as session:
            for i in range(1, 3):
                _seed_user_with_runs(session, f"few{i}", finished, account_id=900000 + i)
            session.commit()
        few = statements_for_list()
        with client.app.state.sessions() as session:
            for i in range(3, 30):
                _seed_user_with_runs(session, f"many{i}", finished, account_id=900000 + i)
            session.commit()

        assert statements_for_list() == few


SEERR_USERS = {
    "pageInfo": {"pages": 1, "pageSize": 100, "results": 2, "page": 1},
    "results": [
        {"id": 7, "plexId": None, "createdAt": "2026-03-04T05:06:07.000Z", "userType": 2, "permissions": 2},
        {"id": 8, "plexId": 4321, "createdAt": "2026-03-05T05:06:07.000Z", "userType": 1, "permissions": 2},
    ],
}


class TestChosenAccountIdentityOnSave:
    """Choosing an Overseerr account stores what identifies it, read from Overseerr at that moment."""

    @staticmethod
    def _connect(client: TestClient) -> None:
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("requests.overseerr.url", "http://seerr")
            store.set("requests.overseerr.apikey", "k")
            session.commit()

    @staticmethod
    def _sarah(client: TestClient) -> int:
        return next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")

    @staticmethod
    def _stored(client: TestClient, uid: int):
        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            return user.seerr_user_id, user.seerr_identity

    def test_choosing_an_account_stores_its_identity(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7})

        assert r.status_code == 200
        assert self._stored(client, uid) == (7, {"created_at": "2026-03-04T05:06:07.000Z", "plex_id": None})

    def test_choosing_when_overseerr_is_down_is_refused_and_nothing_saved(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(side_effect=httpx.ConnectError("refused"))
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7, "nickname": "Sal"})

        assert r.status_code == 502
        assert "Overseerr" in r.json()["detail"]
        assert self._stored(client, uid) == (0, None)
        assert next(u for u in client.get("/api/users").json() if u["id"] == uid)["nickname"] != "Sal"

    def test_choosing_an_account_overseerr_does_not_have_is_refused(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 99})

        assert r.status_code == 400
        assert "99" in r.json()["detail"]
        assert self._stored(client, uid) == (0, None)

    def test_choosing_without_overseerr_connected_is_refused(self, client: TestClient):
        r = client.patch(f"/api/users/{self._sarah(client)}", json={"seerr_user_id": 7})
        assert r.status_code == 409

    def test_clearing_the_choice_clears_the_identity(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with respx.mock:
            route = respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7})
            calls = route.call_count
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 0})

        assert r.status_code == 200
        assert route.call_count == calls  # clearing needs no read, so it works with Overseerr down
        assert self._stored(client, uid) == (0, None)

    def test_choosing_the_same_account_again_replaces_a_stale_identity(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            user.seerr_user_id = 7
            user.seerr_identity = {"created_at": "2020-01-01T00:00:00.000Z", "plex_id": None}
            session.commit()
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7})

        assert r.status_code == 200
        assert self._stored(client, uid) == (7, {"created_at": "2026-03-04T05:06:07.000Z", "plex_id": None})

    def test_choosing_the_same_account_again_with_overseerr_down_is_refused(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            user.seerr_user_id = 7
            user.seerr_identity = {"created_at": "2020-01-01T00:00:00.000Z", "plex_id": None}
            session.commit()
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(side_effect=httpx.ConnectError("refused"))
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7})

        assert r.status_code == 502
        assert self._stored(client, uid) == (7, {"created_at": "2020-01-01T00:00:00.000Z", "plex_id": None})

    def test_switching_to_another_account_stores_that_accounts_identity(self, client: TestClient):
        self._connect(client)
        uid = self._sarah(client)
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            client.patch(f"/api/users/{uid}", json={"seerr_user_id": 7})
            r = client.patch(f"/api/users/{uid}", json={"seerr_user_id": 8})

        assert r.status_code == 200
        assert self._stored(client, uid) == (8, {"created_at": "2026-03-05T05:06:07.000Z", "plex_id": 4321})

    def test_releasing_a_departed_holders_account_clears_their_identity(self, client: TestClient):
        self._connect(client)
        ids = {u["username"]: u["id"] for u in client.get("/api/users").json()}
        with respx.mock:
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=SEERR_USERS))
            client.patch(f"/api/users/{ids['sarah']}", json={"seerr_user_id": 7})
            with client.app.state.sessions() as session:
                session.get(User, ids["sarah"]).departed_at = datetime.now(UTC)
                session.commit()
            assert client.patch(f"/api/users/{ids['mike']}", json={"seerr_user_id": 7}).status_code == 200

        assert self._stored(client, ids["sarah"]) == (0, None)
        assert self._stored(client, ids["mike"])[0] == 7

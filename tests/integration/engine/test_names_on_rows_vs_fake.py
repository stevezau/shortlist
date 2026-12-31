"""`{user}` on Plex under `row.user_name` and "Name they see", and the renames a change of either queues."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from shortlist.engine.models import RowSpec
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows.requested import pattern_matches
from shortlist.server.db.models import Collection, User
from shortlist.server.services.people.person_changes import prepare_person_in_session
from shortlist.server.services.people.user_models import OwnerUserPatch
from shortlist.server.services.people.user_sync import rename_after_nickname
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.mutations import plan_settings_in_session
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import app_memory_sessions
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes

NOTES = {201: ("sarah", "Sal (Eric's mate)"), 203: ("jess", "Jay from work")}


@pytest.fixture
def sessions():
    with app_memory_sessions() as factory:
        with factory() as session:
            for account_id, (username, nickname) in NOTES.items():
                session.add(
                    User(
                        plex_account_id=account_id,
                        username=username,
                        slug=username,
                        nickname=nickname,
                        friendly_name=f"{username} (P)",
                        user_type="shared",
                        enabled=True,
                    )
                )
            session.add(
                Collection(
                    slug="gems", name="Gems", name_template="{user}'s gems", media="movie", build="per_person", size=8
                )
            )
            session.commit()
        yield factory


def _build(fakes, sessions, choice: str):
    """Deliver the row to both people as a run would name them, and return the server state."""
    state, pms_url, _tmdb = fakes
    plex, plextv = clients(state, pms_url)
    row = RowSpec(slug="gems", name_template="{user}'s gems", size=8, media="movie", description="Picked for {user}.")
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=8, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=[row], rows_defined=True),
    )
    with sessions() as session:
        SettingsStore(session).set_in_transaction("row.user_name", choice)
        session.commit()
        profiles = [ContextBuilder._profile(user, {}, choice) for user in session.query(User).order_by(User.id)]
    assert engine_run(ctx, profiles).ok
    app = SimpleNamespace(sessions=sessions, secrets=None, run_service=SimpleNamespace(build_context=lambda **_: ctx))
    return state, app, profiles


def _rows(state) -> dict[int, tuple[int, str, tuple[str, ...]]]:
    """account id -> (rating key, title without its marker, labels) of the one row it has."""
    found = {}
    for account_id in NOTES:
        marker = row_marker(account_id)
        mine = [(k, c) for k, c in state.collections.items() if c.title.endswith(marker)]
        assert len(mine) == 1, "one row each, never a second"
        key, collection = mine[0]
        found[account_id] = (key, collection.title.removesuffix(marker), tuple(sorted(collection.labels)))
    return found


def _titles(state) -> set[str]:
    return {title for _key, title, _labels in _rows(state).values()}


def test_with_username_chosen_no_private_name_reaches_plex(fakes, sessions):
    state, _app, _profiles = _build(fakes, sessions, "username")

    assert _titles(state) == {"sarah's gems", "jess's gems"}
    written = " ".join(f"{c.title} {c.summary}" for c in state.collections.values())
    assert not [note for note in ("Eric", "from work", "(P)") if note in written]
    assert "Picked for sarah." in written


def test_switching_the_setting_renames_each_row_in_place(fakes, sessions):
    state, app, _profiles = _build(fakes, sessions, "shortlist")
    before = _rows(state)
    assert _titles(state) == {"Sal (Eric's mate)'s gems", "Jay from work's gems"}

    with sessions() as session:
        mutation = plan_settings_in_session(session, None, {"row.user_name": "username"})
        SettingsStore(session).set_in_transaction("row.user_name", "username")
        session.commit()
    (step,) = [s for s in mutation.steps if s["kind"] == "user.nickname_rename"]
    assert asyncio.run(rename_after_nickname(app, step["payload"]["was_called"])) is None

    after = _rows(state)
    assert _titles(state) == {"sarah's gems", "jess's gems"}
    assert {a: (key, labels) for a, (key, _t, labels) in after.items()} == {
        a: (key, labels) for a, (key, _t, labels) in before.items()
    }


def test_a_typed_name_renames_that_persons_row_in_place(fakes, sessions):
    state, app, _profiles = _build(fakes, sessions, "username")
    before = _rows(state)

    with sessions() as session:
        sarah = session.query(User).filter_by(slug="sarah").one()
        mutation = prepare_person_in_session(session, sarah.id, OwnerUserPatch(shown_name="Sally"))
        sarah.shown_name = "Sally"
        session.commit()
    (step,) = mutation.steps
    assert asyncio.run(rename_after_nickname(app, step["payload"]["was_called"])) is None

    assert _titles(state) == {"Sally's gems", "jess's gems"}
    assert _rows(state)[201][0] == before[201][0]


@pytest.mark.parametrize(
    ("choice", "patch"),
    [("username", {"nickname": "Sal B"}), ("shortlist", {"shown_name": "Sal (Eric's mate)"})],
)
def test_a_name_change_that_moves_no_title_queues_nothing(sessions, choice, patch):
    with sessions() as session:
        SettingsStore(session).set_in_transaction("row.user_name", choice)
        session.flush()
        sarah = session.query(User).filter_by(slug="sarah").one()

        mutation = prepare_person_in_session(session, sarah.id, OwnerUserPatch(**patch))

    assert mutation.values
    assert mutation.steps == ()


def test_a_setting_that_moves_nobodys_name_queues_nothing(sessions):
    with sessions() as session:
        session.query(User).update({"shown_name": "Sam"})
        mutation = plan_settings_in_session(session, None, {"row.user_name": "username"})

    assert mutation.steps == ()


def test_the_request_tag_name_is_still_the_owners_name_for_them(sessions):
    with sessions() as session:
        people = [ContextBuilder._profile(user, {}, "username") for user in session.query(User)]

    matched = pattern_matches("Jay from work", "{name}", people)

    assert [p.username for p in matched] == ["jess"]

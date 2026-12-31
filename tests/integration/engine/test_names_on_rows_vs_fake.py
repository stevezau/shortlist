"""`{user}` on Plex under `row.user_name` and "Name they see", and the renames a change of either queues."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from shortlist.engine.models import RowSpec
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows.requested import pattern_matches
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Delivery, User
from shortlist.server.services.people.person_changes import prepare_person_in_session
from shortlist.server.services.people.user_models import OwnerUserPatch
from shortlist.server.services.people.user_sync import rename_after_nickname
from shortlist.server.services.rows.collection_reconcile import run_row_rename_from_plex
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.mutations import apply_settings_in_session, plan_settings_in_session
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


def _build(fakes, sessions, choice: str, *, slug: str = "gems", template: str = "{user}'s gems"):
    """Deliver the row to both people as a run would name them, and return the server state."""
    state, pms_url, _tmdb = fakes
    plex, plextv = clients(state, pms_url)
    # The default row has no name of its own: its title is the global template, or a person's override of it.
    name = "" if slug == DEFAULT_SLUG else template
    row = RowSpec(slug=slug, name_template=name, size=8, media="movie", description="Picked for {user}.")
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=8,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=[row],
            rows_defined=True,
            row_name_template=template,
        ),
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


def _record_deliveries(state, sessions, slug: str = "gems") -> dict[str, int]:
    """The ledger entries a server run would have written for what is on the fake now."""
    keys = {}
    with sessions() as session:
        for account_id, (username, _nickname) in NOTES.items():
            key, title, _labels = _rows(state)[account_id]
            session.add(
                Delivery(
                    collection_slug=slug,
                    user_slug=username,
                    library_key=str(state.collections[key].section_id),
                    rating_key=key,
                    title=title,
                )
            )
            keys[username] = key
        session.commit()
    return keys


def _new_name_and_new_template(sessions) -> None:
    """Both saved before either job runs, as two saves in quick succession leave them."""
    with sessions() as session:
        SettingsStore(session).set_in_transaction("row.user_name", "username")
        session.query(Collection).filter_by(slug="gems").one().name_template = "{user}'s finds"
        session.commit()


def _row_rename_job(app):
    return asyncio.run(
        run_row_rename_from_plex(
            app,
            slug="gems",
            build="per_person",
            new_template="{user}'s finds",
            old_template="{user}'s gems",
            scope="row.gems",
        )
    )


def _name_rename_job(app):
    return asyncio.run(rename_after_nickname(app, {"sarah": "Sal (Eric's mate)", "jess": "Jay from work"}))


@pytest.mark.parametrize(
    "jobs",
    [(_row_rename_job, _name_rename_job), (_name_rename_job, _row_rename_job)],
    ids=["row then name", "name then row"],
)
def test_a_new_name_and_a_new_template_queued_as_two_jobs_both_land_in_either_order(fakes, sessions, jobs):
    state, app, _profiles = _build(fakes, sessions, "shortlist")
    keys = _record_deliveries(state, sessions)
    _new_name_and_new_template(sessions)

    for job in jobs:
        job(app)

    assert _titles(state) == {"sarah's finds", "jess's finds"}
    assert {username: _rows(state)[account][0] for account, (username, _n) in NOTES.items()} == keys


@pytest.mark.parametrize("claim", ["by its title", "by its own ledger entry"])
def test_a_ledger_key_that_points_at_another_rows_collection_renames_nothing(fakes, sessions, claim):
    state, app, _profiles = _build(fakes, sessions, "shortlist")
    # The collections on the server are "extras"'s; "gems" has a ledger entry that wrongly names them.
    with sessions() as session:
        template = "{user}'s gems" if claim == "by its title" else "{user}'s extras"
        session.add(
            Collection(slug="extras", name="Extras", name_template=template, media="movie", build="per_person", size=8)
        )
        session.commit()
    _record_deliveries(state, sessions)
    if claim == "by its own ledger entry":
        _record_deliveries(state, sessions, slug="extras")
    before = _rows(state)
    with sessions() as session:
        session.query(Collection).filter_by(slug="gems").one().name_template = "{user}'s finds"
        session.commit()

    asyncio.run(
        run_row_rename_from_plex(
            app,
            slug="gems",
            build="per_person",
            new_template="{user}'s finds",
            old_template="{user}'s old",
            scope="row.gems",
        )
    )

    assert _rows(state) == before


def _only_the_default_row(sessions, *, template: str, own_name_for_sarah: str | None = None) -> None:
    with sessions() as session:
        session.query(Collection).delete()
        session.add(Collection(slug=DEFAULT_SLUG, name="Picked", media="movie", build="per_person", size=8))
        SettingsStore(session).set_in_transaction("row.name_template", template)
        if own_name_for_sarah:
            session.query(User).filter_by(slug="sarah").one().prefs = {"row_name_tpl": own_name_for_sarah}
        session.commit()


def _save_and_run(app, sessions, values: dict) -> None:
    """One save of Settings, then its follow-up steps in the order they were queued."""
    with sessions() as session:
        mutation = plan_settings_in_session(session, None, values)
        apply_settings_in_session(session, None, mutation)
        session.commit()
    for step in mutation.steps:
        if step["kind"] == "row.rename":
            asyncio.run(run_row_rename_from_plex(app, **step["payload"]))
        else:
            assert step["kind"] == "user.nickname_rename"
            asyncio.run(rename_after_nickname(app, step["payload"]["was_called"]))


def test_one_save_of_the_row_name_and_the_choice_renames_each_row_once(fakes, sessions):
    template = "{user}'s gems"
    _only_the_default_row(sessions, template=template)
    state, app, _profiles = _build(fakes, sessions, "shortlist", slug=DEFAULT_SLUG, template=template)
    before = _rows(state)

    _save_and_run(app, sessions, {"row.name_template": "{user}'s finds", "row.user_name": "username"})

    assert _titles(state) == {"sarah's finds", "jess's finds"}
    assert {a: key for a, (key, _t, _l) in _rows(state).items()} == {a: key for a, (key, _t, _l) in before.items()}


def test_one_save_of_the_language_and_the_choice_renames_each_row_once(fakes, sessions):
    # No ready-made name carries `{user}`, so only a person's own name for the row puts one beside a translation.
    template = "✨ {library_name} Picked for You"
    _only_the_default_row(sessions, template=template, own_name_for_sarah="{user}'s own")
    state, app, _profiles = _build(fakes, sessions, "shortlist", slug=DEFAULT_SLUG, template=template)
    before = _rows(state)

    _save_and_run(app, sessions, {"row.language": "fr", "row.user_name": "username"})

    titles = {account: title for account, (_k, title, _l) in _rows(state).items()}
    assert titles[201] == "sarah's own"
    assert titles[203] != before[203][1] and "Picked for You" not in titles[203]
    assert {a: key for a, (key, _t, _l) in _rows(state).items()} == {a: key for a, (key, _t, _l) in before.items()}


def test_a_persons_own_name_for_the_row_is_renamed_when_the_rows_name_has_no_user_in_it(fakes, sessions):
    _only_the_default_row(sessions, template="Gems", own_name_for_sarah="{user}'s own")
    state, app, _profiles = _build(fakes, sessions, "shortlist", slug=DEFAULT_SLUG, template="Gems")
    assert _titles(state) == {"Sal (Eric's mate)'s own", "Gems"}

    _save_and_run(app, sessions, {"row.user_name": "username"})

    assert _titles(state) == {"sarah's own", "Gems"}


def test_a_server_with_hundreds_of_people_can_still_change_the_choice(sessions):
    with sessions() as session:
        session.add_all(
            User(plex_account_id=1000 + n, username=f"p{n}", slug=f"p{n}", nickname=f"N{n}", user_type="shared")
            for n in range(600)
        )
        session.flush()
        mutation = plan_settings_in_session(session, None, {"row.user_name": "username"})

    (step,) = mutation.steps
    assert len(step["payload"]["was_called"]) == 600 + len(NOTES)

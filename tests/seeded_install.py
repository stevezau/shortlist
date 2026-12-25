"""What the setup wizard would have stored for the fake Plex server, for tests that start past it."""

from __future__ import annotations

from sqlalchemy.orm import Session

from shortlist.server.db.models import Server, User
from shortlist.server.settings_store import SettingsStore
from tests.fakes.fake_plex import FakePlexState

OWNER_ACCOUNT_ID = FakePlexState.owner_account_id


def seed_install(
    session: Session, store: SettingsStore, state: FakePlexState, *, plex_token: str, tmdb_key: str
) -> None:
    """Link the fake server, mark setup done and add the people on it, all enabled. The caller commits."""
    store.set("plex.url", state.pms_url)
    store.set("plex.token", plex_token)
    store.set("tmdb.apikey", tmdb_key)
    store.set("setup.completed", True)
    session.add(Server(machine_id=state.machine_id, url=state.pms_url, owner_account_id=OWNER_ACCOUNT_ID))
    for user in state.users.values():
        session.add(
            User(
                plex_account_id=user.id,
                username=user.username,
                slug=user.username.lower(),
                user_type="managed" if user.home else "shared",
                # BOTH flags, because the product's skip needs both (`privacy.py`, and
                # `context_builder.enabled_profiles`): plex.tv sets `restricted=1` for every Plex Home
                # account, preset or not, and only the preset says which. A seed that dropped either one
                # would build the profiled account a row like anyone else, a roster the product cannot
                # produce.
                restricted=user.home,
                restriction_profile=user.restriction_profile,
                enabled=True,
            )
        )

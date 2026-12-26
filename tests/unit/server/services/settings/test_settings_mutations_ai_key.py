"""The saved AI key follows its provider and server address, whichever door changes them."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from shortlist.server.services.settings.mutations import prepare_settings_in_session
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore


@pytest.fixture
def session(seeded_session: Session, tmp_path: Path) -> tuple[Session, SecretBox]:
    db = seeded_session
    store = SettingsStore(db, SecretBox(tmp_path))
    store.set("curator.provider", "openai_compatible")
    store.set("curator.openai_base_url", "http://llm.example/v1")
    store.set("curator.api_key", "made-up-key")
    return db, SecretBox(tmp_path)


@pytest.mark.parametrize(
    ("values", "resets"),
    [
        ({"curator.provider": "openai"}, ()),
        ({"curator.openai_base_url": "http://elsewhere.example/v1"}, ()),
        ({}, ("curator.provider",)),
    ],
)
def test_moving_the_destination_without_a_key_clears_it(session, values: dict, resets: tuple[str, ...]) -> None:
    db, box = session

    mutation = prepare_settings_in_session(db, box, values, resets=resets)

    assert mutation.values["curator.api_key"] == ""
    assert mutation.changed["curator.api_key"] == {"from": "<redacted>", "to": "cleared"}


def test_resetting_the_address_of_a_local_provider_is_refused_rather_than_moving_the_key(session) -> None:
    db, box = session

    with pytest.raises(HTTPException, match="server URL"):
        prepare_settings_in_session(db, box, {}, resets=("curator.openai_base_url",))


@pytest.mark.parametrize(
    "values",
    [
        {"curator.provider": "openai_compatible"},
        {"curator.openai_base_url": "http://llm.example/v1/"},
        {"curator.provider": "openai", "curator.api_key": "another-made-up-key"},
    ],
)
def test_the_same_destination_or_a_new_key_keeps_one(session, values: dict) -> None:
    db, box = session

    mutation = prepare_settings_in_session(db, box, values)

    assert mutation.values.get("curator.api_key") != ""

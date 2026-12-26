"""A password stored inside a service address is never copied into the audit log."""

from __future__ import annotations

import pytest

from shortlist.server.services.settings.validation import FETCHED_URL_KEYS, SECRET_KEYS, audit_change


@pytest.mark.parametrize("key", [k for k in FETCHED_URL_KEYS if k not in SECRET_KEYS])
def test_the_audit_entry_names_the_address_without_its_credentials(key: str):
    entry = audit_change(key, "http://sarah:hunter2@radarr.lan:7878/base", " http://:s3cret@[::1]:80 ")

    assert entry == {"from": "http://radarr.lan:7878/base", "to": "http://[::1]:80"}


def test_an_address_without_credentials_is_recorded_as_typed():
    entry = audit_change("plex.url", "http://plex:32400", "")

    assert entry == {"from": "http://plex:32400", "to": ""}

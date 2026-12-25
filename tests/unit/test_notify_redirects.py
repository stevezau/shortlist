"""The webhook sender never follows a redirect: it is how a checked address reaches an unchecked one."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import notify
from shortlist.server.services.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine


def test_a_redirect_is_reported_as_a_failure_and_never_followed(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as session:
        store = SettingsStore(session, SecretBox(tmp_path))
        store.set("notify.webhook.enabled", True)
        store.set("notify.webhook.url", "https://hooks.example.test/in")

        with respx.mock(assert_all_called=False) as router:
            router.post("https://hooks.example.test/in").mock(
                return_value=httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
            )
            target = router.route(url="http://169.254.169.254/latest").mock(return_value=httpx.Response(200))

            with pytest.raises(notify.NotifyFailed):
                notify.deliver(store, {"id": "x", "severity": "info", "title": "t", "body": "b"})

        assert not target.called

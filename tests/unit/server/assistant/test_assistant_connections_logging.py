"""A failed saved-service check is logged, so its cause can be found."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from shortlist.server.db.models import Setting
from shortlist.server.settings_store import SettingsStore
from tests.log_support import captured_messages
from tests.unit.server.assistant.assistant_connections_support import connections, principal  # noqa: F401


def test_a_failed_service_check_logs_the_service_and_error_type_only(connections, principal, monkeypatch):
    with connections.state.sessions() as session:
        session.add(Setting(key="tmdb.apikey", value={"v": "made-up"}))
        session.commit()

    def broken(service, get):
        raise TimeoutError("http://private.test/?apikey=never-log-this")

    monkeypatch.setattr("shortlist.server.assistant.connections.probe_read_only_connection", broken)
    stored = SettingsStore.get
    # Only the service's own key: the grant check reads other settings on the way, and they keep their real shape.
    monkeypatch.setattr(
        "shortlist.server.assistant.connections.SettingsStore.get",
        lambda self, key, default=None: "made-up" if key == "tmdb.apikey" else stored(self, key, default),
    )
    with captured_messages() as lines:
        result = connections.check(principal, "tmdb")

    assert result.data["ok"] is False
    assert any("tmdb connection check failed (TimeoutError)" in line for line in lines)
    assert not any("never-log-this" in line for line in lines)

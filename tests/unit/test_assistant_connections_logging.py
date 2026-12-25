"""A failed saved-service check is logged, so its cause can be found."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from dataclasses import replace

from loguru import logger

from shortlist.server.assistant_auth.models import AssistantGrant
from shortlist.server.db.models import Setting
from tests.unit.test_assistant_connections import connections, principal  # noqa: F401


def test_a_failed_service_check_logs_the_service_and_error_type_only(connections, principal, monkeypatch):
    with connections.state.sessions() as session:
        session.add(Setting(key="tmdb.apikey", value={"v": "made-up"}))
        session.commit()

    granted = replace(
        principal,
        constraints=replace(principal.constraints, destination_ids=frozenset({"https://api.themoviedb.org/3"})),
    )
    with connections.state.sessions() as session:
        session.get(AssistantGrant, principal.grant_id).constraints = granted.constraints.as_dict()
        session.commit()

    def broken(service, get):
        raise TimeoutError("http://private.test/?apikey=never-log-this")

    monkeypatch.setattr("shortlist.server.assistant.connections.probe_read_only_connection", broken)
    monkeypatch.setattr("shortlist.server.assistant.connections.SettingsStore.get", lambda self, key: "made-up")
    lines = []
    sink = logger.add(lines.append, level="WARNING")
    try:
        result = connections.check(granted, "tmdb")
    finally:
        logger.remove(sink)

    assert result.data["ok"] is False
    assert any("tmdb connection check failed (TimeoutError)" in line for line in lines)
    assert not any("never-log-this" in line for line in lines)

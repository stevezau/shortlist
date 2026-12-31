"""Assistant discovery must enforce scope before returning configuration or identities."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from dataclasses import replace

import pytest

from shortlist.server.assistant_auth import Capability
from shortlist.server.catalogs.settings import get_setting_definition
from shortlist.server.catalogs.templates import ROW_FIELD_DEFINITIONS, ROW_INPUT_DEFAULTS
from shortlist.server.db.models import Collection, Setting, Theme, ThemeHistory
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.assistant.assistant_discovery_support import principal, service  # noqa: F401


def test_directory_returns_all_people_without_grant_person_filtering(service, principal):
    result = service.people(principal, limit=10, offset=0)
    assert [item["id"] for item in result.data["items"]] == [1, 2]
    assert "prefs" not in result.model_dump_json()


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("hub_anchor", {"1": {"row": "private", "before": False, "top": False, "enabled": True}}),
        ("avoid_rows", ["private"]),
        ("ai_instructions", {"mode": "add", "text": "Prefer quiet comedies."}),
        ("ai_paused", True),
    ],
)
def test_a_row_reads_back_its_persisted_editable_values(service, principal, field, expected):
    """An assistant can inspect saved values before proposing a preserving edit."""
    with service.state.sessions() as session:
        row = session.get(Collection, 1)
        row.hub_anchor = {"1": {"row": "private", "before": False, "top": False, "enabled": True}}
        row.avoid_rows = ["private"]
        row.prompt = {"mode": "add", "text": "Prefer quiet comedies."}
        row.ai_paused = True
        session.commit()
    result = service.row(principal, 1)

    assert result.data["fields"][field] == expected
    assert field not in result.data.get("redacted_fields", {})


def test_a_reference_to_a_deleted_row_is_redacted_as_a_whole_field(service, principal):
    """A partial configuration must not masquerade as a safe replacement value."""
    with service.state.sessions() as session:
        session.get(Collection, 1).hub_anchor = {
            "1": {"row": "allowed", "before": False, "top": False, "enabled": True},
            "2": {"row": "deleted", "before": False, "top": False, "enabled": True},
        }
        session.commit()

    result = service.row(principal, 1)

    assert "hub_anchor" not in result.data["fields"]
    assert result.data["redacted_fields"]["hub_anchor"]
    assert result.warnings


def test_configuration_returns_one_group_and_only_secret_presence(service, principal):
    result = service.configuration(principal, "metadata")
    text = result.model_dump_json()
    assert "never-export" not in text
    assert "api.token" not in text
    assert "tmdb.apikey" in text
    assert result.data["values"]["tmdb.apikey"]["configured"] is True


@pytest.mark.parametrize("stored", ["bare string", ["a list"], 7, {"wrong": "shape"}], ids=type)
def test_a_secret_row_of_the_wrong_shape_reads_as_not_configured(service, principal, stored):
    with service.state.sessions() as session:
        session.get(Setting, "tmdb.apikey").value = stored
        session.commit()

    result = service.configuration(principal, "metadata")

    assert result.data["values"]["tmdb.apikey"]["configured"] is False


def test_configuration_never_returns_a_password_inside_a_service_address(service, principal):
    with service.state.sessions() as session:
        session.add(Setting(key="plex.url", value={"v": "http://someone:never-export@plex:32400"}))
        session.commit()
    group = get_setting_definition("plex.url").group.value

    result = service.configuration(principal, group)

    assert result.data["values"]["plex.url"]["value"] == "http://plex:32400"
    assert "never-export" not in result.model_dump_json()


@pytest.mark.parametrize("key", ["email.template", "email.asked_template", "email.arrived_template"])
def test_configuration_summarises_the_email_template(service, principal, key):
    revisions = []
    for text in ("<p>PRIVATE-ONE</p>", "<p>PRIVATE-TWO</p>"):
        with service.state.sessions() as session:
            SettingsStore(session, service.state.secrets).set(key, text)

        result = service.configuration(principal, "notifications")

        assert result.data["values"][key]["value"] == "18 characters"
        assert "PRIVATE" not in result.model_dump_json()
        revisions.append(result.data["revision"])
    assert revisions[0] != revisions[1]


def test_an_unknown_configuration_group_is_refused(service, principal):
    with pytest.raises(ValueError, match="unknown settings group"):
        service.configuration(principal, "made-up")


def test_the_starting_points_are_named_in_the_language_rows_are_named_in(service, principal):
    with service.state.sessions() as session:
        session.add(Setting(key="row.language", value={"v": "da"}))
        session.commit()

    names = {item["id"]: item["values"]["name"] for item in service.templates(principal).data["items"]}

    assert names["popular-here"] == "👥 Populært på denne server: {library_name}"


def test_template_discovery_has_precise_row_input_metadata(service, principal):
    """Keep LLM discovery precise enough to construct a valid row plan.

    This reads the public discovery result and anchors fields whose null defaults
    would otherwise conceal their actual input type, along with the nested
    objects used by the MCP row workflow.
    """
    result = service.templates(principal)
    definitions = result.data["field_definitions"]

    assert set(definitions) == set(ROW_INPUT_DEFAULTS) | {"ai_paused"}
    assert "defer_rename" not in definitions
    assert definitions["theme_id"]["anyOf"] == [{"type": "integer"}, {"type": "null"}]
    assert definitions["theme_id"]["default"] is None
    assert "ordinary row" in definitions["theme_id"]["description"]
    assert definitions["watched_pct"]["anyOf"] == [
        {"maximum": 1.0, "minimum": 0.0, "type": "number"},
        {"type": "null"},
    ]
    assert definitions["req_auto_send"]["anyOf"] == [{"type": "boolean"}, {"type": "null"}]
    assert definitions["req_preferred_languages"]["anyOf"] == [
        {"items": {"type": "string"}, "maxItems": 50, "type": "array"},
        {"type": "null"},
    ]
    assert definitions["ai_paused"]["type"] == "boolean"
    assert definitions["ai_paused"]["default"] is False
    assert definitions["ai_paused"]["effects"]["true"] == "prevents recurring provider top-ups"

    poster = definitions["poster"]
    assert poster["properties"]["mode"]["enum"] == ["", "ai", "text", "upload"]
    assert poster["properties"]["title"]["maxLength"] == 120
    assert "no AI" in poster["description"]
    anchor = definitions["hub_anchor"]["additionalProperties"]
    assert anchor["properties"]["anchor"] == {"default": "", "maxLength": 255, "title": "Anchor", "type": "string"}
    assert anchor["properties"]["enabled"]["default"] is True
    instructions = definitions["ai_instructions"]["properties"]
    assert instructions["mode"]["enum"] == ["add", "default", "own"]
    assert instructions["text"]["maxLength"] == 2000
    assert result.data["creation_defaults"] == {
        "enabled": False,
        "schedule_active": False,
        "stored_schedule": "30 3 * * *",
        "supplied_values_override_template_defaults": True,
        "description": "A planned row is inactive until explicitly enabled; supplied values replace template defaults.",
    }


def test_row_access_does_not_export_personal_theme_history(service, principal):
    from shortlist.server.db.models import utcnow

    with service.state.sessions() as session:
        session.add_all(
            [
                Theme(id=1, slug="personal", name="Private history theme"),
                Theme(id=2, slug="unused", name="Unused editorial theme"),
            ]
        )
        session.flush()
        session.add(ThemeHistory(collection_id=1, user_id=1, theme_id=1, state="current", started_at=utcnow()))
        session.commit()
    result = service.themes(principal)
    assert [item["id"] for item in result.data["items"]] == [2]
    with pytest.raises(PermissionError):
        service.theme(principal, 1)
    allowed = replace(principal, capabilities=principal.capabilities | {Capability.HISTORY_EXPORT})
    assert service.theme(allowed, 1).data["name"] == "Private history theme"


def test_instance_workflow_reflects_effective_oauth_scope_within_manage_role(service, principal):
    limited_token = replace(principal, capabilities=frozenset({Capability.INSTANCE_READ}))
    data = service.instance(limited_token).data
    assert data["access_role"] == "manage"
    assert data["workflow"] == ["discover", "read"]


def test_every_row_field_is_described_for_assistants():
    assert [name for name, definition in ROW_FIELD_DEFINITIONS.items() if not definition.get("description")] == []

"""The owner's own email template through the API: saving it, its earlier versions, the preview and the AI."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from shortlist.server.api import email_template as ask_api
from shortlist.server.auth import CSRF_HEADER
from shortlist.server.catalogs import get_setting_definition
from shortlist.server.db.models import Event
from shortlist.server.services.agents.owner_ai import NoOwnerAI
from shortlist.server.services.email import template_ai
from shortlist.server.services.email.message import Design
from shortlist.server.services.email.template import TITLE_VALUES, VALUES, check
from shortlist.server.services.email.template_starter import starter
from shortlist.server.settings_store import EMAIL_TEMPLATE_VERSIONS_KEY, SettingsStore

OWN = "<html><body><h1>OWN {{ headline }}</h1></body></html>"


def numbered(n: int) -> str:
    return f"<p>version {n} {{{{ headline }}}}</p>"


def save(client, **values):
    return client.put("/api/settings", json={"values": {key.replace("_", ".", 1): v for key, v in values.items()}})


def held(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def versions(client) -> list[str]:
    return [version["template"] for version in client.get("/api/email/template").json()["versions"]]


def person(client) -> int:
    return client.get("/api/users").json()[0]["id"]


def preview(client, **draft) -> dict:
    response = client.post("/api/email/preview", json={"user_id": person(client), **draft})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_template_with_a_problem_is_refused_in_its_own_words(client):
    refused = save(client, email_template="<p>\n{{ titel }}</p>")

    assert refused.status_code == 422
    assert refused.json()["detail"] == "Line 2: There is no “titel”."
    assert held(client, "email.template") == ""


@pytest.mark.parametrize(
    "values",
    [
        {"email_template_mode": "own"},
        {"email_template_mode": "own", "email_template": "  \n"},
    ],
)
def test_own_mode_needs_a_template(client, values):
    refused = save(client, **values)

    assert (refused.status_code, refused.json()["detail"]) == (422, "Write a template first, or choose Standard.")


def test_own_mode_is_judged_on_what_would_be_saved(client):
    assert save(client, email_template=OWN).status_code == 200
    assert save(client, email_template_mode="own").status_code == 200

    emptied = save(client, email_template="")
    reset = client.put("/api/settings", json={"values": {}, "resets": ["email.template"]})

    assert (emptied.status_code, reset.status_code) == (422, 422)
    assert held(client, "email.template") == OWN
    assert save(client, email_template="", email_template_mode="standard").status_code == 200


def test_ten_earlier_versions_are_kept_newest_first_and_no_settings_answer_holds_them(client):
    for n in range(13):
        assert save(client, email_template=numbered(n)).status_code == 200
    save(client, email_template=numbered(12))
    save(client, email_from_name="Films")

    assert versions(client) == [numbered(n) for n in range(11, 1, -1)]
    saved_at = client.get("/api/email/template").json()["versions"][0]["saved_at"]
    assert datetime.fromisoformat(saved_at).utcoffset().total_seconds() == 0
    assert EMAIL_TEMPLATE_VERSIONS_KEY not in client.get("/api/settings").json()
    assert client.put("/api/settings", json={"values": {EMAIL_TEMPLATE_VERSIONS_KEY: []}}).status_code == 422


def test_the_newest_version_is_not_kept_twice_and_a_refused_save_keeps_none(client):
    save(client, email_template=numbered(1))
    save(client, email_template=numbered(2))
    save(client, email_template="")  # keeps 2
    save(client, email_template=numbered(2))  # nothing to keep: it was empty
    save(client, email_template=numbered(3))  # 2 is the newest already

    refused = save(client, email_template="{{ nothing }}")

    assert refused.status_code == 422
    assert versions(client) == [numbered(2), numbered(1)]


def test_the_log_holds_the_length_of_a_template_and_never_its_text(client):
    save(client, email_template=numbered(1))
    save(client, email_template="<p>secret words " + "x" * 5300 + "</p>")
    client.put("/api/settings", json={"values": {}, "resets": ["email.template"]})

    with client.app.state.sessions() as session:
        events = [event.message for event in session.query(Event).filter_by(scope="settings.change").order_by(Event.id)]

    assert [event["changed"]["email.template"]["to"] for event in events] == [
        f"{len(numbered(1)):,} characters",
        "5,320 characters",
        "0 characters",
    ]
    assert "secret words" not in str(events) and "version 1" not in str(events)


def test_an_assistant_may_write_neither_setting():
    for key in ("email.template_mode", "email.template"):
        assert get_setting_definition(key).assistant_writable is False, key


def test_what_the_editor_starts_from_uses_the_saved_look(client):
    save(client, email_style="dark", email_button_color="#123456")

    answer = client.get("/api/email/template").json()

    check(answer["starter"])
    assert "background:#123456" in answer["starter"]
    assert [v["name"] for v in answer["values"]] == [v.name for v in VALUES]
    assert [v["name"] for v in answer["title_values"]] == [v.name for v in TITLE_VALUES]
    assert answer["values"][0]["description"] == VALUES[0].description
    assert answer["versions"] == []


def test_what_the_editor_starts_from_is_laid_out_like_the_saved_standard_email(client):
    save(client, email_descriptions=True)
    described = client.get("/api/email/template").json()["starter"]
    save(client, email_descriptions=False)

    assert 'width="106"' in described
    assert 'width="64"' in client.get("/api/email/template").json()["starter"]


def test_what_the_editor_starts_from_takes_a_look_that_is_not_saved(client):
    save(client, email_style="light", email_button_color="#123456", email_request_button_color="#654321")
    look = {"style": "dark", "button_color": "", "request_button_color": "#00aa66", "image_position": "right"}

    started = client.get("/api/email/template", params=look | {"descriptions": True}).json()["starter"]

    design = Design("dark", "", image_position="right", request_button_color="#00aa66")
    assert started == starter(design, descriptions=True)
    assert held(client, "email.style") == "light"


@pytest.mark.parametrize("look", [{"style": "pink"}, {"button_color": "red;x"}, {"image_position": "top"}])
def test_a_look_that_could_not_be_saved_is_refused(client, look):
    assert client.get("/api/email/template", params=look).status_code == 422


def test_the_preview_draws_an_unsaved_template_with_a_stop_link_that_stops_nobody(client):
    save(client, email_public_url="https://shortlist.example.com")

    built = preview(client, template_mode="own", template=OWN)

    assert "OWN " in built["html"]
    assert 'href="#stop"' in built["html"]
    assert built["template_problem"] is None
    assert preview(client)["template_problem"] is None
    assert "OWN " not in preview(client)["html"]


@pytest.mark.parametrize(
    ("source", "added"),
    [(OWN, True), ('<body><a href="{{ stop_link }}">stop</a></body>', False)],
)
def test_the_preview_says_when_it_added_the_stop_line(client, source, added):
    save(client, email_public_url="https://shortlist.example.com")

    assert preview(client, template_mode="own", template=source)["stop_line_added"] is added
    assert preview(client, template=source)["stop_line_added"] is False


def test_the_preview_adds_no_stop_line_to_speak_of_without_a_public_address(client):
    assert preview(client, template_mode="own", template=OWN)["stop_line_added"] is False


def test_the_preview_shows_the_standard_email_when_the_template_fails_for_this_person(client):
    save(client, email_public_url="https://shortlist.example.com")
    name = client.get("/api/users").json()[0]["display_name"]
    # The check's made-up person is "Sam", so this passes it and fails for the real one.
    source = f'<body>{{% if user == "{name}" %}}{{{{ headline + 1 }}}}{{% endif %}}</body>'
    standard = preview(client)

    built = preview(client, template_mode="own", template=source)

    assert built["html"] == standard["html"]
    assert built["template_problem"]["refused"] is False
    assert built["template_problem"]["message"].startswith("This line cannot be filled in.")
    assert built["stop_line_added"] is False


@pytest.mark.parametrize(
    ("source", "line", "message"),
    [
        ("<p>\n{% set x = 1 %}</p>", 2, "A template cannot set a value of its own. Take {% set %} out."),
        ("<p title={{ user }}>x</p>", None, 'Put quotes around every value inside a tag, like alt="{{ t.title }}".'),
        ("x" * 100_001, None, "The template is too long. The most is 100,000 characters."),
        ("", None, "Write a template first, or choose Standard."),
    ],
)
def test_the_preview_answers_a_template_problem_with_no_page(client, source, line, message):
    built = preview(client, template_mode="own", template=source)

    assert built["html"] == ""
    assert built["template_problem"] == {"line": line, "message": message, "refused": True}
    assert not built["stop_line_added"]
    assert built["subject"]


def test_a_test_email_takes_no_account_or_address_and_knows_its_person(client):
    for field in ("from_address", "to", "server"):
        refused = client.post("/api/email/test", json={"user_id": person(client), field: "x@example.com"})
        assert refused.status_code == 422, field

    unknown = client.post("/api/email/test", json={"user_id": 9999})

    assert unknown.status_code == 404
    assert client.post("/api/email/test").json()["message"].startswith("Connect your email account first")


def stub_ai(monkeypatch, change):
    curator = object()
    monkeypatch.setattr(ask_api, "owner_curator", lambda state: curator)
    monkeypatch.setattr(template_ai, "change", change)
    return curator


def ask(client, **body):
    return client.post("/api/email/template/ask", json={"template": OWN, "change": "Blue", **body})


def never_asked(*args, **kwargs):
    raise AssertionError("the AI was asked")


def test_the_ai_changes_the_template_and_saves_nothing(client, monkeypatch):
    asked = []

    def change(curator, template, wanted, *, email):
        asked.append((curator, template, wanted, email))
        return template_ai.Changed("<p>new</p>", "Made it blue.")

    curator = stub_ai(monkeypatch, change)

    answer = ask(client)

    assert answer.json() == {"template": "<p>new</p>", "said": "Made it blue."}
    assert asked == [(curator, OWN, "Blue", "picks")]
    assert held(client, "email.template") == ""


def test_the_ai_says_why_it_could_not(client, monkeypatch):
    def change(curator, template, wanted, *, email):
        raise template_ai.TemplateAIError("The AI changed nothing. Say it another way.")

    stub_ai(monkeypatch, change)

    refused = ask(client)

    assert (refused.status_code, refused.json()["detail"]) == (422, "The AI changed nothing. Say it another way.")


def test_without_an_ai_it_says_so(client, monkeypatch):
    def none(state):
        raise NoOwnerAI("Connect one.")

    monkeypatch.setattr(ask_api, "owner_curator", none)

    refused = ask(client)

    assert (refused.status_code, refused.json()["detail"]) == (409, "Connect one.")


@pytest.mark.parametrize("body", [{"template": "x" * 100_001}, {"change": ""}, {"change": "x" * 1001}])
def test_what_is_asked_has_limits(client, monkeypatch, body):
    stub_ai(monkeypatch, never_asked)

    assert ask(client, **body).status_code == 422


def test_only_the_owners_browser_may_ask_the_ai(client: TestClient, monkeypatch):
    stub_ai(monkeypatch, never_asked)

    token = client.post("/api/system/api-token").json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}
    by_token = client.post("/api/email/template/ask", json={"template": "", "change": "x"}, headers=bearer)
    del client.headers[CSRF_HEADER]
    forged = ask(client)
    client.cookies.clear()
    signed_out = ask(client)

    assert (by_token.status_code, forged.status_code) == (403, 403)
    assert signed_out.status_code in (401, 403)

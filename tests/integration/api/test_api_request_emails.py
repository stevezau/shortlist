"""The two emails about a request through the API: their settings, previews, tests, starters and versions."""

from __future__ import annotations

import pytest

from shortlist.server.api import email_template as ask_api
from shortlist.server.catalogs import get_setting_definition
from shortlist.server.db.models import Event
from shortlist.server.services.email import template_ai
from shortlist.server.services.email.template import check
from shortlist.server.settings_store import EMAIL_TEMPLATES, SettingsStore

BOTH = pytest.mark.parametrize("kind", ["asked", "arrived"])
NAMES = {"asked": "We got your request", "arrived": "Ready to watch"}
OWN = "<html><body><h1>OWN {{ headline }}</h1></body></html>"


def save(client, **values):
    return client.put("/api/settings", json={"values": {key.replace("_", ".", 1): v for key, v in values.items()}})


def held(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def post(client, what: str, kind: str, own: dict | None = None, **draft):
    user_id = client.get("/api/users").json()[0]["id"]
    body = {"user_id": user_id, "email": kind, "own": own or {}, **draft}
    return client.post(f"/api/email/requests/{what}", json=body)


@BOTH
def test_the_preview_draws_what_is_not_saved_beside_the_standard_words(client, kind):
    own = {"subject": "About {title}", "heading": "Typed", "template_mode": "own", "template": OWN}

    built = post(client, "preview", kind, own, style="dark").json()

    assert (built["subject"], built["heading"]) == ("About A sample film", "Typed")
    assert "OWN Typed" in built["html"] and built["template_problem"] is None
    assert "A sample film" in built["standard_subject"] and "Watchlist" in built["standard_text"]
    assert built["standard_heading"] and built["standard_button"] == "Watch on Plex"
    assert held(client, f"email.{kind}_heading") == ""


@BOTH
def test_a_mistake_in_a_template_is_named_by_line_and_never_saved(client, kind):
    source = "<p>\n{{ titel }}</p>"

    built = post(client, "preview", kind, {"template_mode": "own", "template": source}).json()
    refused = save(client, **{f"email_{kind}_template": source})

    assert built["template_problem"] == {"line": 2, "message": "There is no “titel”.", "refused": True}
    # There are three templates it could mean, so the refusal says which.
    assert (refused.status_code, refused.json()["detail"]) == (
        422,
        f"“{NAMES[kind]}” template, line 2: There is no “titel”.",
    )


@BOTH
def test_own_mode_needs_that_emails_own_template(client, kind):
    save(client, email_template=OWN)

    refused = save(client, **{f"email_{kind}_template_mode": "own"})

    wrong = f"Write a template for “{NAMES[kind]}” first, or choose Standard."
    assert (refused.status_code, refused.json()["detail"]) == (422, wrong)
    assert save(client, **{f"email_{kind}_template_mode": "own", f"email_{kind}_template": OWN}).status_code == 200


def test_each_email_keeps_its_own_earlier_versions(client):
    templates = {"picks": "email_template", "asked": "email_asked_template", "arrived": "email_arrived_template"}
    for email, setting in templates.items():
        save(client, **{setting: f"<p>{email} 1</p>"})
        save(client, **{setting: f"<p>{email} 2</p>"})

    for email, keys in EMAIL_TEMPLATES.items():
        answer = client.get("/api/email/template", params={"email": email}).json()
        assert [version["template"] for version in answer["versions"]] == [f"<p>{email} 1</p>"]
        assert keys.versions not in client.get("/api/settings").json()
        assert client.put("/api/settings", json={"values": {keys.versions: []}}).status_code == 422


@BOTH
def test_the_editor_starts_from_that_email_in_the_picks_look(client, kind):
    save(client, email_style="dark", email_button_color="#123456")

    answer = client.get("/api/email/template", params={"email": kind}).json()

    check(answer["starter"])
    assert ("#123456" in answer["starter"]) is (kind == "arrived")
    names = {value["name"] for value in answer["values"]}
    assert ({"ask", "ready"} & names) == {"ask" if kind == "asked" else "ready"}
    assert client.get("/api/email/template", params={"email": "other"}).status_code == 422


@BOTH
def test_the_log_and_an_assistant_never_see_the_text_of_a_template(client, kind):
    key = f"email.{kind}_template"
    save(client, **{key.replace(".", "_", 1): "<p>secret words</p>"})

    with client.app.state.sessions() as session:
        events = [event.message for event in session.query(Event).filter_by(scope="settings.change")]

    assert events[-1]["changed"][key]["to"] == "19 characters"
    assert get_setting_definition(key).assistant_writable is False


@BOTH
def test_the_ai_is_told_which_email_it_changes(client, monkeypatch, kind):
    prompts = []

    class _Curator:
        can_complete = True

        def complete(self, system, user, *, max_tokens=None):
            prompts.append(system)
            return "Bigger heading.\n```html\n<p>{{ headline }}</p>\n```"

    monkeypatch.setattr(ask_api, "owner_curator", lambda state: _Curator())

    answer = client.post("/api/email/template/ask", json={"template": OWN, "change": "Bigger", "email": kind})

    assert answer.json()["template"] == "<p>{{ headline }}</p>\n"
    assert prompts == [template_ai._SYSTEM[kind]]
    assert ("request for a film or show came in" in prompts[0]) is (kind == "asked")
    assert f"titles are in {'ask' if kind == 'asked' else 'ready'}." in prompts[0]


def test_a_test_takes_no_account_or_address_and_knows_its_person(client):
    for field in ("from_address", "to", "server"):
        assert post(client, "test", "asked", **{field: "x@example.com"}).status_code == 422, field
    assert post(client, "test", "asked", {"to": "x@example.com"}).status_code == 422
    for what in ("preview", "test"):
        body = {"user_id": 9999, "email": "asked", "own": {}}
        assert client.post(f"/api/email/requests/{what}", json=body).status_code == 404
    assert post(client, "test", "asked").json()["message"].startswith("Connect your email account first")

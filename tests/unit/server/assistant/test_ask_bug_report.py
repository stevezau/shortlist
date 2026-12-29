"""The bug report Ask Shortlist writes will be public, so nothing in it may say whose server it came from."""

from __future__ import annotations

import pytest

from shortlist.server.assistant import ask_bug_report
from shortlist.server.db.models import Server, User, utcnow
from tests.unit.server.services import chatgpt_support


@pytest.fixture
def state(app_sessions, tmp_path):
    state = chatgpt_support.app_state(app_sessions, tmp_path)
    people = [
        {"username": "movie.fan", "nickname": "Rose Hill", "friendly_name": "rosie"},
        {"username": "ted@example.com", "nickname": None, "friendly_name": None},
        {"username": "oldguest", "nickname": None, "friendly_name": None, "removed_at": utcnow()},
    ]
    with state.sessions() as session:
        for number, person in enumerate(people, 1):
            session.add(User(id=number, plex_account_id=number, slug=f"p{number}", user_type="shared", **person))
        session.add(Server(machine_id="abcdef0123456789", url="http://films.example.net:32400", owner_account_id=1))
        session.commit()
    return state


def _write(state, **parts) -> ask_bug_report.BugReport:
    given = {"title": "A row fails", "what_happened": "It fails.", "expected": "", "error": ""} | parts
    with state.sessions() as session:
        return ask_bug_report.write(session, state.secrets, **given)


@pytest.mark.parametrize("part", ["title", "what_happened", "expected", "error"])
def test_no_part_names_a_person_or_the_server(state, part):
    said = (
        "Rose Hill, ROSIE, movie.fan, Rose, ted, ted@example.com and oldguest at films.example.net, 192.168.1.9, "
        "abcdef0123456789, account 98765432, X-Plex-Token=abcdefghij01"
    )

    text = getattr(_write(state, **{part: said}), part)

    private = ("Rose", "ROSIE", "movie.fan", "ted", "oldguest", "example", "192.168", "abcdef", "98765432")
    assert not [word for word in private if word in text]


def test_an_address_with_someones_name_in_it_goes_whole(state):
    with state.sessions() as session:
        session.query(Server).one().url = "https://plex.oldguest.example.org"
        session.commit()

    report = _write(state, what_happened="No plex.oldguest.example.org, and nobody@oldguest.example.org neither.")

    assert report.what_happened == "No (host), and (email) neither."


def test_ordinary_words_that_look_like_part_of_a_name_stay(state):
    assert _write(state, what_happened="The count rose, then it started.").what_happened == (
        "The count rose, then it started."
    )


def test_nobody_is_mentioned_and_no_placeholder_is_taken_for_html(state):
    report = _write(state, what_happened="@someone saw http://10.0.0.1:32400 refuse it")

    assert report.what_happened == "someone saw http://(host):32400 refuse it"


def test_each_part_is_cut_to_its_length(state):
    report = _write(state, title="word " * 200, what_happened="x" * 9000, error="y" * 9000)

    assert len(report.title) <= ask_bug_report.TITLE_MAX
    assert len(report.what_happened) == ask_bug_report.TEXT_MAX
    assert len(report.error) == ask_bug_report.ERROR_MAX

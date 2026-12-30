"""The preview is the email that would be sent, built from the same settings."""

from __future__ import annotations

import re

from shortlist.server.db.models import MissingPick, Server
from shortlist.server.services.email import image, sender
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, world
from tests.unit.server.services.email.test_email_design import picture

SETTINGS = {
    "email.style": "dark",
    "email.button_color": "#d92b40",
    "email.request_button_color": "#4f46e5",
    "email.image_position": "left",
    "email.image_url": "https://example.com/banner.jpg",
    "email.imdb_links": True,
    "email.reasons": False,
    "email.genres": False,
    "email.kind_labels": True,
    "email.descriptions": True,
    "email.standard_words": False,
    "email.public_url": "https://shortlist.example.com",
    "email.subject": "{user}: {title}",
    "email.heading": "For {user} on {date}",
    "email.inbox_line": "{titles} in {month}",
    "email.note": "**Hello** {user}",
    "email.intro": "- Ask for {title}",
    "email.ready_text": "# {month}",
    "email.closing": "[Bye](https://example.com/bye)",
    "email.ready_heading": "Press play",
    "email.ready_button": "Play",
    "email.ask_heading": "Wishes",
    "email.ask_button": "Ask",
}


def without_addresses(page: str) -> str:
    return re.sub(r'(src|href)="[^"]*"', r'\1=""', page)


def test_with_every_design_and_wording_setting_it_is_the_email_but_for_addresses(
    sessions, secrets, monkeypatch, tmp_path
):
    box = world(sessions, secrets, monkeypatch, config_dir=tmp_path)
    image.save(tmp_path, image.normalize(picture((40, 10))))
    with box.sessions() as session:
        session.query(MissingPick).update({"overview": "A lighthouse keeper finds a letter."})
        session.add(Server(machine_id="0123456789abcdef", url="http://plex.example"))
        session.commit()
    for key, value in SETTINGS.items():
        box.set(key, value)
    for n in (1, 2, 3):
        box.imdb[ALEX * 100 + n] = f"tt000000{n}"

    with box.sessions() as session:
        alex = session.query(MissingPick).filter_by(tmdb_id=ALEX * 100 + 1).one().user_id
    previewed = sender.preview(box.state, alex, {})
    sender.run_email(box.state)

    message = next(m for m in box.mail.sent if m["To"] == ADDRESSES[ALEX])
    sent = message.get_body(("html",)).get_content()
    assert without_addresses(previewed.html) == without_addresses(sent.rstrip("\n"))
    assert previewed.words.subject == message["Subject"]

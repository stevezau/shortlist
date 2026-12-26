"""The inbox's status rules, as the shared request actions apply them for an assistant."""

from __future__ import annotations

import pytest

from shortlist.engine.models import RequestConfig
from shortlist.server.db.models import RequestCandidate
from shortlist.server.services.requests.actions import apply_request_action_in_session, build_request_send_payload
from tests.unit.server.assistant.assistant_fixtures import candidate

STATUSES = ("pending", "rejected", "sent")


def _apply(sessions, action: str) -> tuple[int, dict[str, tuple[str, bool]]]:
    """One row per starting status; returns the count and what is left, keyed by the starting status."""
    with sessions() as session:
        for candidate_id, status in enumerate(STATUSES, start=1):
            row = candidate(candidate_id)
            row.status = status
            session.add(row)
        session.commit()
        changed = apply_request_action_in_session(session, action, [1, 2, 3])["changed"]
        session.commit()
        left = {}
        for candidate_id, status in enumerate(STATUSES, start=1):
            row = session.get(RequestCandidate, candidate_id)
            if row is not None:
                left[status] = (row.status, bool(row.hidden))
        return changed, left


@pytest.mark.parametrize(
    ("action", "changed", "left"),
    [
        (
            "reject",
            1,
            {"pending": ("rejected", False), "rejected": ("rejected", False), "sent": ("sent", False)},
        ),
        (
            "restore",
            1,
            {"pending": ("pending", False), "rejected": ("pending", False), "sent": ("sent", False)},
        ),
        # Archive only hides a sent title (its record stops a second request): the owner's rejection stays.
        (
            "archive",
            1,
            {"pending": ("pending", False), "rejected": ("rejected", False), "sent": ("sent", True)},
        ),
        # Delete removes what was not sent, which lifts a rejection.
        ("delete", 2, {"sent": ("sent", False)}),
    ],
)
def test_each_action_changes_only_the_statuses_the_inbox_would(sessions, action, changed, left):
    assert _apply(sessions, action) == (changed, left)


def test_archiving_an_already_hidden_sent_title_changes_nothing(sessions):
    with sessions() as session:
        row = candidate()
        row.status, row.hidden = "sent", True
        session.add(row)
        session.commit()

        assert apply_request_action_in_session(session, "archive", [1])["changed"] == 0
        assert session.get(RequestCandidate, 1) is not None


@pytest.mark.parametrize(("media_type", "app"), [("movie", "radarr"), ("show", "sonarr")])
def test_a_send_to_an_app_that_is_not_set_up_names_the_app(sessions, media_type, app):
    with sessions() as session:
        row = candidate()
        row.media_type = media_type
        session.add(row)
        session.commit()

        with pytest.raises(ValueError, match=f"no configured {app} destination"):
            build_request_send_payload(session, [1], RequestConfig(enabled=True, target="arr"))

"""shared_outcome_view: the reason codes an assistant sees for a skipped shared row.

Runs store the row's reason as text, so a stored run keeps the wording of the version that wrote it.
Each code must match both the current wording and any wording a past version stored.
"""

import pytest

from shortlist.engine.shared_rows import SHARED_AI_ROW_REASON
from shortlist.server.assistant.monitoring import shared_outcome_view
from shortlist.server.db.models import RunSharedRow


def _skipped(reason: str) -> RunSharedRow:
    return RunSharedRow(run_id=1, collection_slug="row", status="skipped", reason=reason, picks=[], error=None)


@pytest.mark.parametrize(
    "reason",
    [
        SHARED_AI_ROW_REASON,
        "An AI row can't be shared: it is built per person. Make it a per-person row.",
    ],
)
def test_a_shared_ai_row_is_reported_as_an_incompatible_template(reason: str) -> None:
    assert shared_outcome_view(_skipped(reason), row_id=7)["reason_code"] == "incompatible_shared_template"


def test_an_unknown_reason_is_left_for_the_owner() -> None:
    assert shared_outcome_view(_skipped("something else"), row_id=7)["reason_code"] == "owner_review_required"

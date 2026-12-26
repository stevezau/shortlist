"""Each skip sentence the engine writes for a shared row still maps to its reason code.

The codes are recovered from the stored text, so rewording one in the engine has to fail here.
"""

from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import RowSpec, UserProfile, UserRunReport, UserType
from shortlist.engine.rows.shared import _shared_row
from shortlist.server.assistant.monitoring import shared_outcome_view
from shortlist.server.db.models import RunSharedRow


def _person(number: int) -> UserProfile:
    return UserProfile(
        username=f"viewer{number}", plex_account_id=number, user_type=UserType.SHARED, slug=f"viewer{number}"
    )


@pytest.mark.parametrize(
    ("people", "audience", "code"),
    [
        (2, {99}, "no_enabled_audience"),
        (1, None, "insufficient_active_audience"),
        (2, None, "insufficient_common_history"),
    ],
)
def test_the_engines_skip_reason_is_recognised(people, audience, code):
    ctx = MagicMock()
    ctx.history_source.fetch.return_value = []
    ctx.config.blocked_shared_seeds = []
    spec = RowSpec(slug="popular", name_template="Popular", size=10, shared=True, audience=audience)
    report = UserRunReport(username="Everyone", slug="popular")

    _shared_row(ctx, spec, [_person(n) for n in range(1, people + 1)], {}, {}, report, "popular")

    stored = RunSharedRow(
        run_id=1, collection_slug="popular", status=report.status, reason=report.reason, picks=[], error=None
    )
    assert shared_outcome_view(stored, row_id=1)["reason_code"] == code
    # The code the engine stores answers on its own, however the sentence is worded.
    assert report.reason_code == code
    stored.reason, stored.reason_code = "reworded", report.reason_code
    assert shared_outcome_view(stored, row_id=1)["reason_code"] == code

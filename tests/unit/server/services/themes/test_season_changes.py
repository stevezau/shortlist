"""Season edits projected inside the caller's transaction."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.server.db.models import Collection, SeasonDef
from shortlist.server.services.themes.season_changes import prepare_season_in_session


def test_deleting_an_unreadable_season_a_row_follows_alone_is_refused_with_advice(sessions):
    with sessions() as session:
        session.add(SeasonDef(slug="broken", name="Broken", emoji="💥", rule_kind="lunar", month=3, day=17))
        session.add(Collection(slug="seasonal", name="Spring picks", seasons=["broken"]))
        session.commit()

        with pytest.raises(HTTPException) as refused:
            prepare_season_in_session(session, "delete", slug="broken")

        assert refused.value.status_code == 409
        assert "Spring picks" in refused.value.detail

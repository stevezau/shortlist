"""An assistant's row edit is held to the rules the web app's edit is."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.server.db.models import DEFAULT_SLUG, Collection, Theme
from shortlist.server.services.row_mutations import update_row_in_session
from shortlist.server.settings_store import SettingsStore


def _default_row(session) -> Collection:
    row = session.query(Collection).filter_by(slug=DEFAULT_SLUG).first()
    if row is None:
        row = Collection(slug=DEFAULT_SLUG, name="Picked for You")
        session.add(row)
    return row


@pytest.mark.parametrize("apply", [True, False])
def test_renaming_the_default_row_onto_another_rows_title_is_refused(sessions, apply):
    with sessions() as session:
        default = _default_row(session)
        session.add(Collection(slug="quiet", name="Quiet picks"))
        SettingsStore(session).set_in_transaction("row.name_template", "Picked for You")
        session.commit()

        with pytest.raises(HTTPException) as refused:
            update_row_in_session(session, None, default.id, {"name": " Quiet picks "}, apply=apply)

        assert refused.value.status_code == 422
        assert "Quiet picks" in refused.value.detail
        assert SettingsStore(session).get("row.name_template") == "Picked for You"


def test_clearing_the_theme_of_a_row_with_an_explore_setting_resets_it(sessions):
    with sessions() as session:
        theme = Theme(slug="fixed", name="Fixed")
        session.add(theme)
        session.flush()
        row = Collection(slug="ai", name="AI picks", theme_id=theme.id, theme_mode="explore", theme_days=7)
        session.add(row)
        session.commit()

        update_row_in_session(session, None, row.id, {"theme_id": None})

        assert (row.theme_id, row.theme_mode, row.theme_days) == (None, "fixed", None)

"""An assistant's row edit is held to the rules the web app's edit is."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.server.db.models import DEFAULT_SLUG, Collection, Theme
from shortlist.server.services.rows.mutations import update_row_in_session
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


def _rows(session, *rows: Collection) -> list[int]:
    _default_row(session)
    session.add_all(rows)
    session.commit()
    return [row.id for row in rows]


@pytest.mark.parametrize("edit", [{"size": 12}, {"name": "Twins", "size": 12}, {"media": "movie"}])
def test_a_row_whose_title_already_clashes_can_still_be_edited(sessions, edit):
    """The web app allows these: only a clash the edit ADDS is refused."""
    with sessions() as session:
        first, _ = _rows(session, Collection(slug="one", name="Twins"), Collection(slug="two", name="Twins"))

        update_row_in_session(session, None, first, edit, library_sections=[])

        assert session.get(Collection, first).name == "Twins"


def test_renaming_onto_another_rows_title_is_still_refused(sessions):
    with sessions() as session:
        first, _ = _rows(session, Collection(slug="one", name="Mine"), Collection(slug="two", name="Twins"))

        with pytest.raises(HTTPException) as refused:
            update_row_in_session(session, None, first, {"name": "Twins"})

        assert refused.value.status_code == 422


def test_an_edit_is_judged_only_on_what_it_touches(sessions):
    """A stored combination that is no longer allowed must not make the rest of the row unsavable."""
    with sessions() as session:
        (row,) = _rows(session, Collection(slug="odd", name="{season} picks"))

        update_row_in_session(session, None, row, {"size": 12})

        assert session.get(Collection, row).size == 12


def test_taking_on_a_theme_that_titles_the_row_like_another_is_refused(sessions):
    """Refused even for a row nobody receives yet, where there is no person for the per-person check to find."""
    with sessions() as session:
        theme = Theme(slug="heists", name="Heists")
        session.add(theme)
        session.flush()
        row, _ = _rows(
            session,
            Collection(slug="one", name="{theme}", audience="subset"),
            Collection(slug="two", name="Heists"),
        )

        with pytest.raises(HTTPException) as refused:
            update_row_in_session(session, None, row, {"theme_id": theme.id})

        assert refused.value.status_code == 422


def test_moving_to_a_theme_that_titles_the_row_like_another_is_refused(sessions):
    """A theme-only edit moves a `{theme}` title, even onto a row that is switched off."""
    with sessions() as session:
        trains, heists = Theme(slug="trains", name="Trains"), Theme(slug="heists", name="Heists")
        session.add_all([trains, heists])
        session.flush()
        row, _ = _rows(
            session,
            Collection(slug="one", name="{theme}", audience="subset", theme_id=trains.id),
            Collection(slug="two", name="Heists", enabled=False),
        )

        with pytest.raises(HTTPException) as refused:
            update_row_in_session(session, None, row, {"theme_id": heists.id})

        assert refused.value.status_code == 422
        assert session.get(Collection, row).theme_id == trains.id


def test_the_default_rows_fallback_is_judged_beside_the_title_it_wears_not_its_unused_name(sessions):
    """Its `name` column is seed data: the title it wears is the global template, so a row titled like that
    column clashes with nothing."""
    with sessions() as session:
        default = _default_row(session)
        session.add(Collection(slug="other", name=default.name or "Picked for You"))
        SettingsStore(session).set_in_transaction("row.name_template", "Friday Films")
        session.commit()

        update_row_in_session(session, None, default.id, {"fallback_name": "Rainy day"})

        assert default.fallback_name == "Rainy day"

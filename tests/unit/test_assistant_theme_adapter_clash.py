"""A theme whose name collides with another row is refused in words an assistant can act on."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from shortlist.server.assistant.theme_adapter import ThemeAdapter
from shortlist.server.db.models import Theme
from shortlist.server.services import theme_store
from tests.db_helpers import create_schema, disposing_engine


@pytest.mark.parametrize("step", ["prepare", "apply"])
def test_a_clashing_theme_name_is_refused_without_naming_the_other_row(monkeypatch, step):
    def clash(*_args, **_kwargs):
        raise theme_store.TitleClash("Private sibling row already has that title")

    monkeypatch.setattr(theme_store, "reject_title_clashes", clash)
    intent = {
        "action": "update",
        "theme_id": 1,
        "draft": {"name": "Renamed", "media": ["movie"], "genres": ["Comedy"]},
    }
    with disposing_engine(create_engine("sqlite://")) as engine:
        create_schema(engine)
        with Session(engine) as session:
            session.add(Theme(id=1, slug="cosy", name="Cosy Nights", media=["movie"], genres=["Comedy"]))
            session.flush()
            with pytest.raises(ValueError, match="another row title") as refused:
                getattr(ThemeAdapter(None), step)(session, intent)

    assert "Private sibling" not in str(refused.value)

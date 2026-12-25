"""Transaction-owned row mutations and their durable consequence plans."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from shortlist.server.db.models import Collection
from shortlist.server.services.row_changes import (
    POSTER_RESET,
    PRIVACY_SYNC,
    RECONCILE,
    RENAME,
    VISIBILITY,
    PlannedWork,
)
from shortlist.server.services.row_mutations import delete_row_in_session, steps_for_row_plan
from tests.db_helpers import create_schema, disposing_engine


def test_each_planned_effect_becomes_its_step_with_every_argument_in_order():
    """The arguments matter as much as the kinds: a dropped `only_user_ids` widens a removal to everyone."""
    plan = [
        PlannedWork(RECONCILE, "collection.audience", only_user_ids=[4, 8], in_sections=["2"]),
        PlannedWork(PRIVACY_SYNC, "the audience for row 'picked' changed"),
        PlannedWork(RENAME, "collection.rename", old_template="Old {user}", new_template="New {user}"),
        PlannedWork(POSTER_RESET, "collection.poster"),
        PlannedWork(VISIBILITY, "the days row 'picked' appears on changed"),
    ]

    assert steps_for_row_plan(plan, slug="picked", build="per_person") == [
        {
            "kind": "row.reconcile",
            "payload": {
                "slug": "picked",
                "build": "per_person",
                "only_user_ids": [4, 8],
                "dry_run": False,
                "template": None,
                "in_sections": ["2"],
                "scope": "collection.audience",
            },
        },
        {"kind": "privacy.sync", "payload": {"reason": "the audience for row 'picked' changed"}},
        {
            "kind": "row.rename",
            "payload": {
                "slug": "picked",
                "build": "per_person",
                "new_template": "New {user}",
                "old_template": "Old {user}",
                "scope": "collection.rename",
            },
        },
        {"kind": "poster.reset", "payload": {"slug": "picked", "build": "per_person", "scope": "collection.poster"}},
        {"kind": "rows.visibility", "payload": {"row": "picked", "dry_run": False}},
    ]


def test_an_unknown_planned_effect_is_refused():
    with pytest.raises(ValueError, match="unknown planned row effect 'teleport'"):
        steps_for_row_plan([PlannedWork("teleport", "collection.nowhere")], slug="picked", build="per_person")


def test_delete_row_is_rollback_safe_and_clears_local_anchors():
    with disposing_engine(create_engine("sqlite://")) as engine:
        create_schema(engine)
        with Session(engine) as session:
            gone = Collection(slug="gone", name="Gone", build="per_person")
            follower = Collection(
                slug="follower", name="Follower", build="per_person", hub_anchor={"1": {"row": "gone"}}
            )
            session.add_all([gone, follower])
            session.commit()
            deleted = delete_row_in_session(session, gone.id)
            assert deleted.slug == "gone"
            assert session.get(Collection, gone.id) is None
            assert session.get(Collection, follower.id).hub_anchor == {}
            session.rollback()
        with Session(engine) as session:
            assert session.query(Collection).count() == 2
            assert session.query(Collection).filter_by(slug="follower").one().hub_anchor["1"]["row"] == "gone"

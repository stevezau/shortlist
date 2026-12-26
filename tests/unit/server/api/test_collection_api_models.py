"""The rows API's request and response models describe the same stored settings."""

from __future__ import annotations

import pytest

from shortlist.server.api.collections import HubAnchorOut
from shortlist.server.services.rows.models import HubAnchorIn


def test_a_shelf_placement_is_published_with_every_field_it_accepts():
    """The editor reads back `enabled`, so a client generated from the schema has to know it exists."""
    assert set(HubAnchorOut.model_fields) == set(HubAnchorIn.model_fields)


@pytest.mark.parametrize("field", sorted(HubAnchorIn.model_fields))
def test_a_missing_placement_key_means_the_same_in_and_out(field):
    assert HubAnchorOut.model_fields[field].default == HubAnchorIn.model_fields[field].default

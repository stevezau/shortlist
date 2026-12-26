"""A pick carried forward from the database is recorded with the rating key of the library it goes to."""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.models import MediaType, Pick
from shortlist.engine.rows.pools import with_resolved_rating_key


class TestACarriedForwardPickKeepsItsRatingKey:
    """A reused pick is rebuilt from the database with `rating_key=0`, because the right key is
    per-library and only known once a section is chosen. Delivery corrected a COPY on its way to
    Plex, so Plex was always right — but the list that gets RECORDED kept the zero, and on a settled
    server that is most picks (94.6% of one real run).

    Nothing depended on the stored value until pick artwork started keying on it, at which point
    almost every row showed a placeholder instead of a poster. This is the regression test for that.
    """

    def _pick(self, *, rating_key: int, section_key: str = "1") -> Pick:
        return Pick(
            tmdb_id=42,
            rating_key=rating_key,
            title="Dune",
            rank=1,
            reason="because",
            media_type=MediaType.MOVIE,
            section_key=section_key,
        )

    def _ctx(self):
        ctx = MagicMock()
        ctx.section_index = {"1": {42: 998877}}
        return ctx

    def test_a_zero_key_is_resolved_from_that_sections_index(self):
        resolved = with_resolved_rating_key(self._ctx(), self._pick(rating_key=0))

        assert resolved.rating_key == 998877, "a carried-forward pick was recorded without its key"

    def test_a_real_key_is_never_overwritten(self):
        """The pick may be offered to several sections; only a MISSING key may be filled, or a row
        could be recorded against the wrong library's object."""
        resolved = with_resolved_rating_key(self._ctx(), self._pick(rating_key=123456))

        assert resolved.rating_key == 123456

    def test_a_title_absent_from_that_library_is_left_alone(self):
        pick = self._pick(rating_key=0, section_key="9")  # a section with no index entry

        assert with_resolved_rating_key(self._ctx(), pick).rating_key == 0

    def test_a_pick_with_no_section_is_left_alone(self):
        assert with_resolved_rating_key(self._ctx(), self._pick(rating_key=0, section_key="")).rating_key == 0

"""A create Plex applies and then answers with an error must not leave an unlabelled collection behind.

Nothing hides an unlabelled collection, so it is deleted there and then rather than left for the sweep.
"""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.delivery import row_marker
from shortlist.engine.models import EngineConfig, MediaType, RowSpec
from tests.conftest import make_profile
from tests.unit.delivery_support import _labelling_plex_mock, _section, deliver_rows, movies, picks, shows  # noqa: F401


def _collection(title: str, rating_key: int) -> MagicMock:
    collection = MagicMock(ratingKey=rating_key, labels=[])
    collection.title = title
    return collection


def _plex(movies: MagicMock, *, existing: list, applies: bool, smart: bool = False) -> tuple[MagicMock, list]:
    """A PMS whose create fails with a timeout, after making the collection when `applies`."""
    on_server = list(existing)
    movies.collections.side_effect = lambda: list(on_server)
    plex = MagicMock(spec=PlexClient)
    plex.sections.return_value = [movies]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    plex.find_owned_collections.return_value = []
    plex.matches_section.return_value = True
    plex.confirm_unlabelled.return_value = True
    _labelling_plex_mock(plex)
    plex.fetch_items.return_value = ([MagicMock(ratingKey=1001)], [])

    def create(section, title, *_args):
        if applies:
            on_server.append(_collection(title, 900))
        raise TimeoutError("read timed out")

    (plex.create_smart_collection if smart else plex.create_collection).side_effect = create
    return plex, on_server


def _deliver(plex, config, *, sort: str | None = None):
    spec = RowSpec(slug="gems", name_template="Gems", size=5)
    return deliver_rows(plex, make_profile(), picks(), config, spec, sections=plex.sections(), plex_sort=sort)


@pytest.mark.parametrize("sort", [None, "audienceRating:desc"], ids=["hand-picked", "smart"])
def test_the_collection_plex_made_anyway_is_deleted_and_the_error_still_raised(sort, engine_config, movies):
    plex, on_server = _plex(movies, existing=[], applies=True, smart=sort is not None)

    with pytest.raises(TimeoutError):
        _deliver(plex, engine_config, sort=sort)

    plex.delete_owned_collection.assert_called_once_with(on_server[-1], "shortlist")


def test_a_collection_that_was_there_before_the_create_is_never_taken(engine_config: EngineConfig, movies):
    """A rebuild creates under a title the old row still holds, and a label read can come back empty."""
    old = _collection("Gems" + row_marker(100), 555)
    plex, _ = _plex(movies, existing=[old], applies=False)

    with pytest.raises(TimeoutError):
        _deliver(plex, engine_config)

    plex.delete_owned_collection.assert_not_called()


def test_a_new_collection_that_reads_as_labelled_is_left_alone(engine_config: EngineConfig, movies):
    plex, _ = _plex(movies, existing=[], applies=True)
    plex.confirm_unlabelled.return_value = False

    with pytest.raises(TimeoutError):
        _deliver(plex, engine_config)

    plex.delete_owned_collection.assert_not_called()


def test_a_cleanup_that_fails_leaves_the_create_error_to_the_caller(engine_config: EngineConfig, movies):
    plex, _ = _plex(movies, existing=[], applies=True)
    plex.delete_owned_collection.side_effect = RuntimeError("still down")

    with pytest.raises(TimeoutError):
        _deliver(plex, engine_config)


def test_a_listing_that_cannot_be_read_first_never_stops_the_create_or_its_clean_up(engine_config, movies):
    plex, on_server = _plex(movies, existing=[], applies=True)
    reads = iter([TimeoutError("listing timed out")])

    def listing():
        if (error := next(reads, None)) is not None:
            raise error
        return list(on_server)

    movies.collections.side_effect = listing

    with pytest.raises(TimeoutError, match="read timed out"):
        _deliver(plex, engine_config)

    plex.delete_owned_collection.assert_called_once_with(on_server[-1], "shortlist")

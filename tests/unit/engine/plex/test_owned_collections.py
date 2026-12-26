"""Unit test for PlexClient.list_owned_collections — the cleanup audit's Plex read.

Pins the ownership filter directly (the endpoint test fakes the whole client): a ``shortlist_`` label or
our title marker makes a collection ours, anything else is skipped, one entry each.
"""

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import owner_labels
from shortlist.engine.plex.marker import row_marker
from tests.plex_doubles import plex_client
from tests.unit.engine.plex.plex_fakes import FakeColl


class FakeSection:
    def __init__(self, title: str):
        self.title = title


def _client(sections_map: dict) -> PlexClient:
    client = plex_client()
    client.sections = lambda: list(sections_map.keys())
    client._section_collections = lambda section: sections_map[section]
    return client


def test_lists_only_shortlist_labelled_collections_one_entry_each():
    movies = FakeSection("Movies")
    tv = FakeSection("TV Shows")
    client = _client(
        {
            movies: [
                # A real private row carries the constant and group labels too; Plex title-cases them all.
                FakeColl("Picked for You", ["Shortlist", "Shortlistgroup_0_1", "Shortlist_sarah"], 1),
                FakeColl("Kometa Genre", ["kometa"], 2),  # foreign -> excluded
                FakeColl("No labels", [], 3),  # unlabelled -> excluded
                FakeColl("No owner", ["Shortlist", "Shortlistgroup_0_1"], 5),  # names nobody -> excluded
            ],
            tv: [FakeColl("Everyone", ["Shortlist__shared_all"], 4)],  # shared row -> included
        }
    )

    out = client.list_owned_collections()

    assert {r["title"] for r in out} == {"Picked for You", "Everyone"}  # foreign, unlabelled and ownerless skipped
    assert next(r for r in out if r["title"] == "Picked for You") == {
        "library": "Movies",
        "title": "Picked for You",
        "label": "Shortlist_sarah",
        "rating_key": 1,
    }
    # Shared collections are returned too (their label starts with the same prefix).
    assert next(r for r in out if r["title"] == "Everyone")["label"] == "Shortlist__shared_all"


def test_a_row_that_is_ours_by_title_marker_alone_is_listed_with_an_empty_label():
    movies = FakeSection("Movies")
    marked = "Picked for You" + row_marker(100)
    client = _client({movies: [FakeColl(marked, [], 7), FakeColl("Hand made", [], 8)]})

    assert client.list_owned_collections() == [{"library": "Movies", "title": marked, "label": "", "rating_key": 7}]


def test_an_owner_label_is_the_prefix_and_its_underscore_and_every_one_is_returned():
    names = ["shortlist", "Shortlist_sarah", "Shortlistgroup_0_1", "kometa", "shortlist__shared_all"]

    assert owner_labels(names) == ["Shortlist_sarah", "shortlist__shared_all"]
    assert owner_labels(["Shortlist", "shortlistgroup_0_1"]) == []

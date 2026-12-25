"""Finding leftover privacy-check collections must not cost a label read for every foreign collection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plex_pms import SENTINEL_TITLE_PREFIX, PlexClient


class _Unreadable:
    title = "Kometa: Top 10"

    @property
    def labels(self):
        raise AssertionError("a foreign collection's labels were read")


def test_a_collection_without_the_sentinel_title_costs_no_label_read():
    ours = SimpleNamespace(
        title=f"{SENTINEL_TITLE_PREFIX}abc",
        labels=[SimpleNamespace(tag="Shortlistgroup_0_0"), SimpleNamespace(tag="Shortlistgroup_0_1")],
    )
    client = PlexClient.__new__(PlexClient)
    client.sections = lambda: [SimpleNamespace(key="1")]
    client._section_collections = lambda _section: [_Unreadable(), ours]

    assert client.privacy_sentinels() == [ours]


def _client_with(*collections) -> PlexClient:
    client = PlexClient.__new__(PlexClient)
    client.sections = lambda: [SimpleNamespace(key="1")]
    client._section_collections = lambda _section: list(collections)
    return client


def _marked(suffix: str, labels: list[str], *, rereads: list[str] | None = None):
    """`rereads` is what a fresh read of the collection returns as labels; a failing re-read raises."""
    collection = SimpleNamespace(
        title=f"{SENTINEL_TITLE_PREFIX}{suffix}", labels=[SimpleNamespace(tag=t) for t in labels]
    )

    def reload() -> None:
        if rereads is not None:
            collection.labels = [SimpleNamespace(tag=t) for t in rereads]

    collection.reload = reload
    return collection


def test_an_unlabelled_collection_with_the_sentinel_title_is_a_leftover():
    # A run that died between creating the check and labelling it left a collection with no labels at all.
    unlabelled = _marked("1a2b3c4d", [])

    assert _client_with(unlabelled).privacy_sentinels() == [unlabelled]


def test_a_check_with_only_the_constant_label_is_a_leftover():
    partly_labelled = _marked("1a2b3c4d", ["Shortlist"])

    assert _client_with(partly_labelled).privacy_sentinels() == [partly_labelled]


def test_a_check_with_no_real_label_and_no_random_suffix_is_not_ours():
    # Our title prefix alone is not proof when no label backs it up (rule 4).
    for suffix in ("", "abc", "1a2b3c4d5", "1a2b3c4g"):
        for labels in ([], ["Shortlist"]):
            assert _client_with(_marked(suffix, labels)).privacy_sentinels() == []


def test_a_check_whose_fresh_read_shows_a_person_label_is_not_ours():
    # The listing read it as unlabelled; the re-read shows it is somebody's row.
    row = _marked("1a2b3c4d", [], rereads=["Shortlist_sarah"])

    assert _client_with(row).privacy_sentinels() == []
    row.visibility = lambda: SimpleNamespace(updateVisibility=lambda **_: None)
    row.delete = lambda: None
    with pytest.raises(PermissionError):
        _client_with(row).delete_privacy_sentinel(row)


def test_a_check_whose_fresh_read_fails_is_left_alone():
    unreadable = _marked("1a2b3c4d", [])

    def broken() -> None:
        raise ConnectionError("PMS down")

    unreadable.reload = broken

    assert _client_with(unreadable).privacy_sentinels() == []


def test_an_unlabelled_collection_without_the_sentinel_title_is_not_ours():
    foreign = SimpleNamespace(title="Kometa: Top 10", labels=[])

    assert _client_with(foreign).privacy_sentinels() == []


def test_a_check_carrying_a_foreign_label_is_not_ours():
    other = _marked("1a2b3c4d", ["Kometa"])

    assert _client_with(other).privacy_sentinels() == []


def test_the_sentinel_title_carries_no_person_row_marker():
    from shortlist.engine.clients.plex_pms import has_shortlist_marker

    assert not has_shortlist_marker(f"{SENTINEL_TITLE_PREFIX}abc")


def test_a_marked_collection_carrying_a_person_label_is_not_a_sentinel():
    row = _marked("1a2b3c4d", ["Shortlist_sarah", "Shortlistgroup_0_0", "Shortlistgroup_0_1"])

    assert _client_with(row).privacy_sentinels() == []


@pytest.mark.parametrize("rereads", [["Kometa"], ["Shortlistgroup_0_0"], ["Shortlist", "Kometa"]])
def test_a_check_whose_fresh_read_shows_another_label_is_not_ours(rereads):
    other = _marked("1a2b3c4d", [], rereads=rereads)

    assert _client_with(other).privacy_sentinels() == []


def test_a_check_whose_fresh_read_shows_the_group_labels_is_a_leftover():
    labelled = _marked("1a2b3c4d", [], rereads=["Shortlistgroup_0_0", "Shortlistgroup_0_1"])

    assert _client_with(labelled).privacy_sentinels() == [labelled]


def test_a_marked_unlabelled_sentinel_can_be_deleted():
    unlabelled = _marked("1a2b3c4d", [])
    calls: list[str] = []
    unlabelled.visibility = lambda: SimpleNamespace(updateVisibility=lambda **flags: calls.append(f"hide {flags}"))
    unlabelled.delete = lambda: calls.append("delete")
    client = _client_with(unlabelled)
    client._collections_cache = {}

    client.delete_privacy_sentinel(unlabelled)

    assert calls == ["hide {'recommended': False, 'home': False, 'shared': False}", "delete"]

"""The engine against the fake PMS, plex.tv and TMDB: label reads and writes as a real server answers them.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import httpx

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.pipeline import RunReport, converge_phase
from shortlist.engine.plex.delivery import row_marker, sweep_broken_rows
from tests.fakes.fake_plex import (
    FakeCollection,
)
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


class TestLabelReadsAgainstTheRealServerShape:
    """The label read is the whole of Shortlist's identity model, and until now nothing exercised the
    path production actually takes.

    A real PMS returns NO `<Label>` children in the collections listing (recorded in
    `tests/fixtures/pms_collections_listing.json`); they arrive from a batched read of the listed
    collections, or because plexapi re-reads a collection behind `collection.labels`. The fake used to
    serve them inline, so every test proved label identity against a server shape Plex does not produce.
    These drive the real implementations through the corrected fake — no mocking of our own helpers.
    """

    def test_the_listing_really_does_not_carry_labels(self, fakes):
        """The premise. If this ever fails, the fake has drifted back to being easier than Plex."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        section = plex.sections()[0]
        state.collections[9101] = FakeCollection(
            rating_key=9101, title="✨ Movies Picked for You", section_id=section.key, labels=["Shortlist_mike"]
        )
        raw = httpx.get(
            f"{pms_url}/library/sections/{section.key}/all",
            params={"type": "18"},
            headers={"X-Plex-Token": state.owner_token},
            timeout=10,
        ).text
        listed = [d for d in ET.fromstring(raw) if d.get("ratingKey") == "9101"]
        assert listed, "the collection must be in the listing"
        assert listed[0].findall("Label") == [], "a real PMS serves no labels here"

    def test_owned_collections_still_finds_the_label(self, fakes):
        """...and it works anyway, because the listed collections are read again."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9102] = FakeCollection(
            rating_key=9102, title="✨ Movies Picked for You", section_id=state.section_id, labels=["Shortlist_mike"]
        )

        assert "mike" in plex.owned_collections()

    def _rows(self, state, count: int = 5) -> set[str]:
        for i in range(count):
            state.collections[9200 + i] = FakeCollection(
                rating_key=9200 + i,
                title=f"Row {i}",
                section_id=state.section_id,
                labels=[f"Shortlist_person{i}", "Shortlist"],
            )
        return {f"person{i}" for i in range(count)}

    def _reads(self, plex: PlexClient, monkeypatch, path: str = "/library/collections/") -> list[str]:
        """Fills with each address asked for under ``path``: by default, reads of one collection by itself."""
        reads: list[str] = []
        send = plex._server._session.send

        def watched(request, **kwargs):
            if request.path_url.startswith(path):
                reads.append(request.path_url)
            return send(request, **kwargs)

        monkeypatch.setattr(plex._server._session, "send", watched)
        return reads

    def test_labels_are_read_in_batches_not_one_collection_at_a_time(self, fakes, monkeypatch):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        people = self._rows(state)
        singles = self._reads(plex, monkeypatch)

        assert people <= plex.owned_collections().keys()
        assert singles == []

    def test_each_row_keeps_its_own_label_across_several_batches(self, fakes, monkeypatch):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        self._rows(state)
        monkeypatch.setattr(PlexClient, "_FETCH_BATCH", 2)
        batches = self._reads(plex, monkeypatch, "/library/metadata/")

        owned = plex.owned_collections()

        assert len(batches) >= 3
        assert [sorted(owned[f"person{i}"].rating_keys) for i in range(5)] == [[9200 + i] for i in range(5)]

    def test_the_sweep_and_the_converge_read_labels_in_batches_too(self, fakes, monkeypatch):
        """Both must see the server as it is now, so neither may use the run's cached list."""
        state, pms_url, _tmdb = fakes
        plex, plextv = clients(state, pms_url)
        config = EngineConfig(orphan_confirm_delay_s=0)
        ctx = engine_ctx(state, plex, plextv, config, owner_slug="owner")
        people = self._rows(state)
        assert people <= plex.owned_collections().keys()  # fills the run's cached list
        orphan = f"Left behind{row_marker(501)}"
        state.collections[9210] = FakeCollection(rating_key=9210, title=orphan, section_id=state.section_id, labels=[])
        singles = self._reads(plex, monkeypatch)

        deleted = sweep_broken_rows(plex, config, markers={"mike": row_marker(501)})

        assert deleted == {"mike": [orphan]}
        assert {url.partition("?")[0] for url in singles} == {"/library/collections/9210"}, "asked for by itself"

        singles.clear()
        report = RunReport(started_at=datetime.now(UTC))
        converge_phase(ctx, set(), report)

        assert singles == []
        assert report.converge_failures == 0

    def test_what_an_account_can_see_is_read_without_labels(self, fakes, monkeypatch):
        """Asked again and again for every account while a trimmed filter waits, so it must not cost a batch."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        self._rows(state)
        batches = self._reads(plex, monkeypatch, "/library/metadata/")

        assert {9200, 9201, 9202, 9203, 9204} <= plex.visible_collection_keys()
        assert batches == []
        plex.owned_collections()
        assert batches, "a read that needs labels does use a batch"

    def test_each_librarys_collections_keep_their_own_library(self, fakes):
        """A row is taken off Home through its library's address, so the wrong library leaves it showing."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        for section in state.sections.values():
            state.collections[9300 + int(section.key)] = FakeCollection(
                rating_key=9300 + int(section.key), title="Row", section_id=section.key, labels=["Shortlist_mike"]
            )

        found = [(s.key, c.librarySectionID) for s in plex.sections() for c in plex._section_collections(s)]

        assert len({key for key, _ in found}) > 1, "one library proves nothing"
        assert all(int(key) == library for key, library in found), found

    def test_a_batch_that_fails_falls_back_to_reading_each_collection(self, fakes, monkeypatch):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        people = self._rows(state)
        singles = self._reads(plex, monkeypatch)

        def refuse(_keys):
            raise RuntimeError("the server closed the connection")

        monkeypatch.setattr(plex, "fetch_items", refuse)

        assert people <= plex.owned_collections().keys()
        assert len(singles) >= len(people)

    def test_a_collection_the_batch_leaves_out_is_still_found(self, fakes, monkeypatch):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        people = self._rows(state)
        real = plex.fetch_items
        monkeypatch.setattr(plex, "fetch_items", lambda keys: real([key for key in keys if key != 9201]))

        assert people <= plex.owned_collections().keys()

    def test_a_collection_the_batch_gives_no_label_is_asked_for_by_itself(self, fakes, monkeypatch):
        """An empty answer must not pass for "this row has no label" (plex-safety rule 4)."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        people = self._rows(state)
        singles = self._reads(plex, monkeypatch)
        real = plex.fetch_items

        def without_labels(keys):
            items, missing = real(keys)
            for item in items:
                item.labels = []
            return items, missing

        monkeypatch.setattr(plex, "fetch_items", without_labels)

        assert people <= plex.owned_collections().keys()
        assert len(singles) >= len(people)

    def test_confirm_unlabelled_says_no_for_a_labelled_collection(self, fakes):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9103] = FakeCollection(
            rating_key=9103, title="✨ Movies Picked for You", section_id=state.section_id, labels=["Shortlist_mike"]
        )
        collection = plex._section_collections(plex.sections()[0])[-1]

        assert plex.confirm_unlabelled(collection) is False

    def test_confirm_unlabelled_says_yes_for_a_genuinely_unlabelled_one(self, fakes):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9104] = FakeCollection(
            rating_key=9104, title="✨ Movies Picked for You", section_id=state.section_id, labels=[]
        )
        collection = plex._section_collections(plex.sections()[0])[-1]

        assert plex.confirm_unlabelled(collection) is True

    def test_confirm_unlabelled_refuses_when_the_server_cannot_be_read(self, fakes):
        """ "I could not ask" must never authorise a delete."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9105] = FakeCollection(
            rating_key=9105, title="✨ Movies Picked for You", section_id=state.section_id, labels=["Shortlist_mike"]
        )
        collection = plex._section_collections(plex.sections()[0])[-1]
        del state.collections[9105]  # the re-read now 404s

        assert plex.confirm_unlabelled(collection) is False

    def test_owned_row_surfaces_reports_label_marker_and_flags(self, fakes):
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9106] = FakeCollection(
            rating_key=9106,
            title="✨ Movies Picked for You" + row_marker(202),
            section_id=state.section_id,
            labels=["Shortlist_mike"],
            promoted_recommended=True,
            promoted_shared_home=True,
        )

        row = next(r for r in plex.owned_row_surfaces() if r["rating_key"] == 9106)

        assert row["label"] == "Shortlist_mike"
        assert row["marked"] is True
        assert (row["recommended"], row["own_home"], row["shared_home"]) == (True, False, True)

    def test_owned_row_surfaces_finds_a_marked_row_that_lost_its_label(self, fakes):
        """The state issue #76 looked like: ours by title, invisible to every `label!=` filter."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9107] = FakeCollection(
            rating_key=9107, title="✨ Movies Picked for You" + row_marker(203), section_id=state.section_id, labels=[]
        )

        row = next(r for r in plex.owned_row_surfaces() if r["rating_key"] == 9107)

        assert (row["label"], row["marked"]) == ("", True)

    def test_owned_row_surfaces_skips_a_foreign_collection(self, fakes):
        """Kometa coexistence (rule 4): neither our label nor our marker means it is not ours."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9108] = FakeCollection(
            rating_key=9108, title="Kometa: Best of the 90s", section_id=state.section_id, labels=["Overlay"]
        )

        assert not [r for r in plex.owned_row_surfaces() if r["rating_key"] == 9108]

    def test_flags_false_skips_the_surface_read_entirely(self, fakes):
        """The cheap mode drift uses — one round-trip per collection is worth paying to answer
        "where is this row showing", and not worth paying to count rows."""
        state, pms_url, _tmdb = fakes
        plex = PlexClient(pms_url, state.owner_token)
        state.collections[9109] = FakeCollection(
            rating_key=9109, title="✨ Movies Picked for You", section_id=state.section_id, labels=["Shortlist_mike"]
        )

        row = next(r for r in plex.owned_row_surfaces(flags=False) if r["rating_key"] == 9109)

        assert "recommended" not in row and row["label"] == "Shortlist_mike"


def test_two_labels_go_on_in_one_write_and_do_not_disturb_a_foreign_label(fakes):
    """The claim the label batching rests on, proved against real plexapi + the fake PMS.

    The unit tests can only assert what OUR code hands plexapi. The load-bearing behaviour is
    plexapi's: `editTags` concatenates `existing + new` and PUTs an ABSOLUTE tag set. So a plexapi
    upgrade that changed it would leave every mock-based test green while a batched write silently
    dropped a co-managing tool's label — or, far worse, another user's `shortlist_<user>` label,
    which is the only thing hiding that row from the rest of the server.

    Two things are asserted, and the second is the safety one:
      1. both labels arrive in a SINGLE PUT (the ~10%-of-a-run saving), and
      2. a label already on the collection SURVIVES that write.
    """
    state, pms_url, _tmdb_app = fakes
    plex = PlexClient(pms_url, state.owner_token)
    section = next(s for s in plex.sections() if s.type == "movie")
    item = section.all(maxresults=1)[0]

    puts: list[str] = []
    session = plex._server._session
    original = session.request

    def counting(method, url, **kwargs):
        if method.upper() == "PUT" and "/all" in url:
            puts.append(url.split("?")[0])
        return original(method, url, **kwargs)

    session.request = counting
    collection = None
    try:
        collection = plex.create_collection(section, "zz batched label probe", [item])
        # A co-managing tool's label, already on the row before we touch it.
        collection.addLabel("Kometa_managed")
        collection.reload()
        puts.clear()

        stored = plex.stored_label(collection, "shortlist_bob", extra="shortlist")

        assert len(puts) == 1, f"both labels must ride in ONE write, got {len(puts)}: {puts}"
        assert stored.lower() == "shortlist_bob", "the CRITICAL label's casing is what filters exclude"
        collection.reload()
        tags = {t.tag.lower() for t in collection.labels}
        assert "shortlist_bob" in tags
        assert "shortlist" in tags
        assert "kometa_managed" in tags, (
            "a label write is an ABSOLUTE set — a foreign label must survive it, or this write "
            "would be capable of dropping another user's shortlist_<user> label too"
        )
    finally:
        if collection is not None:
            collection.delete()

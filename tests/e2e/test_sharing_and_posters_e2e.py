"""E2E: the poster proxy and the Privacy screen, against the fake PMS and plex.tv.

Both are read-only surfaces that answer a question the owner cannot check any other way — "is that
the artwork my server actually holds" and "is everyone's row really hidden from everyone else". Both
go through the real client code here rather than through mocks that agree with us by construction.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp, build_real_rows

pytestmark = pytest.mark.e2e

LOAD = 20_000


class TestThePosterProxy:
    """`GET /api/picks/{rating_key}/poster` — the PMS's own artwork, with the token kept server-side."""

    def test_a_delivered_pick_serves_the_artwork_without_the_token_and_revalidates(
        self, app: ShortlistApp, reset_fake_plex
    ):
        from shortlist.server.api import picks

        state = reset_fake_plex
        build_real_rows(app)
        keys = [key for collection in state.collections.values() for key in collection.item_keys]
        rating_key = keys[0]

        response = app.api("GET", f"/api/picks/{rating_key}/poster")

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG"), "real image bytes, streamed from the PMS"
        # The fake serves the thumb only behind the metadata read, so a 200 here proves both hops ran.
        assert response.headers["cache-control"] == "private, max-age=300, must-revalidate"
        etag = response.headers["etag"]
        assert etag
        # Rule 9: the whole reason this is a proxy rather than a direct link.
        assert state.owner_token not in str(response.headers)
        assert state.owner_token.encode() not in response.content

        revalidated = app.api("GET", f"/api/picks/{rating_key}/poster", headers={"If-None-Match": etag})
        assert revalidated.status_code == 304
        assert not revalidated.content

        # Constructing a PlexServer costs a `GET /` handshake and this endpoint is called once per
        # PICTURE, so a ten-poster list must not pay ten handshakes on top of the reads it needs.
        second = next(key for key in keys if key != rating_key)
        clients = set()
        for key in (rating_key, second):
            assert app.api("GET", f"/api/picks/{key}/poster").status_code == 200
            clients.add(id(next(iter(picks._CLIENT.values()))))
        assert len(clients) == 1, "a second poster rebuilt the connection instead of reusing it"

    def test_an_unknown_or_unmatched_pick_is_a_404_not_a_picture(self, app: ShortlistApp, reset_fake_plex):
        """A stale ratingKey must stay distinguishable from a real item with no art. Answering with a
        picture would make "why isn't X in my row" unanswerable from the UI."""
        response = app.api("GET", "/api/picks/999999/poster")

        assert response.status_code == 404
        assert not response.content.startswith(b"\x89PNG")
        assert app.api("GET", "/api/picks/0/poster").status_code == 404


class TestTheSharingScreen:
    def test_it_reports_a_healthy_server_from_a_live_read(self, app: ShortlistApp, reset_fake_plex, page: Page):
        build_real_rows(app)

        page.goto(f"{app.url}/privacy")

        expect(page.get_by_role("heading", name="Privacy", level=1)).to_be_visible(timeout=LOAD)
        # State what the live check establishes, and name the owner exception rather than promise
        # that every account can be filtered. The provenance assertion below remains essential.
        subtitle = page.get_by_text("Who can see which row on Plex", exact=False)
        expect(subtitle).to_be_visible(timeout=LOAD)
        expect(page.get_by_text("Plex never filters the account that owns the server", exact=False)).to_be_visible()
        # The provenance is on screen: a reading without a timestamp reads as a standing guarantee.
        expect(page.get_by_text("read from plex.tv", exact=False).first).to_be_visible()

    def test_it_names_an_exclude_plex_tv_really_is_missing(self, app: ShortlistApp, reset_fake_plex, page: Page):
        """The fault case, planted on the fake rather than mocked: take one `shortlist_*` label back
        off an account's filter and the screen must name the row that account can now see."""
        state = reset_fake_plex
        build_real_rows(app)
        victim = next(u for u in state.users.values() if not u.home)
        stripped = {
            field: ",".join(part for part in value.split(",") if "shortlist_" not in part.lower())
            for field, value in victim.filters.items()
        }
        assert any("shortlist_" in value.lower() for value in victim.filters.values()), (
            "the run should have written excludes for this account"
        )
        victim.filters.update(stripped)

        page.goto(f"{app.url}/privacy")

        # The who-sees-what grid names the account's problem and marks the row it can now see.
        expect(page.get_by_text("Missing share filter excludes", exact=False).first).to_be_visible(timeout=LOAD)
        expect(page.get_by_text("Sees it", exact=True).first).to_be_visible()
        expect(page.get_by_text("hiding every row that isn\u2019t theirs", exact=False)).to_be_visible()

    def test_it_never_claims_coverage_of_the_collections_tab(self, app: ShortlistApp, reset_fake_plex, page: Page):
        """Rule 11: there is no recorded answer for whether Plex applies a share `label!=` filter
        outside Home, so the screen must say so rather than imply coverage it cannot back."""
        build_real_rows(app)

        page.goto(f"{app.url}/privacy")

        expect(page.get_by_text("checks the Home screen", exact=False)).to_be_visible(timeout=LOAD)
        expect(page.get_by_text("can\u2019t check the Collections tab or Related shelves", exact=False)).to_be_visible()

    def test_the_users_page_links_to_it_rather_than_burying_it_in_settings(
        self, app: ShortlistApp, reset_fake_plex, page: Page
    ):
        page.goto(f"{app.url}/users")

        # Scoped to the page: the nav rail carries a "Privacy" link of its own.
        link = page.get_by_role("main").get_by_role("link", name="Privacy", exact=True)
        expect(link).to_be_visible(timeout=LOAD)
        link.click()

        expect(page).to_have_url(f"{app.url}/privacy", timeout=LOAD)

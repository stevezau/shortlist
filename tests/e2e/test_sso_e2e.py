"""E2E: single sign-on. Connect a provider account from Settings, sign out, sign back in with it, and refuse
anyone else at the same provider."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from shortlist.server.auth import SESSION_COOKIE
from tests.e2e.conftest import ShortlistApp
from tests.fakes.fake_oidc import CLIENT_ID, CLIENT_SECRET, FakeOidc

pytestmark = pytest.mark.e2e

LOAD = 20_000


@pytest.fixture
def provider(app: ShortlistApp) -> Iterator[FakeOidc]:
    with FakeOidc() as fake:
        fake.redirect_uri = f"{app.url}/api/auth/sso/callback"
        yield fake


def test_the_owner_connects_an_account_and_only_that_account_signs_in(
    page: Page, app: ShortlistApp, provider: FakeOidc
):
    page.goto("/settings/system#single-sign-on")
    card = page.locator("#single-sign-on")
    card.get_by_role("button", name="Set up").click(timeout=LOAD)
    expect(card.get_by_label("Callback address")).to_have_value(provider.redirect_uri, timeout=LOAD)
    card.get_by_label("Button name").fill("authentik")
    card.get_by_label("Provider address").fill(provider.issuer)
    card.get_by_label("Client ID").fill(CLIENT_ID)
    card.get_by_label("Client secret").fill(CLIENT_SECRET)
    card.get_by_role("button", name="Save and connect my account").click()

    expect(card.get_by_text("Your account is connected.")).to_be_visible(timeout=LOAD)
    expect(card.get_by_text("Connected as steve")).to_be_visible()
    expect(page).to_have_url(f"{app.url}/settings/system#single-sign-on")

    page.get_by_role("button", name="Sign out").click()
    expect(page).to_have_url(f"{app.url}/login", timeout=LOAD)
    button = page.get_by_role("button", name="Sign in with authentik")
    button.click()

    expect(page.get_by_text("Signed in as")).to_be_visible(timeout=LOAD)
    page.goto("/settings/system#single-sign-on")
    expect(card.get_by_text("Sign in with Plex to change these.")).to_be_visible(timeout=LOAD)

    page.get_by_role("button", name="Sign out").click()
    expect(page).to_have_url(f"{app.url}/login", timeout=LOAD)
    provider.subject = "somebody-else-at-the-same-provider"
    button.click()

    expect(page.get_by_text("That account isn't connected to Shortlist.")).to_be_visible(timeout=LOAD)
    expect(page).to_have_url(f"{app.url}/login?sso=refused")
    assert SESSION_COOKIE not in {cookie["name"] for cookie in page.context.cookies()}

    provider.subject = "provider-subject-owner"
    button.click()
    expect(page.get_by_text("Signed in as")).to_be_visible(timeout=LOAD)
    page.goto("/settings/system#single-sign-on")
    card.get_by_role("button", name="Disconnect").click()

    # That ends the very session that asked for it.
    expect(page).to_have_url(f"{app.url}/login", timeout=LOAD)
    expect(page.get_by_role("button", name="Sign in with Plex")).to_be_visible(timeout=LOAD)
    expect(button).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1280])
def test_the_card_fits_the_screen(page: Page, width: int):
    page.set_viewport_size({"width": width, "height": 800})
    page.goto("/settings/system#single-sign-on")
    page.locator("#single-sign-on").get_by_role("button", name="Set up").click(timeout=LOAD)
    expect(page.locator("#single-sign-on").get_by_label("Client ID")).to_be_visible(timeout=LOAD)

    assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
    card = page.locator("#single-sign-on").bounding_box()
    assert card["x"] >= 0 and card["x"] + card["width"] <= width

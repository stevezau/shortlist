"""E2E: the "Have an issue?" page, in a real browser, against the real API and a fake Plex server.

This layer exists for the cross-boundary breaks the other two suites cannot see. The integration
tests prove the endpoints; the vitest tests prove the page against a MOCKED api client. Neither
notices a route that was never registered, a nav link pointing at the old path, or a check that
403s because the mode toggle didn't actually reach the server.

The flow asserted here is the one a maintainer talks someone through over chat, in order:
open the page → pick the problem, which switches the checks on → copy the result.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp, build_real_rows

pytestmark = pytest.mark.e2e


class TestGettingThere:
    def test_the_sidebar_offers_one_door_for_problems(self, page: Page, app: ShortlistApp):
        """It replaced two separate sidebar actions, so the link has to actually be there and go to
        the right place — a stale `to=` would still render and still look fine."""
        page.goto("/")
        page.get_by_role("link", name=re.compile("have an issue", re.IGNORECASE)).click()

        expect(page).to_have_url(re.compile(r"/issue$"))
        expect(page.get_by_role("heading", name=re.compile("have an issue", re.IGNORECASE))).to_be_visible(
            timeout=20_000
        )


def pick(page: Page, problem: str) -> None:
    """Pick a problem while the checks are off, and wait for the server to have switched them on."""
    page.get_by_role("button", name=re.compile(problem, re.IGNORECASE)).click()
    expect(page.get_by_text(re.compile("the checks are on for", re.IGNORECASE))).to_be_visible(timeout=20_000)


class TestTheChecksSwitchOn:
    def test_picking_a_problem_reaches_the_server_and_unlocks_the_checks(self, page: Page, app: ShortlistApp):
        """The mutation contract: the SPA must send the CSRF header, and the server must actually
        record the mode — a client-side-only toggle would light the UI up and then 403 every check."""
        page.goto("/issue")
        pick(page, "something went wrong")

        # Its own check answered, so nothing was asked before the mode was on.
        expect(page.get_by_text(re.compile("in the recent log", re.IGNORECASE))).to_be_visible(timeout=20_000)
        # Health runs by itself once unlocked, and it only renders after a 200.
        expect(page.get_by_text(re.compile("plex server", re.IGNORECASE)).first).to_be_visible(timeout=20_000)
        assert app.api("GET", "/api/support/status").json()["enabled"] is True


class TestRunningACheck:
    def test_the_title_check_round_trips_and_shows_what_will_be_copied(self, page: Page, app: ShortlistApp):
        """The whole loop in one test. The copy block is the deliverable — a maintainer reads that
        text and nothing else — so the page must show the SERVER's block, not one it rebuilt."""
        page.goto("/issue")
        pick(page, "keep seeing something")
        page.get_by_label("Title").fill("Teacup")
        page.get_by_role("button", name=re.compile(r"^check$", re.IGNORECASE)).click()

        block = page.locator("pre").first
        expect(block).to_be_visible(timeout=20_000)
        # Stamped and terminated: without both, a paste cannot be told apart from a truncated one.
        expect(block).to_contain_text("=== Shortlist support")
        expect(block).to_contain_text("=== end ===")
        expect(page.get_by_text(re.compile("puts on your clipboard", re.IGNORECASE))).to_be_visible()

    def test_every_check_is_reachable_not_just_the_shortcuts(self, page: Page, app: ShortlistApp):
        page.goto("/issue")
        page.get_by_role("button", name=re.compile(r"show all \d+ checks", re.IGNORECASE)).click()

        expect(page.get_by_role("button", name=re.compile("ask plex directly", re.IGNORECASE))).to_be_visible()
        expect(
            page.get_by_role("button", name=re.compile("plex against shortlist.s records", re.IGNORECASE))
        ).to_be_visible()


class TestFilingTheReport:
    def test_the_bug_link_and_the_diagnostics_sit_together(self, page: Page, app: ShortlistApp):
        page.goto("/issue")
        expect(page.get_by_text(re.compile("still stuck", re.IGNORECASE))).to_be_visible(timeout=20_000)

        report = page.get_by_role("link", name=re.compile("report a bug on github", re.IGNORECASE))
        expect(report).to_have_attribute("href", re.compile(r"github\.com.*issues/new"))
        expect(page.get_by_role("button", name=re.compile("copy the summary", re.IGNORECASE))).to_be_visible()
        # Says what it masks AND what it keeps, and does not overpromise. The button beside it
        # publishes, so "no passwords or tokens" alone was true and misleading — and any absolute
        # framing is wrong outright: three separate leaks reached a real report while one was on
        # screen. Names are kept and the copy says so; there is no toggle claiming otherwise.
        expect(page.get_by_text(re.compile("passwords, tokens, api keys, ip addresses", re.IGNORECASE))).to_be_visible()
        expect(page.get_by_text(re.compile("masking may miss something", re.IGNORECASE))).to_be_visible()
        expect(page.get_by_text(re.compile("library names, titles and plex usernames", re.IGNORECASE))).to_be_visible()
        expect(page.get_by_role("checkbox")).to_have_count(0)

    def test_the_summary_can_be_copied_with_the_checks_still_off(self, page: Page, app: ShortlistApp):
        """Someone sent here for a report presses one button. The server refuses the report until the mode is on."""
        assert app.api("GET", "/api/support/status").json()["enabled"] is False
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.goto("/issue")
        page.get_by_role("button", name=re.compile("copy the summary", re.IGNORECASE)).click()

        expect(page.get_by_text(re.compile("paste it into the issue", re.IGNORECASE))).to_be_visible(timeout=20_000)
        assert page.evaluate("navigator.clipboard.readText()").startswith("=== Shortlist support")
        assert app.api("GET", "/api/support/status").json()["enabled"] is True


class TestNoConsoleErrors:
    def test_the_page_runs_clean(self, page: Page, app: ShortlistApp):
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto("/issue")
        pick(page, "aren.t updating at all")
        page.wait_for_load_state("networkidle")
        page.get_by_role("button", name=re.compile("switch off", re.IGNORECASE)).click()
        expect(page.get_by_text(re.compile("using one switches them on", re.IGNORECASE))).to_be_visible(timeout=20_000)
        page.wait_for_load_state("networkidle")
        assert not errors, errors


class TestTheLivePlexChecksActuallyReachPlex:
    """The unit tests monkeypatch the clients, so they cannot catch a method that does not exist.

    One did: `sharing` called `client.users()` where the real method is `list_users()`, and the stub
    in the unit tests carried the same wrong name — so the whole class went green while the tool
    reported "COULD NOT READ: AttributeError" against a real server. These go through the actual
    clients against the fake PMS and fake plex.tv, which is the only layer that would have noticed.
    """

    def test_every_live_check_reads_the_fake_plex_and_the_report_is_clean_text(self, app: ShortlistApp):
        build_real_rows(app)  # rows and share-filter excludes, so there is something for each check to read
        app.api_ok("POST", "/api/support/enable")

        sharing = app.api("GET", "/api/support/sharing").json()
        assert sharing["error"] is None, sharing["error"]
        assert sharing["accounts"], "the fake plex.tv roster came back empty"
        assert any(a["shortlist_excludes"] and a["should_hide"] for a in sharing["accounts"]), sharing["accounts"]
        for account in sharing["accounts"]:
            # Labels, never whole clauses — every entry must be one of Shortlist's own, person or group.
            for label in account["shortlist_excludes"]:
                assert label.lower().startswith(("shortlist_", "shortlistgroup_")), label
            # Nobody is ever expected to hide their OWN row.
            assert f"shortlist_{account['user']}".lower() not in account["should_hide"]

        connection = app.api("GET", "/api/support/connection").json()
        assert connection["error"] is None, connection["error"]
        assert connection["users"], "no enabled users came back"

        drift = app.api("GET", "/api/support/drift").json()
        assert drift["error"] is None, drift["error"]
        assert "COULD NOT READ PLEX" not in drift["text"]

        checks = {c["name"]: c for c in app.api("GET", "/api/support/health").json()["checks"]}
        assert checks["Plex server"]["ok"] is True, checks["Plex server"]
        assert checks["Libraries"]["ok"] is True, checks["Libraries"]

        # Fetched through the API rather than clicked, because what matters is the CONTENT: someone
        # is about to attach this to a public GitHub issue.
        body = app.api("GET", "/api/support/bundle.txt").text
        assert body.startswith("=== Shortlist support")
        assert body.rstrip().endswith("=== end ===")
        unredacted = re.findall(r"X-Plex-Token=(?!<redacted>)\S+", body)
        assert unredacted == [], unredacted
        # The owner's token is what the fake PMS accepts as the owner (the e2e app stores it as `plex.token`).
        assert "owner-token" not in body
        for line in body.splitlines():
            assert len(line) <= 76, line

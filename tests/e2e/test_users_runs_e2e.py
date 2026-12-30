"""E2E: Users, per-user overrides, triggering runs, and reading the result.

The through-line: a control the owner touches in the browser must change what the ENGINE does
on the next run. A toggle that only repaints the UI is the failure this file exists to catch.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from shortlist.engine.plex.privacy import row_group_labels
from tests.e2e.conftest import ShortlistApp, build_real_rows, group_code_of
from tests.fakes.fake_plex import DEMO_MOVIES, DEMO_SHOWS, FakePlexState

pytestmark = pytest.mark.e2e


LOAD = 20_000
SLOW = 90_000


def _rotate_every_night(app: ShortlistApp) -> None:
    """A refresh every run, in rows small enough to leave spare candidates to swap in. The fake can suggest
    only 10 titles per library, so a default-sized row holds them all and could never change.

    The size is the global setting because the default row follows it, not its own.
    """
    app.put_settings({"row.size": 5})
    picked = app.row("picked")
    app.api_ok("PATCH", f"/api/collections/{picked['id']}", json={"name": picked["name"], "refresh_days": 1})


def _row_sizes(state: FakePlexState) -> dict[str, int]:
    """How many titles each person's rows hold on the fake server."""
    sizes: dict[str, int] = {}
    for collection in state.collections.values():
        for label in collection.labels:
            if label.lower().startswith("shortlist_"):
                sizes[label.lower()] = sizes.get(label.lower(), 0) + len(collection.item_keys)
    return sizes


def _diffs(app: ShortlistApp, run_id: int) -> dict[str, dict]:
    """What the run changed for each person: the "added", "removed" and "kept" titles."""
    return {user["slug"]: user["diff"] for user in app.api_ok("GET", f"/api/runs/{run_id}").json()["users"]}


class TestTheOwnerIsAUserToo:
    """The person running Shortlist gets a row like anyone else (issue #1).

    plex.tv's `/api/users` returns everyone the server is shared WITH and never its owner, so
    before this the owner had no user row at all — and a one-person server built nothing.
    """

    def test_a_server_where_only_the_owner_is_enabled_still_builds_a_row(
        self, page: Page, app: ShortlistApp, reset_fake_plex
    ):
        """The solo-server case end to end: sync finds the owner, and a run gives them real picks
        from their own watch history — not the popular-titles fallback, which is what an empty
        history would silently produce."""
        state = reset_fake_plex
        app.api_ok("POST", "/api/users/sync")

        owner = app.users_by_name()[state.owner_username]
        assert owner["user_type"] == "owner"
        assert owner["enabled"] is False  # arrives switched off, like every other new user

        for user in app.users_by_name().values():
            app.api_ok("PATCH", f"/api/users/{user['id']}", json={"enabled": user["id"] == owner["id"]})
        run = build_real_rows(app)

        rows = [c for c in state.collections.values() if any(lbl.lower() == "shortlist_steve" for lbl in c.labels)]
        assert rows, "the owner is the only enabled user and got no row at all"
        for collection in rows:
            assert collection.item_keys
            assert collection.promoted_own_home, "the owner's row never reached the owner's own Home"
        assert run["stats"]["users_ok"] == 1

        # Their picks come from THEIR history — PMS files the owner's plays under a local account
        # id, so asking by plex.tv id returns nothing and this row would be the cold-start one.
        page.goto(f"/users/{owner['id']}")
        expect(page.get_by_role("heading", name=state.owner_username)).to_be_visible(timeout=LOAD)
        expect(page.get_by_text("Little history")).to_have_count(0)

    def test_the_owners_row_is_excluded_on_every_share_plex_will_accept_one_for(
        self, app: ShortlistApp, reset_fake_plex
    ):
        """The owner's own filter is never written (Plex cannot restrict them) — that must not be
        mistaken for 'this row needs no hiding'. Everyone else still has to exclude it.

        Everyone Plex ALLOWS, that is. A managed account with a parental profile is the one exception:
        plex.tv answers 422 to any label restriction while the profile is set, so no exclude can exist
        on that share no matter what Shortlist does. Asserting it anyway would be asserting a write
        that cannot succeed. What must hold instead is that the account is REPORTED rather than
        silently passed over — which is the rest of this test (#76)."""
        state = reset_fake_plex
        app.api_ok("POST", "/api/users/sync")
        owner = app.users_by_name()[state.owner_username]
        app.api_ok("PATCH", f"/api/users/{owner['id']}", json={"enabled": True})

        build_real_rows(app)

        unfilterable = {u.id for u in state.users.values() if u.restriction_profile}
        assert unfilterable, "the roster must carry a profiled account, or this proves only the easy half"
        for account_id, user in state.users.items():
            if account_id in unfilterable:
                continue
            for field_name in ("filterMovies", "filterTelevision"):
                assert "Shortlist_steve" in user.filters[field_name], (
                    f"account {account_id} can see the owner's row in {field_name}"
                )

        # The exception is not a blind spot: the run looked through that account's own eyes and said
        # what it found. A skip that reported nothing is the bug this whole check exists for.
        listed = app.users_by_name()
        for account_id in unfilterable:
            username = state.users[account_id].username
            assert listed[username]["unhidden_rows"] > 0, (
                f"{username} was skipped by the filter write AND reported as seeing nothing — "
                "the exact silence that hid this for a year"
            )


class TestUsers:
    def test_selected_pause_survives_reload_without_changing_access_or_other_people(
        self, page: Page, app: ShortlistApp
    ):
        before = app.users_by_name()
        page.goto("/users")
        page.get_by_label("Search users").fill("sarah")
        # The checkboxes appear once selecting is switched on.
        page.get_by_role("button", name="Select people", exact=True).click()
        page.get_by_role("checkbox", name="Select sarah", exact=True).check()
        page.get_by_role("button", name="Pause rebuilding", exact=True).click()
        app.wait_for(
            lambda: app.users_by_name()["sarah"]["prefs"].get("paused") is True,
            "selected pause must reach the stored preferences",
        )
        page.reload()
        sarah = page.get_by_role("row").filter(has=page.get_by_role("link", name="sarah", exact=True))
        expect(sarah.get_by_text("Paused", exact=True)).to_be_visible(timeout=LOAD)
        paused = app.users_by_name()
        assert {name: user["enabled"] for name, user in paused.items()} == {
            name: user["enabled"] for name, user in before.items()
        }
        for name in before.keys() - {"sarah"}:
            assert paused[name]["prefs"] == before[name]["prefs"]

        page.get_by_role("button", name="Select people", exact=True).click()  # a reload leaves selecting off
        page.get_by_role("checkbox", name="Select sarah", exact=True).check()
        page.get_by_role("button", name="Resume rebuilding", exact=True).click()
        app.wait_for(
            lambda: app.users_by_name()["sarah"]["prefs"].get("paused") is False,
            "selected resume must reach the stored preferences",
        )
        assert app.users_by_name()["sarah"]["enabled"] == before["sarah"]["enabled"]

    def test_selecting_and_searching_never_move_the_controls(self, page: Page, app: ShortlistApp):
        """The controls sit beside the filters only while they fit. Anything that widens them at a window size
        where they just fit drops them onto a line of their own, under the button being clicked."""
        page.goto("/users")
        controls = page.get_by_role("group", name="User list controls")
        select = controls.get_by_role("button", name="Select people", exact=True)
        done = controls.get_by_role("button", name="Done selecting", exact=True)
        search = page.get_by_label("Search users")
        expect(select).to_be_visible(timeout=LOAD)
        expect(page.get_by_text(re.compile("^Checking "))).to_have_count(0, timeout=LOAD)

        moved = {}
        for width in range(1024, 1601, 32):  # crosses the width where they start to fit, whatever the font
            page.set_viewport_size({"width": width, "height": 1000})
            before = controls.bounding_box()
            select.click()
            expect(done).to_be_visible()
            selecting = controls.bounding_box()
            table = page.get_by_role("table").bounding_box()
            page.get_by_role("checkbox", name="Select sarah", exact=True).check()
            ticked = page.get_by_role("table").bounding_box()
            done.click()
            search.fill("sarah")
            expect(page.get_by_role("link", name="mike", exact=True)).to_have_count(0)
            searching = controls.bounding_box()
            search.fill("")
            expect(page.get_by_role("link", name="mike", exact=True)).to_be_visible()
            if not (before == selecting == searching and table["y"] == ticked["y"]):
                moved[width] = (before, selecting, searching, table, ticked)
        assert not moved, f"the Users controls or list moved at these widths: {moved}"

    def test_the_checking_note_is_readable_and_the_list_stays_put_when_it_goes(self, page: Page, app: ShortlistApp):
        """The note sits in the gap above the controls, so it must fit there: in a smaller gap the card covers it."""
        held = []
        page.route(re.compile(r"/api/(privacy/status|requests/row-sources)"), held.append)
        page.goto("/users")
        note = page.get_by_text(re.compile("^Checking who can see whose row and request sources"))
        expect(note).to_be_visible(timeout=LOAD)
        # The switch's own card, whose bottom edge is what the note has to clear.
        card = page.get_by_text("Turn new people on automatically", exact=True).locator(
            "xpath=ancestor::*[contains(concat(' ', @class, ' '), ' border ')][1]"
        )
        search = page.get_by_label("Search users")
        wrong = {}
        for width in (320, 390, 768, 1024, 1440, 1920):
            page.set_viewport_size({"width": width, "height": 1000})
            box, above, below = note.bounding_box(), card.bounding_box(), search.bounding_box()
            clear_above = box["y"] - (above["y"] + above["height"])
            clear_below = below["y"] - (box["y"] + box["height"])
            cut = note.evaluate("(el) => el.scrollWidth > el.clientWidth")
            if clear_above < 4 or clear_below < 4 or cut:
                wrong[width] = {"clear above": clear_above, "clear below": clear_below, "cut short": cut}
        assert not wrong, f"the checking note is covered or cut short at these widths: {wrong}"

        before = search.bounding_box()
        for route in held:
            if "/api/privacy/status" in route.request.url:
                route.continue_()
        # One read finished: the note shortens, and nothing under it moves.
        expect(page.get_by_text("Checking request sources…", exact=True)).to_be_visible(timeout=LOAD)
        assert search.bounding_box() == before

    def test_disabling_a_user_persists_and_leaves_the_others_alone(self, page: Page, app: ShortlistApp):
        page.goto("/users")
        jess = page.get_by_role("switch", name="Shortlist row for jess")
        expect(jess).to_be_checked(timeout=LOAD)

        # The SPA's own PATCH must carry the CSRF header (a 403 here means every UI mutation is dead).
        with page.expect_response(lambda r: "/api/users/" in r.url and r.request.method == "PATCH") as patch:
            jess.click()
        assert patch.value.status == 200, f"the toggle's PATCH to /api/users/{{id}} returned {patch.value.status}"
        expect(jess).not_to_be_checked(timeout=LOAD)

        page.reload()
        expect(page.get_by_role("switch", name="Shortlist row for jess")).not_to_be_checked(timeout=LOAD)

        # Exactly one user changed — a broadcast PATCH would pass a "it persisted" test too.
        users = app.users_by_name()
        assert users["jess"]["enabled"] is False
        assert users["sarah"]["enabled"] is True
        assert users["mike"]["enabled"] is True

    def test_per_user_overrides_persist(self, page: Page, app: ShortlistApp):
        sarah_id = app.users_by_name()["sarah"]["id"]
        page.goto(f"/users/{sarah_id}")
        expect(page.get_by_role("heading", name="sarah")).to_be_visible(timeout=LOAD)

        # Pause is a user-level control in the header (switch is "on" when active).
        paused = page.get_by_role("switch", name="Active", exact=True)
        expect(paused).to_be_checked(timeout=LOAD)
        paused.click()
        expect(paused).not_to_be_checked(timeout=LOAD)

        # Size is a PER-ROW override now: open a row's drawer, switch on a custom size and type 10.
        # The drawer AUTO-SAVES (no Save button — the whole app is one save paradigm).
        page.get_by_role("button", name="Customize for this person").first.click()
        page.get_by_role("switch", name="Custom row size for this person").click()
        titles = page.get_by_label("Titles for this person")
        titles.fill("10")
        titles.blur()  # the free number field commits on blur
        expect(page.get_by_text("Saved").first).to_be_visible(timeout=LOAD)

        # Pause reaches the user's prefs; the size override lives on the row, not user prefs. Poll the
        # API for the persisted value rather than trusting the indicator, which races the debounce.
        assert app.users_by_name()["sarah"]["prefs"]["paused"] is True
        expect_row_size = 10

        def _size_persisted() -> bool:
            rows = app.api("GET", f"/api/users/{sarah_id}/rows").json()
            return any(r["override"].get("row_size") == expect_row_size for r in rows)

        app.wait_for(_size_persisted, "the per-row size override must persist")
        # Exactly this user changed — mike's prefs stay empty.
        assert app.users_by_name()["mike"]["prefs"] == {}

    def test_a_paused_user_is_skipped_by_the_next_run(self, page: Page, app: ShortlistApp, reset_fake_plex):
        """The override has to reach the ENGINE, not just the users table."""
        state = reset_fake_plex
        sarah_id = app.users_by_name()["sarah"]["id"]

        page.goto(f"/users/{sarah_id}")
        expect(page.get_by_role("heading", name="sarah")).to_be_visible(timeout=LOAD)
        # The header pause switch is "on" when active; clicking it pauses this user.
        paused = page.get_by_role("switch", name="Active", exact=True)
        expect(paused).to_be_checked(timeout=LOAD)
        paused.click()
        expect(paused).not_to_be_checked(timeout=LOAD)

        run = build_real_rows(app)
        built = {result["slug"] for result in app.api("GET", f"/api/runs/{run['id']}").json()["users"]}
        assert built == {"mike", "jess"}, "a paused user must not be rebuilt"

        labels = {label.lower() for c in state.collections.values() for label in c.labels}
        # sarah's OWNER label is the one that must be absent — that is what "not rebuilt" looks like
        # on the server. The constant `shortlist` label is on every row we write and names nobody, so
        # it is expected here and says nothing about who was built.
        built_groups = {label for name in ("mike", "jess") for label in row_group_labels(group_code_of(app, name))}
        assert labels == {"shortlist", "shortlist_mike", "shortlist_jess"} | built_groups, (
            "sarah's OWNER label must be absent — that is what 'not rebuilt' looks like on the server"
        )
        assert "shortlist_sarah" not in labels


class TestRuns:
    def test_a_run_started_from_the_ui_lands_in_runs_and_its_detail_shows_what_changed(
        self, page: Page, app: ShortlistApp, reset_fake_plex
    ):
        """The diff is the audit trail (rule 10): everything Added on the first run, and on a refresh
        night some titles swapped for new ones — without ever shrinking a row."""
        state = reset_fake_plex
        _rotate_every_night(app)

        page.goto("/runs")
        expect(page.get_by_text("No run history")).to_be_visible(timeout=LOAD)
        page.get_by_role("button", name="Run all rows now").click()

        # The row appears the moment the run is queued — the owner is never left guessing.
        run_link = page.get_by_role("link", name="#1", exact=True)
        expect(run_link).to_be_visible(timeout=LOAD)
        expect(page.get_by_role("cell", name="manual")).to_be_visible()

        first = app.wait_for_run(1)
        page.reload()
        # A plain success says nothing; only a warning or a failure puts words in the run's line.
        line = page.get_by_role("row").filter(has=page.get_by_role("link", name="#1", exact=True))
        expect(line).to_be_visible(timeout=LOAD)
        expect(line).not_to_contain_text(re.compile("Failed|failed"))
        expect(line.get_by_role("cell", name="3", exact=True).first).to_be_visible()
        # 5 rows for 3 users: sarah and jess (no history) each get one per library; mike watches only TV.
        assert len(state.collections) == 5

        page.get_by_role("link", name="#1", exact=True).click()
        expect(page.get_by_role("heading", name="Run #1")).to_be_visible(timeout=LOAD)
        # A finished run of several people opens on Rows; who was built for is on the People tab.
        page.get_by_role("tab", name="People", exact=True).click()
        people = page.get_by_role("tablist", name="People in this run")
        for username in ("sarah", "mike", "jess"):
            expect(people.get_by_role("tab", name=re.compile(username, re.IGNORECASE))).to_be_visible()

        # The engine must record a per-(row, library) breakdown — the whole run page is built from it.
        run = app.api("GET", f"/api/runs/{first['id']}").json()
        assert any(b["added"] for u in run["users"] for b in u["breakdown"]), "no per-library breakdown recorded"

        page.goto(f"/runs/{first['id']}")
        expect(page.get_by_role("heading", name=f"Run #{first['id']}")).to_be_visible(timeout=LOAD)
        page.get_by_role("tab", name="People", exact=True).click()
        sarah = people.get_by_role("tab", name=re.compile("sarah", re.IGNORECASE))
        sarah.click()
        # First run: the titles are all new to her, and nothing was removed.
        expect(sarah).to_contain_text(re.compile(r"\d+ new"))
        panel = page.get_by_role("tabpanel", name="sarah", exact=True)
        expect(panel.get_by_text(re.compile(r"\d+ titles? removed"))).to_have_count(0)
        # Asserted against a title the API says was actually delivered, rather than a pattern the
        # demo library's names happen to match — those are real film and show titles now, chosen so
        # the docs screenshots look like a real library, and they will change again.
        entry = next(u["breakdown"] for u in run["users"] if u["slug"] == "sarah")[0]
        expect(panel).to_contain_text(min(entry["picks"], key=lambda pick: pick["rank"])["title"])

        before = _row_sizes(state)
        second = build_real_rows(app)
        page.goto(f"/runs/{second['id']}")
        expect(page.get_by_role("heading", name=f"Run #{second['id']}")).to_be_visible(timeout=LOAD)

        assert _row_sizes(state) == before, "a re-run must keep every row exactly as full as it was"

        diffs = _diffs(app, second["id"])
        for slug in ("sarah", "mike"):  # jess has no history: the popular-titles fallback has no spares
            assert diffs[slug]["added"], f"{slug}: a refresh night swapped nothing in"
        for slug, diff in diffs.items():
            assert len(diff["added"]) == len(diff["removed"]), f"{slug}: a rotated-out title must be replaced"
        # The second run's page lists its people, so their results are reachable.
        page.get_by_role("tab", name="People", exact=True).click()
        expect(people.get_by_role("tab")).to_have_count(3, timeout=LOAD)

    def test_a_row_that_never_refreshes_keeps_its_titles(self, app: ShortlistApp):
        picked = app.row("picked")
        app.api_ok("PATCH", f"/api/collections/{picked['id']}", json={"name": picked["name"], "refresh_days": 0})
        build_real_rows(app)

        second = build_real_rows(app)

        for slug, diff in _diffs(app, second["id"]).items():
            assert diff["added"] == [] and diff["removed"] == [], f"{slug}: a frozen row changed"
            assert diff["kept"], f"{slug}: nothing was compared"

    def test_a_users_picks_explain_themselves(self, page: Page, app: ShortlistApp):
        """Every pick carries its "Because you watched …" reason — the product's whole promise."""
        build_real_rows(app)
        sarah_id = app.users_by_name()["sarah"]["id"]
        run_id = app.api("GET", "/api/runs").json()[0]["id"]
        sarah_picks = next(
            u["picks"] for u in app.api("GET", f"/api/runs/{run_id}").json()["users"] if u["slug"] == "sarah"
        )

        page.goto(f"/users/{sarah_id}")
        expect(page.get_by_role("heading", name="sarah")).to_be_visible(timeout=LOAD)

        # Every poster carries its own reason under the title, so the first such caption is what
        # shows the page has loaded.
        reason_re = re.compile(r"Because you watched .+|Worth another watch|They asked for this")
        expect(page.get_by_text(re.compile(r"^Because you watched .+")).first).to_be_visible(timeout=LOAD)
        # Rows collapse to the first 5 picks (collapseAfter=5), so expand every row before counting:
        # this test asserts EVERY pick carries a reason, not just the first few.
        # Re-query each iteration: clicking one toggle re-renders the DOM and stales the locator list.
        while (toggle := page.get_by_role("button", name=re.compile(r"Show all \d+")).first).is_visible():
            toggle.click()
        # Every pick is a list item, and every one of them names why it is there. sarah watches movies
        # AND TV, so both libraries' rows show a reason.
        # Where a pick came from is in its reason's tooltip.
        picks = page.locator('li:has(> div[title*="suggested by"])')
        expect(picks).to_have_count(len(sarah_picks))
        expect(picks.filter(has_text=reason_re)).to_have_count(len(sarah_picks))
        titles = {p["title"] for p in sarah_picks}
        assert titles & {t for t, _ in DEMO_MOVIES} and titles & {t for t, _ in DEMO_SHOWS}, (
            "sarah's row should mix both libraries — otherwise this test proves nothing about them"
        )

        # Ranked, and the rank the engine chose is the rank shown.
        expect(page.get_by_text(sarah_picks[0]["title"], exact=True).first).to_be_visible()

    def test_a_person_with_no_history_gets_the_cold_start_row_and_says_so(self, page: Page, app: ShortlistApp):
        """No history -> the popular-titles fallback, labelled honestly rather than faked."""
        build_real_rows(app)
        jess_id = app.users_by_name()["jess"]["id"]

        page.goto(f"/users/{jess_id}")
        expect(page.get_by_role("heading", name="jess")).to_be_visible(timeout=LOAD)
        expect(page.get_by_text("Little history").first).to_be_visible()
        expect(page.get_by_text("Popular on this server").first).to_be_visible()

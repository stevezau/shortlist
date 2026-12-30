"""E2E: the setup wizard, driven end to end in a real browser against the fake Plex.

This is the highest-value test in the suite: the wizard is the only path a new owner takes,
it crosses every boundary (plex.tv PIN, PMS probe, plex.tv user sync, SSE, the engine), and
every one of those crossings is a contract two unit suites can each pass while disagreeing
with the other.

The SPA calls the real API, which signs in against the fake plex.tv and drives the real engine
against the fake PMS/plex.tv/TMDB. Only the plex.tv popup the human would use is blocked.
"""

from __future__ import annotations

import contextlib
import re

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Request, expect

from shortlist.engine.plex.delivery import row_marker, strip_marker
from shortlist.engine.plex.privacy import group_excludes
from tests.e2e.conftest import ShortlistApp, block_plex_popup, group_code_of, split_exclude_filter
from tests.fakes.fake_plex import DEMO_MOVIES, DEMO_SHOWS, FakePlexState

pytestmark = pytest.mark.e2e

# The engine run does history -> TMDB -> curate -> deliver -> filter-merge for every user. Seconds, not
# milliseconds — so every wait here is an expect() with a generous ceiling, never a sleep.
SLOW = 90_000
LOAD = 20_000


def _connect_plex(page: Page, pms_url: str) -> None:
    """Steps 0-1: welcome -> connect the Plex account -> pick the server -> probe it -> link it.

    Nobody signed in to reach this wizard — on a fresh install there is nothing to sign in TO.
    Connecting your Plex account is step 1, and it is what claims the instance. Once connected,
    the picker opens straight onto your servers, with every address Plex advertises for them
    already tried from where Shortlist actually runs.
    """
    expect(page.get_by_role("heading", name="Welcome")).to_be_visible(timeout=LOAD)
    # The welcome CTA just advances to the sign-in step; it must NOT pre-empt it with "Connect Plex".
    page.get_by_role("button", name="Get started").click()
    expect(page.get_by_role("heading", name="Connect Plex")).to_be_visible()

    # THE sign-in — exactly one, and it happens here, inside the step that needs it.
    page.get_by_role("button", name="Sign in with Plex").click()
    expect(page.get_by_role("button", name="Sign in with Plex")).to_have_count(0, timeout=LOAD)

    # The picker lists the server and marks the address that answered. The unreachable one it
    # also advertises must be offered but disabled — a guess would have picked the wrong one.
    expect(page.get_by_text(FakePlexState.friendly_name, exact=True).first).to_be_visible(timeout=LOAD)
    working = page.locator("button", has_text=pms_url).first
    expect(working).to_be_enabled(timeout=LOAD)
    # An unreachable address stays CLICKABLE by design — the probe only tried the plex.direct URL
    # and can be a false negative, so it's marked "couldn't reach" as a hint, not disabled outright.
    unreachable = page.locator("button", has_text="10.255.255.1").first
    expect(unreachable).to_contain_text("reach")

    # It preselects the address that worked and runs the checks itself, so the common case is one
    # click. The URL field and "Run checks" live under "Advanced", closed unless nothing answered.
    url_field = page.get_by_label("Plex server URL")
    expect(url_field).to_have_value(pms_url, timeout=LOAD)

    # The capability checklist is the whole point of this step — assert every line, and that
    # the libraries the fake PMS actually reports come back through the real probe endpoint.
    expect(page.get_by_text("Plex Media Server 1.43.3.10793 supports private rows")).to_be_visible(timeout=LOAD)
    expect(page.get_by_text("Plex Pass active")).to_be_visible()
    expect(page.get_by_text("2 libraries:")).to_be_visible()
    expect(page.get_by_text("Movies (30 movies)")).to_be_visible()
    expect(page.get_by_text("TV Shows (30 shows)")).to_be_visible()

    page.get_by_role("button", name="Link this server").click()
    expect(page.get_by_text(f"Linked to {FakePlexState.friendly_name}")).to_be_visible(timeout=LOAD)


def _skip_history(page: Page) -> None:
    """Step 2: TMDB is required, Tautulli is not (it sits in a closed "optional" disclosure).

    Without a TMDB key there is nothing to recommend FROM — every run dies at the first user
    with a 401 — so the wizard must not let you past this step until a key is on file. Tautulli
    stays optional (it only supplies friendlier display names); skipping uses Plex usernames.
    """
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_role("heading", name="Add a free TMDB key")).to_be_visible()

    # The gate: you cannot leave without a key that tests OK. Tautulli is a closed disclosure.
    expect(page.get_by_role("button", name="Next")).to_be_disabled()

    page.get_by_label("TMDB API key").fill("fake-tmdb-key")
    page.get_by_role("button", name="Test key").click()
    expect(page.get_by_text("TMDB key works")).to_be_visible(timeout=LOAD)

    page.get_by_role("button", name="Next").click()


def _choose_no_curator(page: Page) -> None:
    """Step 3 opens on an API key. "No AI for now" is one press, and setup goes on without one."""
    expect(page.get_by_role("heading", name="Connect an AI (optional)")).to_be_visible()
    expect(page.get_by_role("radio", name="API key")).to_be_checked(timeout=LOAD)
    page.get_by_role("radio", name="No AI for now").check()
    expect(page.get_by_text("Everyone still gets their own rows.")).to_be_visible()
    expect(page.get_by_role("button", name="Next")).to_be_enabled(timeout=LOAD)


#: The people step 4 is checked for: three of the accounts plex.tv shares the server with, plus the
#: owner — whom plex.tv's user list never returns and Shortlist has to add itself (issue #1). Step 4
#: also lists kid, the account with a parental profile, which these tests leave as it arrives.
WIZARD_USERS = ("sarah", "mike", "jess", "steve")


def _pick_users(page: Page, *usernames: str) -> None:
    """Step 4: users sync from plex.tv on entry; enable the named ones."""
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_role("heading", name="Users", exact=True)).to_be_visible()

    # The owner caveat is a design requirement, not decoration: the owner CANNOT be hidden
    # from, and they must learn that here rather than from their own Home screen tonight.
    expect(page.get_by_text("Server owner", exact=True)).to_be_visible()
    expect(page.get_by_text(re.compile("hide rows from the server owner.*Collections"))).to_be_visible()

    for username in WIZARD_USERS:
        expect(page.get_by_role("cell", name=re.compile(rf"^{username}\b"))).to_be_visible(timeout=LOAD)

    # First sync pre-selects everyone (so the default click-through builds rows), so wait for that
    # to land, then turn OFF anyone this test doesn't want enabled.
    for username in WIZARD_USERS:
        expect(page.get_by_role("switch", name=f"Give {username} a row")).to_be_checked(timeout=LOAD)
    for username in WIZARD_USERS:
        if username not in usernames:
            toggle = page.get_by_role("switch", name=f"Give {username} a row")
            toggle.click()
            expect(toggle).not_to_be_checked(timeout=LOAD)


def _record_api_bodies(page: Page) -> list[tuple[str, str]]:
    """The URL and body of every API response the page reads to the end, as they arrive."""
    bodies: list[tuple[str, str]] = []

    def record(request: Request) -> None:
        response = request.response()
        if "/api/" not in request.url or response is None:
            return
        # A redirect or an event stream has no body the browser will hand back.
        with contextlib.suppress(PlaywrightError):
            bodies.append((request.url, response.text()))

    page.on("requestfinished", record)
    return bodies


def test_full_wizard_builds_real_rows(fresh_page: Page, fresh_app: ShortlistApp, fake_plex):
    """The whole wizard, start to finish, exactly as an owner would walk it."""
    page, app = fresh_page, fresh_app
    pms_url, _, state = fake_plex
    block_plex_popup(page)
    bodies = _record_api_bodies(page)

    page.goto("/")
    expect(page).to_have_url(re.compile(r"/setup$"), timeout=LOAD)

    _connect_plex(page, pms_url)
    _skip_history(page)
    _choose_no_curator(page)
    # Enable jess too: with no watch history they exercise the cold-start path, where the row
    # falls back to the default "✨ Picked for You" title (asserted below).
    _pick_users(page, "sarah", "mike", "jess")

    # --- No privacy step: rows are made private by the share-filter excludes the run writes, so the
    # wizard goes Users -> Choose your rows directly. --------------------------------------------------
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_role("heading", name="Choose your rows")).to_be_visible()

    # Only Picked for You: the Plex assertions below are about that one row.
    expect(page.get_by_role("heading", name="Your 3 rows")).to_be_visible(timeout=LOAD)
    questions = page.get_by_role("group", name="What would they like to find?")
    for box in questions.get_by_role("checkbox", checked=True).all()[::-1]:
        box.uncheck()
    expect(page.get_by_role("heading", name="Your 1 row")).to_be_visible()
    page.get_by_text("Name and size of Picked for You").click()
    page.get_by_role("button", name=re.compile(r"^Custom")).click()
    page.get_by_label("Custom row name").fill("Because you watched {top_seed}")
    # The live preview renders the template the way Plex will, not the raw template string.
    expect(page.get_by_text("Because you watched Fargo", exact=True).first).to_be_visible()

    # 10, not the 15 default: the seeded library can suggest exactly 10 unwatched titles per
    # user, so this is the largest row every user can actually fill (the engine never invents).
    size_field = page.get_by_label("How many titles")
    size_field.fill("10")
    size_field.blur()  # the free number field commits on blur
    expect(size_field).to_have_value("10")

    # Real titles from a dry run, before setup is finished and with nothing on Plex.
    page.get_by_role("button", name="Show me real titles").click()
    expect(page.get_by_role("heading", name=re.compile(r"^This is what .+ would see$"))).to_be_focused(timeout=LOAD)
    page.get_by_label("Person").select_option(label="sarah")
    preview = page.get_by_role("list", name="Rows preview")
    expect(preview.get_by_role("heading", name=re.compile(r"^Because you watched "))).to_have_count(2, timeout=SLOW)
    expect(preview.get_by_role("list")).to_have_count(2)
    assert not [c for c in state.collections.values() if any(x.lower().startswith("shortlist_") for x in c.labels)]
    page.get_by_role("button", name="Use these rows").click()

    # --- Step 7: the first real run -------------------------------------------------------
    expect(page.get_by_role("heading", name="First run")).to_be_visible(timeout=LOAD)
    page.get_by_role("button", name="Build my rows").click()

    expect(page.get_by_text("Your rows are on Plex")).to_be_visible(timeout=SLOW)
    # kid's parental profile makes Plex refuse its share filter, so the finished run says so here.
    expect(page.get_by_text("OK, 1 warning", exact=True)).to_be_visible()
    expect(page.get_by_test_id("first-run-privacy")).to_contain_text("kid can see everyone else\u2019s rows.")

    # Folded, because what to do next matters more. Jess has watched nothing, so this row has no name for them: the page
    # says why, and the Plex assertions below require that only Sarah and Mike receive rows.
    page.get_by_text("What each person got").click()
    for username in ("sarah", "mike", "jess"):
        expect(page.get_by_text(username, exact=True)).to_be_visible()
    expect(page.get_by_text(re.compile(r"^row built: \d+ picks"))).to_have_count(2)
    expect(page.get_by_text(re.compile(r"its name needs something they have watched"))).to_have_count(1)
    expect(page.get_by_text(re.compile(r"^row built from popular titles"))).to_have_count(0)

    # What setup leaves for later is named here, and again on the Dashboard.
    expect(page.get_by_role("heading", name="Good things to do next")).to_be_visible()
    page.get_by_role("button", name="Go to dashboard").click()
    expect(page.get_by_role("heading", name="Dashboard")).to_be_visible(timeout=LOAD)
    expect(page.get_by_role("list", name="Get more from Shortlist")).to_be_visible(timeout=LOAD)

    # The owner's Plex token is the keys to their server: the sign-in keeps it server-side, so nothing the
    # browser was sent on the way through may hold it.
    seen = [url for url, _ in bodies]
    assert any("/api/auth/pin/" in url for url in seen), f"the sign-in poll was not captured: {seen}"
    assert any("/api/setup/" in url for url in seen), f"no setup response was captured: {seen}"
    leaked = [url for url, body in bodies if state.owner_token in body]
    assert leaked == [], f"the Plex token reached the browser in: {leaked}"

    # --- What actually happened on the server ---------------------------------------------
    setup_state = app.api("GET", "/api/setup/state").json()
    assert setup_state["completed"] is True

    settings = app.api("GET", "/api/settings").json()
    assert settings["row.size"] == 10
    assert settings["row.name_template"] == "Because you watched {top_seed}"

    # A user gets one row per library they have picks in, so a label can map to several rows.
    rows: dict[str, list] = {}
    for collection in state.collections.values():
        for label in collection.labels:
            if label.lower().startswith("shortlist_"):
                rows.setdefault(label.lower(), []).append(collection)

    # jess has NO watch history, and this wizard set the row name to "Because you watched
    # {top_seed}" — a name that needs a watch. Since issue #84 Shortlist will not invent one, so
    # jess gets no row rather than one titled something the operator never wrote. The two people who
    # HAVE watched are unaffected, which is the line this asserts: the rule costs exactly the rows it
    # cannot name honestly, and no others.
    assert set(rows) == {"shortlist_sarah", "shortlist_mike"}, (
        "a row whose name needs a watch must be built for everyone who has one — and only them"
    )
    for label, collections in rows.items():
        # A row runs PER LIBRARY: EACH library the user has picks in fills to the chosen size on its
        # own — not one budget of 10 split across libraries. So a 'both' watcher gets a full movie
        # row AND a full TV row, and every row is big enough for Plex to render.
        for collection in collections:
            assert len(collection.item_keys) <= 10, f"{label} library row exceeds the chosen size"
            assert len(collection.item_keys) >= 2, f"{label} has a row too small for Plex to render"
            assert collection.promoted_shared_home, f"{label} was never promoted onto shared Home"
    # sarah watches movies AND TV, so she gets a full row in each of her two libraries (10 + 10).
    assert sum(len(c.item_keys) for c in rows["shortlist_sarah"]) == 20, "sarah's two library rows each fill to 10"
    # mike watches only TV, so exactly one full row of 10.
    assert sum(len(c.item_keys) for c in rows["shortlist_mike"]) == 10, "mike's single TV row fills to 10"

    # The dynamic template renders per row, from the top seed of that row's own picks — so a TV
    # row says "Because you watched <a show>", not whatever movie happened to rank first.
    assert len(rows["shortlist_sarah"]) == 2, "sarah watches movies and TV: one row in each library"
    assert {c.section_id for c in rows["shortlist_sarah"]} == {state.section_id, state.show_section_id}
    # Checked against the demo library rather than a "Movie NN" / "Show NN" prefix: those are real
    # film and show titles now, chosen so the docs screenshots look like a real library.
    films = {title for title, _year in DEMO_MOVIES}
    shows = {title for title, _year in DEMO_SHOWS}

    def seed_of(title: str) -> str:
        """The title a row is named after."""
        return strip_marker(title).removeprefix("Because you watched ")

    for collection in rows["shortlist_sarah"]:
        wanted = films if collection.section_id == state.section_id else shows
        seed = seed_of(collection.title)
        assert seed in wanted, f"a {'movie' if wanted is films else 'TV'} row is named after {seed!r}"
    # mike only watches TV, so his row must be named after a show and never after a film.
    seeded_by = seed_of(rows["shortlist_mike"][0].title)
    assert seeded_by in shows, f"mike's row is seeded by {seeded_by!r}, which is not a show"
    # And jess — no watch history, so nothing to fill {top_seed} with — gets NO row rather than
    # one Shortlist named for itself (issue #84). It used to land as the hardcoded English
    # "✨ Picked for You", which on a server with a row name in another language read as a stray row
    # appearing from nowhere, and claimed a watch that never happened over a list of merely popular
    # titles. The operator gives the row a fallback name if they want these people to have one.
    assert "shortlist_jess" not in rows
    assert not any(c.title.startswith("✨ Picked for You") for c in state.collections.values()), (
        "no collection may wear a title Shortlist invented"
    )

    # Every row carries its owner's INVISIBLE marker, so no two rows in a library share a title —
    # and a Plex collection is a tag keyed by title, so identically-titled rows would be ONE tag
    # holding everyone's picks. Users still read exactly the title they were promised.
    accounts = {user.username.lower(): user.id for user in state.users.values()}
    for label, collections in rows.items():
        account_id = accounts[label.removeprefix("shortlist_")]
        for collection in collections:
            assert collection.title.endswith(row_marker(account_id)), (
                f"{label}'s row has no marker — it shares a collection tag with everyone else's"
            )
    for library in (state.section_id, state.show_section_id):
        titles = [c.title for c in state.collections.values() if c.section_id == library]
        assert len(titles) == len(set(titles)), f"two rows share a collection tag in library {library}"

    # Every user's share now excludes the OTHER users' labels — the whole point of the product.
    # jess is excluded too, though jess got no row: a run hides everyone who might get one before it builds any,
    # and a later run trims the names that turned out to hide nothing. 203 is jess: both rows are hidden from them.
    # Plus the account's seven group excludes. Order within the clause is the order the labels were merged in.
    sarah_filter = split_exclude_filter(state.users[201].filters["filterMovies"])
    assert sarah_filter == (["Shortlist_jess", "Shortlist_mike"], group_excludes(group_code_of(fresh_app, "sarah")))
    mike_filter = split_exclude_filter(state.users[202].filters["filterMovies"])
    assert mike_filter == (["Shortlist_jess", "Shortlist_sarah"], group_excludes(group_code_of(fresh_app, "mike")))
    # One clause, exactly these two person labels and the account's own group excludes.
    jess_filter = split_exclude_filter(state.users[203].filters["filterMovies"])
    assert jess_filter == (["Shortlist_mike", "Shortlist_sarah"], group_excludes(group_code_of(fresh_app, "jess")))
    # And nothing empty ever reaches a filter — `label!=A,,B` is malformed and fails OPEN.
    for user in state.users.values():
        assert ",," not in (user.filters.get("filterMovies") or "")
        assert not (user.filters.get("filterMovies") or "").endswith(",")

    run = app.api("GET", "/api/runs").json()[0]
    assert run["status"] == "ok"
    assert run["dry_run"] is False
    assert run["stats"]["users_ok"] == 3


def test_choosing_a_local_curator_saves_its_url(fresh_page: Page, fresh_app: ShortlistApp, fake_plex):
    """A self-hosted server takes a URL and no key. That key used to be unknown to the settings
    store, so the whole payload 422'd — taking curator.provider down with it and blocking setup.

    One card now covers Ollama, llama.cpp, LM Studio, vLLM and LocalAI: they all speak the same
    OpenAI-compatible API, so a card per runtime was one capability wearing several hats."""
    page, app = fresh_page, fresh_app
    pms_url, _, _ = fake_plex
    block_plex_popup(page)

    page.goto("/")
    _connect_plex(page, pms_url)
    _skip_history(page)

    page.get_by_role("radio", name="Your own server").check()
    page.get_by_label("Server URL").fill("http://127.0.0.1:11434")
    page.get_by_role("button", name="Save & test").click()
    page.get_by_role("button", name="Save anyway").click(timeout=LOAD)  # Nothing answers there.

    app.wait_for_setting("curator.provider", "openai_compatible", timeout_s=5)
    settings = app.api("GET", "/api/settings").json()
    assert settings["curator.openai_base_url"] == "http://127.0.0.1:11434"


def test_wizard_resumes_on_the_same_step_after_a_reload(fresh_page: Page, fresh_app: ShortlistApp, fake_plex):
    """A refresh mid-wizard must not restart it: progress is persisted server-side per step."""
    page = fresh_page
    pms_url, _, _ = fake_plex
    block_plex_popup(page)

    page.goto("/")
    _connect_plex(page, pms_url)
    _skip_history(page)
    _choose_no_curator(page)

    def saved() -> dict:
        return fresh_app.api("GET", "/api/setup/state").json()

    # Nothing on screen says when the choice has been saved.
    fresh_app.wait_for(lambda: saved()["state"].get("curator_provider") == "none", lambda: f"never saved: {saved()}")
    assert saved()["step"] == 3
    assert saved()["completed"] is False

    page.reload()

    # Same step, same choices — and the link survives without re-authenticating with Plex.
    expect(page.get_by_role("heading", name="Connect an AI (optional)")).to_be_visible(timeout=LOAD)
    expect(page.get_by_role("radio", name="No AI for now")).to_be_checked()
    page.get_by_role("button", name="Back").click()
    page.get_by_role("button", name="Back").click()
    expect(page.get_by_text(f"Linked to {FakePlexState.friendly_name}")).to_be_visible()

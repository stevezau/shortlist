"""E2E: an AI agent row, from the add-a-row tile to the row on Plex and what it looked up (#291).

Full stack: the built SPA and the real API, the fake PMS and TMDB, and the real agent loop and library index.
Only the AI provider is faked, at the `make_curator` boundary: it searches the library once, then builds a row
from the ids that search handed it.
"""

from __future__ import annotations

import copy
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.agent_support import IDEA_NAME, NAME, PROMPT, REASON, FakeAgent
from tests.e2e.conftest import ShortlistApp
from tests.e2e.e2e_support import pick_new_list_cadence, pick_row_kind
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
RUN = 90_000


@pytest.fixture
def agent(app: ShortlistApp, monkeypatch) -> FakeAgent:
    fake = FakeAgent()
    monkeypatch.setattr("shortlist.server.services.runs.context_builder.make_curator", lambda provider, **kwargs: fake)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"
    return fake


def test_an_agent_row_is_tried_added_given_a_list_and_built(
    page: Page, app: ShortlistApp, agent: FakeAgent, reset_fake_plex: FakePlexState
):
    # 1. The AI row tile, set to make a new list on a schedule, carries the question into the full editor.
    page.goto("/rows")
    expect(page.get_by_role("heading", name="Rows", exact=True)).to_be_visible(timeout=LOAD)
    pick_row_kind(page, "AI row")
    pick_new_list_cadence(page)
    page.get_by_label("What should this row be?").fill(PROMPT)
    page.get_by_role("button", name="Continue").click()
    prompt = page.get_by_label("What should this row do?")
    expect(prompt).to_have_value(PROMPT, timeout=LOAD)

    # 2. Try it: the list and what was looked up, with nothing saved and nothing written to Plex.
    before = copy.deepcopy(reset_fake_plex.collections)
    page.get_by_role("region", name="Try it").get_by_role("button", name="Try it", exact=True).click()
    titles = page.get_by_role("list", name="Titles")
    expect(titles.get_by_role("listitem")).to_have_count(8, timeout=RUN)
    looked_up = page.get_by_role("region", name="Try it")
    expect(
        looked_up.get_by_text("Your library: ", exact=False)
        .or_(looked_up.get_by_text("Your library", exact=True))
        .first
    ).to_be_visible()
    expect(page.get_by_text("2,400 tokens", exact=False)).to_be_visible()
    assert reset_fake_plex.collections == before
    assert not any(c["theme_mode"] == "agent" for c in app.api("GET", "/api/collections").json())
    assert PROMPT in agent.first_messages[0]

    # 3. Adding the row saves what it should do, and no list yet.
    page.get_by_role("button", name="Add row").click()
    expect(page).to_have_url(re.compile(r"/rows$"), timeout=LOAD)
    row = next(c for c in app.api("GET", "/api/collections").json() if c["theme_mode"] == "agent")
    assert row["agent_prompt"] == PROMPT and row["build"] == "shared" and row["theme_id"] is None

    # 4. A change is remembered, and a new list is made now.
    page.goto(f"/rows/{row['id']}")
    page.get_by_label("Ask for a change").fill("Nothing too long")
    page.get_by_role("button", name="Change it").click()
    expect(page.get_by_role("list", name="Remembered changes")).to_contain_text("Nothing too long", timeout=LOAD)
    page.get_by_role("button", name="Make a new list now").click()
    latest = page.get_by_role("region", name="The latest list")
    expect(latest).to_contain_text(NAME, timeout=RUN)
    expect(latest).to_contain_text(REASON)
    expect(latest).to_contain_text("What it looked up")
    # The page takes the list's name and cost without a reload.
    expect(page.get_by_role("heading", level=1)).to_contain_text(NAME, timeout=LOAD)
    expect(page.get_by_text("Used 2,400 tokens on this row.")).to_be_visible()
    assert "Nothing too long" in agent.first_messages[-1]
    expect(page.get_by_text("unsaved change", exact=False)).to_have_count(0)

    # 5. The row builds from that list and lands on Plex under the agent's name.
    run = app.api_ok("POST", "/api/runs", json={"collection_ids": [row["id"]]}).json()
    assert app.wait_for_run(run["run_id"])["status"] == "ok"
    built = [c for c in reset_fake_plex.collections.values() if NAME in c.title]
    assert built and all(c.item_keys for c in built)
    listed = {
        pick["title"] for pick in app.api("GET", f"/api/collections/{row['id']}/agent-runs").json()["runs"][0]["picks"]
    }
    movies = reset_fake_plex.movies
    assert {movies[key].title for c in built for key in c.item_keys} <= listed

    # 6. The run's trace shows the same look-ups.
    page.goto(f"/runs/{run['run_id']}/trace/row/{row['slug']}")
    lookups = page.get_by_role("region", name="What the AI looked up")
    expect(lookups).to_contain_text("Your library", timeout=LOAD)


def test_an_idea_from_the_ai_becomes_a_row(
    page: Page, app: ShortlistApp, agent: FakeAgent, reset_fake_plex: FakePlexState
):
    before = copy.deepcopy(reset_fake_plex.collections)
    page.goto("/rows/suggested")
    page.get_by_role("button", name="Find ideas").click(timeout=LOAD)

    idea = page.get_by_role("listitem", name=IDEA_NAME)
    expect(idea).to_be_visible(timeout=RUN)
    expect(idea.get_by_role("list", name=f"Titles for {IDEA_NAME}").get_by_role("listitem")).to_have_count(8)
    idea.get_by_text("What Shortlist counted").click()
    expect(idea.get_by_text("The libraries hold", exact=False)).to_be_visible()

    idea.get_by_role("link", name="Set up this row").click()
    expect(page.get_by_label("What should this row do?")).to_have_value(PROMPT, timeout=LOAD)
    page.get_by_role("button", name="Add row", exact=True).click()
    expect(page).to_have_url(re.compile(r"/rows$"), timeout=LOAD)

    row = next(c for c in app.api("GET", "/api/collections").json() if c["theme_mode"] == "agent")
    assert (row["name"], row["agent_prompt"], row["build"], row["media"]) == (IDEA_NAME, PROMPT, "shared", "movie")
    assert reset_fake_plex.collections == before
    page.goto("/rows/suggested")
    expect(page.get_by_role("link", name="You have this row")).to_be_visible(timeout=LOAD)


def test_an_ai_row_chosen_with_suggest_rows_gets_its_list_and_is_built_by_one_run(
    page: Page, app: ShortlistApp, agent: FakeAgent, reset_fake_plex: FakePlexState
):
    page.goto("/rows/suggested")
    for name in ("More like what they just watched", "Films for the season"):
        page.get_by_role("checkbox", name=name).uncheck(timeout=LOAD)
    expect(page.get_by_role("checkbox", name="What people are talking about")).to_be_checked()
    page.get_by_role("button", name="Show me real titles").click()
    expect(page.get_by_text("The AI makes this list when the row is first built.")).to_be_visible(timeout=LOAD)
    page.get_by_role("button", name="Put these rows on Plex").click()

    expect(page).to_have_url(re.compile(r"/runs/\d+$"), timeout=LOAD)
    assert app.wait_for_run(int(page.url.rsplit("/", 1)[1]))["status"] == "ok"
    built = [c for c in reset_fake_plex.collections.values() if NAME in c.title]
    assert built and all(c.item_keys for c in built)

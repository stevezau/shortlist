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

from shortlist.engine.curator.base import AgentTurn, ToolCall
from tests.e2e.conftest import ShortlistApp
from tests.e2e.e2e_support import pick_row_kind
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
RUN = 90_000
PROMPT = "The best rated films we own, for a quiet weekend"
NAME = "Quiet weekend"
REASON = "One of the best rated here"


class _FakeAgent:
    """The AI provider: one look-up, then a row of eight films from what came back."""

    name = "anthropic"
    can_complete = True
    supports_tools = True
    last_tokens = 1200

    def __init__(self) -> None:
        self.first_messages: list[str] = []

    def converse(self, system, conversation, tools, *, max_tokens: int = 8000) -> AgentTurn:
        if len(conversation) == 1:
            self.first_messages.append(conversation[0].text)
            call = ToolCall("call-1", "search_library", {"words": "", "kind": "movie"})
        else:
            ids = re.findall(r"^(m\d+) \|", conversation[-1][0].text, re.MULTILINE)
            call = ToolCall(
                "call-2",
                "build_row",
                {
                    "name": NAME,
                    "idea": "Films that reward an unhurried evening.",
                    "titles": [{"id": identifier, "reason": REASON} for identifier in ids[:8]],
                },
            )
        return AgentTurn(text="", calls=(call,), stop="tools", raw=None)


@pytest.fixture
def agent(app: ShortlistApp, monkeypatch) -> _FakeAgent:
    fake = _FakeAgent()
    for module in ("shortlist.server.services.agents.lists", "shortlist.server.services.runs.context_builder"):
        monkeypatch.setattr(f"{module}.make_curator", lambda provider, **kwargs: fake)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"
    return fake


def test_an_agent_row_is_tried_added_given_a_list_and_built(
    page: Page, app: ShortlistApp, agent: _FakeAgent, reset_fake_plex: FakePlexState
):
    # 1. The AI agent tile opens the full editor with what it will do already written.
    page.goto("/rows")
    expect(page.get_by_role("heading", name="Rows", exact=True)).to_be_visible(timeout=LOAD)
    pick_row_kind(page, "AI agent")
    page.get_by_role("button", name="Continue").click()
    prompt = page.get_by_label("What should this row do?")
    expect(prompt).to_be_visible(timeout=LOAD)
    prompt.fill(PROMPT)

    # 2. Try it: the list and what was looked up, with nothing saved and nothing written to Plex.
    before = copy.deepcopy(reset_fake_plex.collections)
    page.get_by_role("region", name="Try it").get_by_role("button", name="Try it", exact=True).click()
    titles = page.get_by_role("list", name="Titles")
    expect(titles.get_by_role("listitem")).to_have_count(8, timeout=RUN)
    expect(
        page.get_by_text("Your library: ", exact=False).or_(page.get_by_text("Your library", exact=True)).first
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
    lookups = page.get_by_role("region", name="What the agent looked up")
    expect(lookups).to_contain_text("Your library", timeout=LOAD)

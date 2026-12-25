import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RunStatTiles } from "@/components/runs/run-stat-tiles";
import { makeTilesRun } from "@/test/run-fixtures";

/**
 * A run that failed before it built anything must not caption its zeros as if it had run.
 *
 * Issue #139: Plex was unreachable, the run errored at the start, and the tiles read "0 — nothing
 * was due" and "0 — built, but not promoted". Neither was true: nothing was considered or built.
 */


/** Leaves every username as it is, for the tiles that name nobody. */
const sameName = (username: string) => username;

function renderFailedRun(overrides: Record<string, unknown>) {
  const run = makeTilesRun({
    id: 130,
    status: "error",
    started_at: "2026-09-30T05:25:00Z",
    began_at: "2026-09-30T05:25:00Z",
    finished_at: "2026-09-30T05:26:34Z",
    error: "Shortlist could not reach Plex at http://pms:32400: it did not answer in time.",
    stats: { error: "Shortlist could not reach Plex." },
    ...overrides,
  });
  render(<RunStatTiles run={run} displayName={sameName} />);
}

describe("the tiles of a run that failed", () => {
  it("say nothing was built when the run stopped at the start", () => {
    renderFailedRun({});

    expect(screen.getByText("(none were built)")).toBeInTheDocument();
    expect(screen.getByText("nobody was built")).toBeInTheDocument();
    expect(screen.queryByText("nothing was due")).toBeNull();
    expect(screen.queryByText("built, but not promoted")).toBeNull();
  });

  it("still say people were built but not promoted when they were", () => {
    renderFailedRun({ stats: { users_ok: 2, users_error: 0 } });

    expect(screen.getByText("built, but not promoted")).toBeInTheDocument();
  });

  it("leave a clean run that had nothing due without a caption", () => {
    renderFailedRun({ status: "ok", error: null, stats: { users_ok: 0 } });

    expect(screen.queryByText("nothing was due")).toBeNull();
    expect(screen.queryByText("none were built")).toBeNull();
    expect(screen.getByText("Rows built").closest("p")?.textContent).toBe("Rows built 0");
  });
});

describe("the tiles of a run stopped before anyone's turn", () => {
  it("say it was stopped, not that nothing was due or missing", () => {
    // Live run 77: a dry run cancelled after a minute, before its first person. Its zeros read as a
    // clean night: "nothing was due" and "nothing new was missing".
    renderFailedRun({
      status: "aborted",
      dry_run: true,
      error: null,
      stats: { users_skipped: 46, requests_queued: 0, requests_wanted: 0 },
    });

    expect(screen.getByText("(stopped before any were built)")).toBeInTheDocument();
    expect(screen.getByText("(the run was stopped)")).toBeInTheDocument();
    expect(screen.queryByText("nothing was due")).toBeNull();
    expect(screen.queryByText(/nothing new was missing/)).toBeNull();
  });
});

/**
 * The REQUESTED tile has to explain its own zero.
 *
 * Audit round 16, 2026-08-18: `requests_pool` / `requests_examined` reached the run stats but nothing
 * read them, so "0 requested" still said nothing — and the guide told the owner to look at numbers
 * the UI never showed. A bare zero reads the same whether nothing was wanted, the floors emptied the
 * pool, or the gate ran out of lookups before reaching anything good. Only the last is actionable,
 * and telling them apart used to mean reading the container log by hand.
 */


function renderTiles(stats: Record<string, unknown>) {
  render(<RunStatTiles run={makeTilesRun({}, stats)} displayName={sameName} />);
}

describe("sources that failed", () => {
  it("names each one and how many people it failed for", () => {
    renderTiles({ failed_sources: { llm_web: 12, trakt: 1 } });
    expect(screen.getByText("AI web search for 12 people, Trakt for 1 person")).toBeInTheDocument();
  });

  it("says nothing when none failed", () => {
    renderTiles({ failed_sources: {} });
    expect(screen.queryByText(/Sources that failed/)).not.toBeInTheDocument();
  });
});

describe("the REQUESTED tile", () => {
  it("names the floors when they emptied the pool", () => {
    renderTiles({ requests_pool: 0 });
    expect(
      screen.getByText(/nothing cleared the demand or year limits/),
    ).toBeInTheDocument();
  });

  it("names an MDBList outage instead of blaming the rating floor", () => {
    renderTiles({ requests_pool: 400, requests_examined: 400, requests_ratings_unavailable: true });
    expect(screen.getByText(/MDBList couldn't be reached/)).toBeInTheDocument();
    expect(screen.queryByText(/rating limit/)).not.toBeInTheDocument();
  });

  it("says how far the gate got when it stopped short — the actionable case", () => {
    renderTiles({ requests_pool: 400, requests_examined: 100 });
    expect(screen.getByText(/rated 100 of 400/)).toBeInTheDocument();
    // Not "wanted": both numbers are sums of per-row checks, so on a multi-row run they double-count
    // a title two rows share — while the `requests_wanted` on the same card is distinct. The two
    // disagreed in print (release review 2026-08-18).
    expect(screen.queryByText(/of 400 wanted/)).not.toBeInTheDocument();
  });

  it("blames the rating limit when everything was rated", () => {
    // Telling this owner to raise the lookup budget would be advice that cannot possibly work.
    renderTiles({ requests_pool: 40, requests_examined: 40 });
    expect(screen.getByText(/rated all 40/)).toBeInTheDocument();
    expect(screen.queryByText(/40 wanted/)).not.toBeInTheDocument();
  });

  it("drops the explanation once something was sent", () => {
    renderTiles({
      titles_requested: 3,
      requests_pool: 40,
      requests_examined: 40,
    });
    expect(screen.queryByText(/rated all/)).toBeNull();
    expect(screen.queryByText(/nothing cleared/)).toBeNull();
    expect(screen.getByText("Requested").closest("p")?.textContent).toBe("Requested 3");
  });

  it("still prefers a real config warning over the explanation", () => {
    renderTiles({
      requests_pool: 0,
      requests_warnings: ["Radarr not fully configured"],
    });
    expect(screen.getByText(/Radarr not fully configured/)).toBeInTheDocument();
  });
});

describe("the REQUESTED tile when titles are waiting", () => {
  // Round 31, 2026-08-18: caught on a REAL run. `auto_min_demand` had just been raised, so five
  // titles cleared the gate and went to the inbox — and the tile said "none good enough", which is
  // false and points at the wrong setting entirely.
  it("says how many are waiting rather than blaming the rating", () => {
    renderTiles({
      requests_queued: 5,
      requests_waiting: 5,
      requests_pool: 100,
      requests_examined: 88,
    });
    expect(screen.getByText(/5 awaiting approval/)).toBeInTheDocument();
    expect(screen.queryByText(/none good enough/)).toBeNull();
  });

  it("does not claim titles wait when they were already requested or in the library", () => {
    renderTiles({ requests_queued: 32, requests_waiting: 0, requests_pool: 100, requests_examined: 100 });
    expect(screen.queryByText(/awaiting approval/)).toBeNull();
    expect(screen.queryByText(/none good enough/)).toBeNull();
    expect(screen.getByText("Requested").closest("p")?.textContent).toBe("Requested 0");
  });

  it("still blames the gate when nothing qualified at all", () => {
    renderTiles({
      requests_queued: 0,
      requests_pool: 100,
      requests_examined: 88,
    });
    expect(screen.getByText(/rated 88 of 100/)).toBeInTheDocument();
  });
});

describe("a run recorded before the queued count existed", () => {
  it("does not claim none were good enough", () => {
    // ABSENT is not zero. The stats blob is a record of what THAT run reported, so a historic run
    // cannot tell us whether titles are waiting — asserting "none good enough" would point the
    // reader at the rating floor on no evidence.
    renderTiles({ requests_queued: undefined, requests_pool: 100, requests_examined: 88 });
    expect(screen.queryByText(/none good enough/)).toBeNull();
    expect(screen.queryByText(/awaiting approval/)).toBeNull();
    expect(screen.getByText("Requested").closest("p")?.textContent).toBe("Requested 0");
  });
});

describe("a run with nothing missing is not a floors problem", () => {
  // Architecture review, 2026-08-18: `pool === 0` is ALSO what a healthy run on a complete library
  // produces, so "nothing cleared the demand or year limits" reported a fault where there is none.
  // `requests_wanted` was declared in the types but never emitted, so the tile could not tell.
  it("says nothing, rather than blaming the floors", () => {
    // "new" because `wanted` is net of handled: a run whose whole inbox was rejected lands here too,
    // and those titles are still missing — just already dealt with.
    renderTiles({ requests_wanted: 0, requests_pool: 0 });
    expect(screen.queryByText(/nothing cleared the demand or year limits/)).toBeNull();
    expect(screen.queryByText(/nothing new was missing/)).toBeNull();
    expect(screen.getByText("Requested").closest("p")?.textContent).toBe("Requested 0");
  });

  it("still blames the floors when titles were wanted and none got through", () => {
    renderTiles({ requests_wanted: 700, requests_pool: 0 });
    expect(
      screen.getByText(/nothing cleared the demand or year limits/),
    ).toBeInTheDocument();
  });
});

/**
 * The AI TOKENS tile has to keep saying where the tokens went.
 *
 * Splitting the total into input and output (06178b83) replaced the hint outright, so a run that
 * recorded both the split and the per-step breakdown showed only "N in · M out". The split and the
 * steps now sit in the tooltip together, so neither is dropped.
 */


function renderTokenTile(stats: Record<string, unknown>): { tile: HTMLElement; title: string } {
  render(<RunStatTiles run={makeTilesRun({}, stats)} displayName={sameName} />);
  const tile = screen.getByText("AI tokens").closest<HTMLElement>("[title]");
  if (!tile) throw new Error("the AI tokens tile did not render");
  return { tile, title: tile.getAttribute("title") ?? "" };
}

describe("the AI TOKENS tile", () => {
  it("shows only the total on the line and keeps input, output and steps in the tooltip", () => {
    const { tile, title } = renderTokenTile({
      llm_tokens: 520088,
      llm_output_tokens: 20088,
      llm_tokens_by_step: { curate: 52625, llm_web: 467463 },
    });

    expect(tile).toHaveTextContent("AI tokens 520,088");
    expect(tile).not.toHaveTextContent(" in");
    // Every other fact on the strip has an icon; this one must too.
    expect(tile.querySelector("svg")).not.toBeNull();
    expect(title).toContain("500,000 in, 20,088 out");
    expect(title).toContain("web search 467,463, final picks 52,625");
  });

  it("does not repeat the total as a one-step breakdown", () => {
    const { title } = renderTokenTile({
      llm_tokens: 360939,
      llm_output_tokens: 90782,
      llm_tokens_by_step: { llm_web: 360939 },
    });

    expect(title).toContain("270,157 in, 90,782 out");
    expect(title).not.toContain("web search");
  });

  it("shows only input and output when the run recorded the split but no steps", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088, llm_output_tokens: 20088 });

    expect(title).toContain("500,000 in, 20,088 out");
    expect(title).not.toMatch(/web search|final picks/);
  });

  it("keeps the steps without a split for a run recorded before the split", () => {
    const { title } = renderTokenTile({
      llm_tokens: 520088,
      llm_tokens_by_step: { curate: 52625, llm_web: 467463 },
    });

    expect(title).toContain("web search 467,463, final picks 52,625");
    expect(title).not.toContain(" in, ");
  });

  it("says input plus output for a run recorded before either was measured", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088 });

    expect(title).toContain("Input plus output tokens");
    expect(title).not.toMatch(/web search|final picks| in, /);
  });

  it("says nothing about vendor caching in the tooltip", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088 });

    expect(title).not.toMatch(/cache/i);
  });
});

/** The run summary says how much of what a run delivered the AI web search found (#152). */


function renderShare(web_share: unknown) {
  render(<RunStatTiles run={makeTilesRun({ web_share })} displayName={sameName} />);
}

describe("the AI-search share line", () => {
  it("shows the share of all rows and of the Picked for You row", () => {
    renderShare({ picked: 0.06, all: 0.27 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("Titles from AI web search 27% (Picked for You: 6%)");
  });

  it("leaves the Picked for You figure out when the run delivered none", () => {
    renderShare({ picked: null, all: 0.5 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("50%");
    expect(line).not.toHaveTextContent("Picked for You");
  });

  it("leaves the Picked for You figure out when it equals the overall one", () => {
    renderShare({ picked: 0.19, all: 0.19 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("19%");
    expect(line).not.toHaveTextContent("Picked for You");
  });

  it("is hidden when the run did not use the AI web search", () => {
    renderShare(null);
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });

  it("is hidden when the run delivered no picks", () => {
    renderShare({ picked: null, all: null });
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });

  it("is hidden on a run recorded before the figure existed", () => {
    render(<RunStatTiles run={makeTilesRun()} displayName={sameName} />);
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });
});

describe("the Rows built count", () => {
  const rowsBuilt = () => screen.getByText("Rows built").closest("p")?.textContent;
  const person = (status: string, breakdown: unknown[] = []) => ({
    slug: "sam",
    status,
    rows_considered: { "hidden-gems": "due" },
    breakdown,
  });

  it.each(["error", "skipped", "ok"])("does not count a row that was only due (person %s, nothing delivered)", (status) => {
    renderFailedRun({ status: "ok", error: null, users: [person(status)] });

    expect(rowsBuilt()).toBe("Rows built 0");
  });

  it("counts a row once somebody got picks in it", () => {
    const delivered = { row_slug: "hidden-gems", picks: [{ title: "Arrival" }] };
    renderFailedRun({ status: "ok", error: null, users: [person("ok", [delivered]), person("error")] });

    expect(rowsBuilt()).toBe("Rows built 1 (1 per person)");
  });
});

describe("the Privacy tile", () => {
  it("names an account the run built nothing for by its display name", () => {
    const privacy = {
      can_see_others: [],
      unreadable_filters: [],
      filters_not_enforced: [],
      unchecked: [],
      write_failed: ["kid_7"],
      left_alone: [],
    };
    const displayName = (username: string) => (username === "kid_7" ? "Robin" : username);

    render(<RunStatTiles run={makeTilesRun({ privacy })} displayName={displayName} />);

    expect(screen.getByText(/Couldn’t save share filters for Robin/)).toBeInTheDocument();
  });
});

describe("the AI poster count", () => {
  it("shows what was drawn and what failed beside the tokens", () => {
    renderFailedRun({ status: "ok", error: null, stats: { users_ok: 1, ai_posters_made: 3, ai_posters_failed: 1 } });

    expect(screen.getByText("AI posters").closest("p")?.textContent).toBe("AI posters 3 (1 failed)");
  });

  it("is left out of a run that asked for none", () => {
    renderFailedRun({ status: "ok", error: null, stats: { users_ok: 1, ai_posters_made: 0, ai_posters_failed: 0 } });

    expect(screen.queryByText("AI posters")).toBeNull();
  });
});

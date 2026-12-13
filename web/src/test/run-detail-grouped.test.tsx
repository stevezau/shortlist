import { run, expandRows, renderDetail, resetWithTwoRows, getRun, getRunLog } from "@/test/run-detail-support";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

describe("RunDetailPage — grouped by library", () => {
  beforeEach(resetWithTwoRows);

  it("says why a person's rows are identical to last night's, above their picks", async () => {
    // The second run of a night redelivers most people unchanged. Without this the panel shows the
    // same titles as the run before it and says nothing, which reads as a run that did nothing
    // rather than one that decided there was nothing to do.
    const detail = run([
      {
        row_slug: "picked",
        row_title: "✨ Picked for You",
        library_key: "1",
        library_title: "Movies",
        added: [],
        removed: [],
        kept: ["Saving Private Ryan"],
        deleted: [],
        created: false,
        picks: [
          {
            rank: 1,
            rating_key: 0,
            title: "Saving Private Ryan",
            reason: "war epic",
            seed_title: "Pressure",
            sources: ["tmdb_similar"],
            affinity: 0.42,
          },
        ],
      },
    ]);
    // Mapped rather than indexed: `noUncheckedIndexedAccess` makes `users[0]` possibly undefined,
    // and this fixture has exactly one person in it.
    detail.users = detail.users.map((user) => ({
      ...user,
      reason:
        "It wasn't any of their rows' night to rebuild, so last run's titles were redelivered unchanged.",
    }));
    getRun.mockResolvedValue(detail);
    renderDetail();

    await expandRows();

    expect(
      await screen.findByText(/night to rebuild, so last run's titles/),
    ).toBeInTheDocument();
  });

  it("shows each library as its own group with its own picks, not one merged list", async () => {
    getRun.mockResolvedValue(
      run([
        {
          row_slug: "picked",
          row_title: "✨ Picked for You",
          library_key: "1",
          library_title: "Movies",
          added: ["Saving Private Ryan"],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Saving Private Ryan",
              reason: "war epic",
              seed_title: "Pressure",
              sources: ["tmdb_similar"],
              affinity: 0.42,
            },
          ],
        },
        {
          row_slug: "picked",
          row_title: "✨ Picked for You",
          library_key: "2",
          library_title: "TV Shows",
          added: ["Deadliest Catch"],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Deadliest Catch",
              reason: "survival series",
              seed_title: "Gold Rush",
              sources: [],
              affinity: null,
            },
          ],
        },
      ]),
    );

    renderDetail();

    await expandRows();

    // A row spanning two libraries shows them as TABS — the selected library's picks only, so the
    // page stays short. Movies is selected first; TV Shows appears when you click it.
    expect(
      within(await screen.findByRole("group", { name: /librar/i })).getByRole(
        "button",
        { name: /Movies/ },
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("group", { name: /librar/i })).getByRole(
        "button",
        { name: /TV Shows/ },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/war epic/)).toBeInTheDocument();
    // This page is where "why did it pick that?" gets asked, and it has its OWN pick renderer
    // rather than using PickList — so the provenance line has to be asserted here separately.
    // Just the match quality now. "suggested by TMDB" was dropped from this line because it put
    // the word TMDB three times in one row — the score, the source, and the link chip.
    expect(
      screen.getByText(/loosely related/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/survival series/)).not.toBeInTheDocument();

    await userEvent.click(
      within(screen.getByRole("group", { name: /librar/i })).getByRole(
        "button",
        { name: /TV Shows/ },
      ),
    );
    expect(screen.getByText(/survival series/)).toBeInTheDocument();
    expect(screen.queryByText(/war epic/)).not.toBeInTheDocument();
  });

  it("shows the finished-run stats as at-a-glance tiles", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 2,
      users_error: 1,
      titles_added: 5,
      titles_removed: 3,
      titles_requested: 4,
      llm_tokens: 377428,
      llm_tokens_by_step: { curate: 251295, llm_web: 126133 },
      exa_searches: 46,
    };
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    // Duration is computed from started_at → finished_at (04:18 → 04:24 = 6 minutes).
    expect((await screen.findAllByText("Duration"))[0]).toBeInTheDocument();
    expect(screen.getByText("6m 0s")).toBeInTheDocument();
    expect(screen.getByText("People").parentElement?.textContent).toContain("1 failed");
    expect(screen.getByText("1 failed")).toBeInTheDocument(); // 1 of the 3 users errored
    expect(screen.getByText("+5 / −3")).toBeInTheDocument();
    expect(screen.getByText("377,428")).toBeInTheDocument();
    expect(screen.getByText("AI tokens").closest("[title]")?.getAttribute("title")).toMatch(
      /final picks 251,295/,
    );
    expect(screen.getByText("Web searches")).toBeInTheDocument();
    expect(screen.getByText("46")).toBeInTheDocument();
  });

  it("shows cache hits so a fully-cached run doesn't look like the source did nothing", async () => {
    // The bug that misread a large production server run: a warm shared cache means almost nothing is billed, so the
    // tile read a bare "1" and looked broken. It must show what the cache served, not just the bill.
    const r = run([]);
    r.stats = {
      users_ok: 47,
      users_error: 0,
      titles_requested: 0,
      llm_tokens: 691422,
      // 7, not 1: the Rows-built tile also renders a small integer, and "1" appearing twice made
      // this assertion ambiguous rather than wrong.
      exa_searches: 7,
      exa_cache_hits: 793,
    };
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect((await screen.findAllByText("Web searches"))[0]).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument(); // actually searched
    expect(screen.getByText(/793 more from cache/)).toBeInTheDocument();
  });

  it("hides the AI/Exa tiles and says nothing under People on a clean AI-free run", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 3,
      users_error: 0,
      titles_added: 0,
      titles_removed: 0,
      titles_requested: 0,
      llm_tokens: 0,
      exa_searches: 0,
    };
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect((await screen.findAllByText("People"))[0]).toBeInTheDocument();
    expect(screen.queryByText("all succeeded")).toBeNull();
    // No AI this run → those tiles don't render at all (0-value tiles would be noise).
    expect(screen.queryByText("AI tokens")).not.toBeInTheDocument();
    expect(screen.queryByText("Web searches")).not.toBeInTheDocument();
  });

  it("still says what a legacy run's AI-tokens total counts, and whether cached input is in it", async () => {
    const r = run([]);
    r.stats = { users_ok: 1, users_error: 0, llm_tokens: 9000 }; // legacy run: total but no split
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect((await screen.findAllByText("9,000"))[0]).toBeInTheDocument();
    expect(screen.getByText("AI tokens").closest("[title]")).toHaveAttribute(
      "title",
      "Input plus output tokens. Cached input counts for OpenAI and Gemini, not for Claude.",
    );
  });

  it("splits the AI tokens into input and output, which are billed at different rates", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 1,
      users_error: 0,
      llm_tokens: 360699,
      llm_output_tokens: 60699,
      llm_tokens_by_step: { llm_web: 360699 },
    };
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    const tile = (await screen.findByText("AI tokens")).closest("[title]");
    expect(tile?.getAttribute("title")).toContain("300,000 in, 60,699 out");
  });

  it("says what the AI-token figure counts, cache included", async () => {
    const r = run([]);
    r.stats = { users_ok: 1, users_error: 0, llm_tokens: 9000, llm_output_tokens: 1000 };
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    const tile = await screen.findByText("AI tokens");
    expect(tile.closest("[title]")?.getAttribute("title")).toBe(
      "8,000 in, 1,000 out. Cached input counts for OpenAI and Gemini, not for Claude.",
    );
  });

  it("renders the row title for the SELECTED library, not the first one", async () => {
    // A `{library_name}` title renders differently per library. The header must follow the tab —
    // it used to stay stuck on the first library's title even after switching tabs.
    getRun.mockResolvedValue(
      run([
        {
          row_slug: "picked",
          row_title: "Movies Picked for You",
          library_key: "1",
          library_title: "Movies",
          added: [],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Heat",
              reason: "crime",
              seed_title: "",
              sources: [],
              affinity: null,
            },
          ],
        },
        {
          row_slug: "picked",
          row_title: "TV Shows Picked for You",
          library_key: "2",
          library_title: "TV Shows",
          added: [],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Fargo",
              reason: "crime",
              seed_title: "",
              sources: [],
              affinity: null,
            },
          ],
        },
      ]),
    );

    renderDetail();

    await expandRows();

    expect(
      (await screen.findAllByText("Movies Picked for You"))[0],
    ).toBeInTheDocument();
    expect(
      screen.queryByText("TV Shows Picked for You"),
    ).not.toBeInTheDocument();

    await userEvent.click(
      within(screen.getByRole("group", { name: /librar/i })).getByRole(
        "button",
        { name: /TV Shows/ },
      ),
    );
    expect(screen.getByText("TV Shows Picked for You")).toBeInTheDocument();
    expect(screen.queryByText("Movies Picked for You")).not.toBeInTheDocument();
  });

  it("groups entries by row, so two different rows render as separate groups", async () => {
    getRun.mockResolvedValue(
      run([
        {
          row_slug: "picked",
          row_title: "✨ Picked for You",
          library_key: "1",
          library_title: "Movies",
          added: ["A"],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "A",
              reason: "a",
              seed_title: null,
              sources: [],
              affinity: null,
            },
          ],
        },
        {
          row_slug: "hidden_gems",
          row_title: "💎 Hidden Gems",
          library_key: "1",
          library_title: "Movies",
          added: ["B"],
          removed: [],
          kept: [],
          deleted: [],
          created: true,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "B",
              reason: "b",
              seed_title: null,
              sources: [],
              affinity: null,
            },
          ],
        },
      ]),
    );

    renderDetail();

    await expandRows();

    // Each row shows as its own group header — not collapsed into one.
    expect(
      (await screen.findAllByText("✨ Picked for You"))[0],
    ).toBeInTheDocument();
    expect(screen.getAllByText("💎 Hidden Gems")[0]).toBeInTheDocument();
  });

  it("shows the run's activity log, seeded from the server buffer", async () => {
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([
      {
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "guest",
        stage: "curating",
        counts: { candidates: 120 },
      },
    ]);

    renderDetail("?tab=log");

    // The stage renders with its human label + the count detail.
    expect(await screen.findByText(/curating with AI/)).toBeInTheDocument();
    expect(screen.getByText(/120 candidates/)).toBeInTheDocument();
  });

});

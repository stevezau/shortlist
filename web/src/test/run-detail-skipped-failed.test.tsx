import { run, expandRows, renderDetail, resetWithTwoRows, getRun } from "@/test/run-detail-support";
import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { RunDetail } from "@/lib/types";

function skippedUser(username: string, i: number) {
  return {
    username,
    slug: username,
    rows_considered: { picked: "due" },
    status: "skipped",
    error: null,
    reason: "There are no per-person rows to build.",
    duration_ms: 0,
    llm_tokens: 0,
    diff: {},
    picks: [],
    breakdown: [],
    id: i,
  };
}

describe("RunDetail — a skipped person is not a success", () => {
  it("groups skipped apart from succeeded when a run has all three outcomes", async () => {
    // The same "count says success, row says skipped" bug, one level down: grouping on
    // `error === null` put skipped people under the "Succeeded" heading.
    const r = run([]);
    r.stats = {
      users_ok: 1,
      users_error: 1,
      users_skipped: 1,
      titles_requested: 0,
    };
    r.users = [
      { ...skippedUser("sarah", 1), status: "ok", reason: null },
      {
        ...skippedUser("mike", 2),
        error: "boom",
        status: "error",
        reason: null,
      },
      skippedUser("jess", 3),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    await expandRows();

    expect(await screen.findByText(/Succeeded · 1/i)).toBeInTheDocument();
    expect(screen.getByText(/Skipped · 1/i)).toBeInTheDocument();
    expect(screen.getByText(/Failed · 1/i)).toBeInTheDocument();
  });

  it("does not claim 'all succeeded' when everyone was skipped", async () => {
    // The contradiction this fixes: three rows badged "Skipped" under a header reading
    // "3 · all succeeded", because the stats only ever counted error vs non-error.
    const r = run([]);
    r.stats = {
      users_ok: 0,
      users_error: 0,
      users_skipped: 3,
      titles_requested: 0,
    };
    r.users = ["sarah", "mike", "jess"].map((u, i) =>
      skippedUser(u, i),
    ) as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    // The Overview tile's hint — one of the two surfaces that used to say "succeeded".
    expect(
      await screen.findByText(/^3 skipped$/i),
    ).toBeInTheDocument();
    expect(screen.queryByText("all succeeded")).toBeNull();
  });

  it("explains a skip on the person's own panel too", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 0,
      users_error: 0,
      users_skipped: 3,
      titles_requested: 0,
    };
    r.users = ["sarah", "mike", "jess"].map((u, i) =>
      skippedUser(u, i),
    ) as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect(
      await screen.findByText(/3 skipped, nothing built/i),
    ).toBeInTheDocument();
    // …and the person panel explains WHY rather than leaving them on "Working on this person…".
    expect(
      await screen.findByText(/no per-person rows to build/i),
    ).toBeInTheDocument();
  });

  it("does not report 'no changes' for a cold-start person whose row was skipped", async () => {
    // A cold-skipped person is status `cold_start` with no picks and no breakdown — which read as
    // "No changes — this person's rows were already up to date" on the one screen whose job is
    // "what changed at 03:31", on a run that had just DELETED their collection.
    const r = run([]);
    r.stats = {
      users_ok: 1,
      users_error: 0,
      users_skipped: 0,
      titles_requested: 0,
    };
    r.users = [
      {
        ...skippedUser("jess", 1),
        status: "cold_start",
        reason:
          "Not enough watch history yet — 0 of 10 titles. The row due in this run is set to build nothing until then, so 1 already on Plex was removed.",
      },
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect(
      await screen.findByText(/not enough watch history yet/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/already up to date/i)).toBeNull();
  });
});

describe("RunDetail — shows the display name, not the bare username", () => {
  it("renders display_name (Tautulli/nickname) instead of the Plex login when present", async () => {
    // The runs view showed the raw Plex username even after a friendly name was synced — because
    // the endpoint only emitted `username`. It now carries display_name (nickname → Tautulli →
    // username); the row must render that, keeping `username` only for the avatar + search.
    const r = run([]);
    r.stats = { users_ok: 1, users_error: 0, titles_requested: 0 };
    r.users = [
      {
        ...skippedUser("guest", 1),
        status: "ok",
        reason: null,
        display_name: "Joe - Dad's Mate",
      },
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    await expandRows();

    // The name now appears in both the user sidebar row and the panel header (the sidebar shows
    // even for a single user), so assert it's present rather than unique — the point is the bare
    // Plex login "guest" never renders as text (it's kept only for the avatar + search).
    expect(
      (await screen.findAllByText("Joe - Dad's Mate")).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText("guest")).toBeNull();
  });
});

describe("RunDetail — a failed run says why", () => {
  it("explains a refused share filter instead of showing a bare 'Failed'", async () => {
    // The reason was always recorded, but lived only in stats.error which nothing rendered — so a
    // beta user with this exact failure had to read container logs to find out (issue #1).
    const r = run([]);
    r.status = "error";
    r.error = "privacy sync for alex: RuntimeError: plex.tv rejected…";
    r.promotion_blockers = [
      "alex (plex account 12345): plex.tv rejected the share-filter update for account 12345: HTTP 400",
    ];
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    expect(
      await screen.findByText(/Plex wouldn’t accept a share filter/i),
    ).toBeInTheDocument();
    // The operator needs the account and the status, not a euphemism.
    expect(screen.getByText(/HTTP 400/)).toBeInTheDocument();
    expect(screen.getByText(/plex account 12345/)).toBeInTheDocument();
    // …and the People tile must not call it a clean sweep.
    expect(screen.queryByText("all succeeded")).toBeNull();
    expect(screen.getByText("built, but not promoted")).toBeInTheDocument();
  });

  it("stays quiet on a clean run", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail("");
    await expandRows();
    // The tiles only render once a run has finished — wait for one, then assert no alarm.
    expect((await screen.findAllByText("People"))[0]).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

function failedUser(username: string, error: string) {
  return {
    username,
    slug: username,
    rows_considered: { picked: "due" },
    status: "error",
    error,
    reason: null,
    duration_ms: 0,
    llm_tokens: 0,
    diff: {},
    picks: [],
    breakdown: [],
  };
}

describe("RunDetail — 'N people failed with the same problem' (issue 7.1)", () => {
  beforeEach(resetWithTwoRows);

  it("claims commonality for two people who hit the SAME recognised error class", async () => {
    const r = run([]);
    r.stats = { users_ok: 0, users_error: 3, titles_requested: 0 };
    r.users = [
      failedUser("sarah", "HTTP 500 while updating collection 12"),
      failedUser("mike", "HTTP 500 while updating collection 99"),
      failedUser("amy", "connection refused to 10.0.0.5:32400"),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    // Explicitly the People tab: `rows` is the default now, and this banner is the People tab's.
    renderDetail("");
    await expandRows();

    // Scoped to the banner itself: the selected (first) failed person's own panel repeats the same
    // friendly sentence below it, so an unscoped query matches both and proves nothing about the
    // banner specifically.
    const commonLine = await screen.findByText(
      /people failed with the same problem/i,
    );
    const banner = commonLine.closest('[role="alert"]') as HTMLElement;
    expect(banner).toHaveTextContent(/2 people failed with the same problem/i);
    expect(banner).toHaveTextContent(/500 error/i);
  });

  it("does NOT claim commonality for two people with different unrecognised errors", async () => {
    // The bug: errorBucket used to be a pure alias of friendlyError, which returns one generic
    // sentence for anything unrecognised — so these two unrelated failures bucketed together and
    // the page asserted they were "the same problem", which was false.
    const r = run([]);
    r.stats = { users_ok: 0, users_error: 2, titles_requested: 0 };
    r.users = [
      failedUser("sarah", "KeyError: 'ratingKey'"),
      failedUser("mike", "AttributeError: NoneType has no attribute 'guid'"),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("");

    await expandRows();

    await screen.findAllByText(/failed/i);
    expect(screen.queryByText(/failed with the same problem/i)).toBeNull();
  });
});

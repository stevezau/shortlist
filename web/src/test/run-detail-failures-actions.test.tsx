import { run, renderDetail, getRun, getUsers, getRunLog, listCollections, startRun } from "@/test/run-detail-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { RunDetail } from "@/lib/types";

describe("RunDetailPage — a run that failed for PEOPLE, not for itself", () => {
  beforeEach(() => {
    getRun.mockReset();
    getUsers.mockReset();
    getUsers.mockResolvedValue([]);
    getRunLog.mockReset();
    getRunLog.mockResolvedValue([]);
    listCollections.mockReset();
    listCollections.mockResolvedValue([]);
  });

  const PLEX_409 =
    "BadRequest: (409) conflict; http://plex:32400/library/sections/2/all?id=578636 <html><head><title>Conflict</title></head></html>";

  /** Run 4 on a real 46-user server: `users_ok: 45, users_error: 1`, `stats.error` null, no
   *  promotion blockers. The page said the run failed and then rendered no banner at all. */
  function runWithFailures(
    failures: { name: string; error: string }[],
    ok = 45,
  ): RunDetail {
    const base = run([]);
    return {
      ...base,
      status: "error",
      error: null,
      promotion_blockers: [],
      privacy: null,
      stats: {
        users_ok: ok,
        users_error: failures.length,
        titles_requested: 0,
      },
      users: [
        ...base.users,
        ...failures.map((f) => ({
          ...base.users[0]!,
          username: f.name,
          slug: f.name.toLowerCase(),
          display_name: f.name,
          status: "error",
          error: f.error,
        })),
      ],
    } as RunDetail;
  }

  it("names the person and the reason instead of an empty failure", async () => {
    getRun.mockResolvedValue(
      runWithFailures([{ name: "Jarrah", error: PLEX_409 }]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/1 person didn.t get their rows/i);
    expect(alert).toHaveTextContent(/Jarrah/);
    expect(alert).toHaveTextContent(/409/);
  });

  it("groups people under one shared cause rather than repeating it per person", async () => {
    // A PMS outage fails everyone with the same CLASS of error, but never the same string: the
    // engine stores `f"{type(e).__name__}: {e}"` and a plexapi message embeds that user's own
    // ratingKey and row title. Grouping on the raw text therefore reported one 500 as "4 people
    // didn't get their rows, for 4 different reasons" — the exact opposite of what this banner is
    // for. These three differ byte-for-byte, exactly as they would on a real server.
    getRun.mockResolvedValue(
      runWithFailures([
        {
          name: "Jarrah",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/2/all?id=771",
        },
        {
          name: "Sam",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/2/all?id=982",
        },
        {
          name: "Nikki",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/1/all?id=1043",
        },
      ]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/3 people didn.t get their rows/i);
    expect(alert).not.toHaveTextContent(/different reasons/i);
    expect(alert).toHaveTextContent(/Jarrah, Sam, Nikki/);
    expect(within(alert).getAllByText(/internal_server_error/i)).toHaveLength(
      1,
    );
  });

  it("says so when the failures had different causes", async () => {
    getRun.mockResolvedValue(
      runWithFailures([
        { name: "Jarrah", error: PLEX_409 },
        { name: "Sam", error: "ConnectionError: No route to host" },
      ]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(
      /2 people didn.t get their rows, for 2 different reasons/i,
    );
  });

  it("still leads with the run-level reason when there is one", async () => {
    // A run-level failure is not a per-person one, and must not be reworded as though it were.
    const base = runWithFailures([{ name: "Jarrah", error: PLEX_409 }]);
    getRun.mockResolvedValue({
      ...base,
      error: "Engine blew up before it started",
    });
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/didn.t finish cleanly/i);
    expect(alert).toHaveTextContent(/Engine blew up before it started/);
  });

  it("shows no banner on a healthy run", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    await screen.findAllByText(/Guest/);
    expect(screen.queryByTestId("run-failure")).toBeNull();
  });
});

describe("RunDetailPage — header actions", () => {
  beforeEach(() => {
    getRun.mockReset();
    getUsers.mockReset();
    getUsers.mockResolvedValue([]);
    getRunLog.mockReset();
    getRunLog.mockResolvedValue([]);
    listCollections.mockResolvedValue([]);
    startRun.mockReset();
    startRun.mockResolvedValue({ run_id: 42 });
  });

  it("offers the log as a download, the same file the Log tab gives", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    const download = within(header).getByRole("link", { name: /Download log/ });
    expect(download.getAttribute("href")).toMatch(/\/api\/runs\/2\/log\?format=text$/);
    expect(download).toHaveAttribute("download");
  });

  it("starts a new run from Run again and opens it", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    await userEvent.click(within(header).getByRole("button", { name: /Run again/ }));

    expect(startRun).toHaveBeenCalledWith({});
    await waitFor(() => expect(getRun).toHaveBeenCalledWith(42));
  });

  it("dates a finished run by when it finished", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(header.textContent).toMatch(/finished /);
    expect(header.textContent).not.toMatch(/started |still running/);
    // No dot chain, and the relative time is glued to its date so it never wraps alone on a phone.
    expect(header.textContent).not.toContain("·");
    expect(header.textContent).toMatch(/finished .+\u00a0\(.+ago\)/);
  });

  it("dates a running run by when it started", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(header.textContent).toMatch(/started .*still running/);
    expect(header.textContent).not.toMatch(/finished /);
  });

  it("offers no second run while this one is still going", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(within(header).queryByRole("button", { name: /Run again/ })).toBeNull();
    expect(within(header).getByRole("button", { name: /Stop run/ })).toBeInTheDocument();
  });
});

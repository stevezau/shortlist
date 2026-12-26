import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { DeleteOrphansDialog, DriftLive, PruneLive, SyncUsersLive, SyncWatchedLive } from "@/components/jobs/job-live";
import { ApiError } from "@/lib/api";

/** A mutation that answered 200 with `data`, which is how a queued or failed job arrives. */
function answered(data: unknown) {
  return { data, isPending: false, isError: false, isSuccess: data !== undefined, error: null, mutate: () => {} } as never;
}

const job = (patch: Record<string, unknown>) => ({ id: 1, kind: "sync.check", status: "done", detail: "", error: null, ...patch });
const failedOnce = job({ status: "queued", error: "ConnectionError: Plex is unreachable" });
const gaveUp = job({ status: "failed", error: "ConnectionError: Plex is unreachable" });

describe("SyncUsersLive", () => {
  it("does not claim anyone is up to date when the refresh is only queued", () => {
    render(<SyncUsersLive syncUsers={answered({ added: 0, updated: 0, total: 0, queued: true })} usersProgress={null} />);

    expect(screen.getByText(/not refreshed yet/i)).toBeInTheDocument();
    expect(screen.queryByText(/up to date/i)).not.toBeInTheDocument();
  });
});

describe("DriftLive", () => {
  const drift = (preview: unknown, fix?: unknown) =>
    render(<DriftLive driftPreview={answered(preview)} driftFix={answered(fix)} onConfirmDelete={() => {}} />);

  it("says why a check failed and that it will be tried again", () => {
    drift(failedOnce);

    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t run the sync check");
    expect(screen.getByRole("alert")).toHaveTextContent("Plex is unreachable");
    expect(screen.getByRole("alert")).toHaveTextContent("Shortlist will try again.");
  });

  it("says why a delete and fix failed", () => {
    drift(undefined, failedOnce);

    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t fix those rows");
    expect(screen.getByRole("alert")).toHaveTextContent("Plex is unreachable");
  });

  it("promises no retry once the attempts are used up", () => {
    drift(undefined, gaveUp);

    expect(screen.getByRole("alert")).toHaveTextContent("Plex is unreachable");
    expect(screen.getByRole("alert")).not.toHaveTextContent("try again");
  });

  it("says a fix queued behind a run is waiting", () => {
    drift(undefined, job({ status: "queued" }));

    expect(screen.getByText("Waiting for the current run to finish. The fix runs after it.")).toBeInTheDocument();
  });
});

describe("PruneLive", () => {
  it("says why clearing old records failed", () => {
    render(<PruneLive pruneNow={answered(failedOnce)} />);

    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t clear old records (ConnectionError");
  });
});

describe("SyncWatchedLive", () => {
  it("points to Impact on the dashboard, by that name", () => {
    render(
      <MemoryRouter>
        <SyncWatchedLive
          syncWatched={answered(undefined)}
          watchedProgress={null}
          watchedResult={{ ok: true, count: 1 } as never}
        />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "Impact on the dashboard" })).toHaveAttribute("href", "/");
    expect(screen.getByText(/Synced 1 person\./)).toBeInTheDocument();
  });
});

describe("DeleteOrphansDialog", () => {
  it("shows the server's reason when delete and fix is refused", () => {
    const refused = { isPending: false, isError: true, error: new ApiError(409, "Safe mode is on."), mutate: () => {} };
    render(<DeleteOrphansDialog open onOpenChange={() => {}} orphans={["Old row"]} driftFix={refused as never} />);

    expect(screen.getByRole("alert")).toHaveTextContent("Safe mode is on.");
  });
});

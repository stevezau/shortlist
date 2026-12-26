import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "@/lib/api";
import type { RunDetail } from "@/lib/types";
import { RunUserTracePage } from "@/pages/run-user-trace";
import { renderWithProviders } from "@/test/support/render-app";
import { makeRun } from "@/test/support/run-fixtures";

function renderTrace(path: string) {
  renderWithProviders(
    <Routes>
      <Route path="/runs/:id/trace/row/:rowSlug" element={<RunUserTracePage />} />
      <Route path="/runs/:id/trace/:userId" element={<RunUserTracePage />} />
    </Routes>,
    { at: path },
  );
}

const renderRowTrace = () => renderTrace("/runs/12/trace/row/popular");

function run(sharedRows: RunDetail["shared_rows"]): RunDetail {
  return makeRun({ id: 12, shared_rows: sharedRows });
}

describe("Row trace — a row the run never built", () => {
  beforeEach(() => {
    vi.spyOn(api, "listCollections").mockResolvedValue([]);
    vi.spyOn(api, "getRunSharedRowTrace").mockRejectedValue(
      new ApiError(404, "no such shared row in this run"),
    );
  });
  afterEach(() => vi.restoreAllMocks());

  it("says the run built no shared rows, links back to it, and offers no Retry", async () => {
    vi.spyOn(api, "getRun").mockResolvedValue(run([]));
    renderRowTrace();

    expect(await screen.findByText("This run built no shared rows")).toBeInTheDocument();
    expect(screen.queryByText(/no such shared row/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to run #12" })).toHaveAttribute("href", "/runs/12");
  });

  it("says this row was not part of the run when the run did build other shared rows", async () => {
    vi.spyOn(api, "getRun").mockResolvedValue(
      run([{ collection_slug: "family" }] as unknown as RunDetail["shared_rows"]),
    );
    renderRowTrace();

    expect(await screen.findByText("This row was not part of run #12")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
  });

  it("keeps Retry for a failure that is not a 404", async () => {
    vi.spyOn(api, "getRunSharedRowTrace").mockRejectedValue(new ApiError(500, "Server error"));
    vi.spyOn(api, "getRun").mockResolvedValue(run([]));
    renderRowTrace();

    expect(await screen.findByRole("button", { name: /try again/i })).toBeInTheDocument();
  });
});

describe("Trace page — skipped, with nothing gathered", () => {
  const skipped = {
    username: "sarah",
    display_name: "Sarah",
    status: "skipped",
    error: null,
    reason: "Not enough watch history yet.",
    requests: {},
    trace: {},
    breakdown: [],
  } as unknown as Awaited<ReturnType<typeof api.getRunUserTrace>>;

  beforeEach(() => {
    vi.spyOn(api, "listCollections").mockResolvedValue([]);
  });
  afterEach(() => vi.restoreAllMocks());

  it("shows a skipped person the server's reason", async () => {
    vi.spyOn(api, "getRunUserTrace").mockResolvedValue(skipped);
    renderTrace("/runs/12/trace/7");

    expect(await screen.findByText("Not enough watch history yet.")).toBeInTheDocument();
    expect(screen.getByText(/Skipped this person/)).toBeInTheDocument();
  });

  it("shows a skipped shared row the server's reason", async () => {
    vi.spyOn(api, "getRunSharedRowTrace").mockResolvedValue(skipped);
    renderTrace("/runs/12/trace/row/popular");

    expect(await screen.findByText("Not enough watch history yet.")).toBeInTheDocument();
    expect(screen.getByText(/Skipped this row/)).toBeInTheDocument();
  });
});

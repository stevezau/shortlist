import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RunRowsDialog } from "@/components/runs/run-rows-dialog";
import type * as ApiModule from "@/lib/api";

const { listCollections } = vi.hoisted(() => ({ listCollections: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { listCollections: () => listCollections() },
}));

const rows = [
  { id: 1, name: "Picked for You", enabled: true, build: "per_person" },
  { id: 2, name: "Popular", enabled: true, build: "shared" },
  { id: 3, name: "Off row", enabled: false, build: "shared" },
];

const onRun = vi.fn();

async function open(isPending = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RunRowsDialog onRun={onRun} isPending={isPending} />
    </QueryClientProvider>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Run selected rows…" }));
}

describe("RunRowsDialog", () => {
  beforeEach(() => {
    listCollections.mockReset();
    onRun.mockReset();
  });

  it("shows it is loading, not that there are no rows", async () => {
    listCollections.mockReturnValue(new Promise(() => {}));
    await open();

    expect(screen.getByRole("status", { name: "Reading your rows" })).toBeInTheDocument();
    expect(screen.queryByText(/No enabled rows/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run 0 rows" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Dry run" })).toBeDisabled();
  });

  it("offers a retry when the rows can't be read", async () => {
    listCollections.mockRejectedValueOnce(new Error("down"));
    listCollections.mockResolvedValue(rows);
    await open();

    await screen.findByRole("alert");
    expect(screen.queryByText(/No enabled rows/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("switch", { name: "Include Picked for You" })).toBeChecked();
  });

  it("starts rows that arrive after it opened as selected, and runs only the ticked ones", async () => {
    let arrive: (value: unknown) => void = () => undefined;
    listCollections.mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    await open();
    arrive(rows);

    expect(await screen.findByRole("switch", { name: "Include Popular" })).toBeChecked();
    expect(screen.queryByRole("switch", { name: "Include Off row" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("switch", { name: "Include Popular" }));
    await userEvent.click(screen.getByRole("button", { name: "Run 1 row" }));

    expect(onRun).toHaveBeenCalledWith([1], false);
  });

  it("starts a dry run of only the ticked rows, and closes", async () => {
    listCollections.mockResolvedValue(rows);
    await open();

    await userEvent.click(await screen.findByRole("switch", { name: "Include Popular" }));
    await userEvent.click(screen.getByRole("button", { name: "Dry run" }));

    expect(onRun).toHaveBeenCalledExactlyOnceWith([1], true);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("says there is nothing to run only when no row is enabled", async () => {
    listCollections.mockResolvedValue([rows[2]]);
    await open();

    expect(await screen.findByText("No enabled rows. Enable one on the Rows page.")).toBeInTheDocument();
  });

  it("shows a run starting on the button that stays on screen", () => {
    listCollections.mockResolvedValue(rows);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <RunRowsDialog onRun={onRun} isPending />
      </QueryClientProvider>,
    );

    expect(screen.getByRole("button", { name: /Run selected rows/ })).toBeDisabled();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowTriggersField } from "@/components/rows/fields/row-triggers-field";
import type * as ApiModule from "@/lib/api";
import { blankInput } from "@/lib/rows/collections";
import { refreshLine, sharedGapPatch } from "@/lib/rows/triggers";
import type { CollectionInput, RowRefresh } from "@/lib/types";

const { getLibraries, getRowRefreshes } = vi.hoisted(() => ({ getLibraries: vi.fn(), getRowRefreshes: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getLibraries, getRowRefreshes } };
});

const HEAT: RowRefresh = {
  id: 1,
  user_id: 2,
  person: "sarah",
  event: "finished_film",
  title: "Heat",
  year: 1995,
  status: "done",
  reason: "",
  added: 3,
  removed: 3,
  at: new Date().toISOString(),
};

function Harness({ patch }: { patch: Partial<CollectionInput> }) {
  const [input, setInput] = useState<CollectionInput>({ ...blankInput(), ...patch });
  return (
    <>
      <RowTriggersField input={input} set={(next) => setInput((prev) => ({ ...prev, ...next }))} rowId={7} />
      <output>{JSON.stringify([input.triggers, input.trigger_gap_minutes])}</output>
    </>
  );
}

function renderField(patch: Partial<CollectionInput> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <Harness patch={patch} />
    </QueryClientProvider>,
  );
  return { saved: () => JSON.parse(screen.getByRole("status").textContent ?? "") as unknown };
}

const ON: Partial<CollectionInput> = { triggers: [{ event: "finished_film", genres: [], libraries: [] }] };

describe("Refresh when someone watches", () => {
  beforeEach(() => {
    getLibraries.mockResolvedValue({ libraries: [] });
    getRowRefreshes.mockResolvedValue({ refreshes: [] });
  });

  it("turns on for films and whole shows, and off to no trigger", async () => {
    const { saved } = renderField();
    const toggle = screen.getByRole("switch", { name: "Refresh when someone watches" });

    await userEvent.click(toggle);
    expect(saved()).toEqual([
      [
        { event: "finished_film", genres: [], libraries: [] },
        { event: "finished_show", genres: [], libraries: [] },
      ],
      null,
    ]);
    await userEvent.click(toggle);

    expect(saved()).toEqual([[], null]);
  });

  it("puts a picked genre on every event", async () => {
    const { saved } = renderField(ON);

    await userEvent.click(screen.getByRole("button", { name: "An episode" }));
    await userEvent.click(screen.getByRole("button", { name: "Crime" }));

    expect(saved()).toEqual([
      [
        { event: "finished_film", genres: ["Crime"], libraries: [] },
        { event: "finished_episode", genres: ["Crime"], libraries: [] },
      ],
      null,
    ]);
  });

  it("offers a row of one person's gaps from 10 minutes", () => {
    renderField(ON);

    expect(screen.getByRole("button", { name: "10 minutes" })).toHaveAttribute("aria-pressed", "true");
  });

  it("offers a shared row nothing under an hour", () => {
    renderField({ ...ON, build: "shared" });

    expect(screen.queryByRole("button", { name: "10 minutes" })).toBeNull();
    expect(screen.getByRole("button", { name: "1 hour" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "A day" })).toBeInTheDocument();
  });

  it("raises a short gap only when the row is shared", () => {
    expect(sharedGapPatch({ build: "shared", trigger_gap_minutes: 10 })).toEqual({ trigger_gap_minutes: 60 });
    expect(sharedGapPatch({ build: "shared", trigger_gap_minutes: null })).toEqual({});
    expect(sharedGapPatch({ build: "per_person", trigger_gap_minutes: 10 })).toEqual({});
  });

  it("lists the last refreshes in a line each", async () => {
    getRowRefreshes.mockResolvedValue({ refreshes: [HEAT] });
    renderField(ON);

    expect(await screen.findByText(/Heat, 3 new titles, for sarah/)).toBeInTheDocument();
    expect(refreshLine({ ...HEAT, status: "unchanged", person: null })).toMatch(/Heat, no change$/);
  });
});

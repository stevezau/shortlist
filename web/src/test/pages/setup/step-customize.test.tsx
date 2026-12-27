/**
 * `step-customize` must not overwrite settings the owner has already saved.
 *
 * The wizard swaps the step COMPONENT per step, so going Back and forward again remounts this one
 * from scratch. Its three fields were plain `useState` literals and it never read settings at all,
 * so the remount silently reset them to defaults — and then Save wrote those defaults over whatever
 * was stored.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { Collection, CollectionBody } from "@/lib/types";
import { StepCustomize } from "@/pages/setup/step-customize";

const { getSettings, listCollections, createCollection, putSettings } = vi.hoisted(() => ({
  getSettings: vi.fn(),
  listCollections: vi.fn(),
  createCollection: vi.fn(),
  putSettings: vi.fn((_values: Record<string, unknown>) => Promise.resolve({})),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => getSettings(),
    putSettings: (values: Record<string, unknown>) => putSettings(values),
    listCollections: () => listCollections(),
    createCollection: (body: CollectionBody) => createCollection(body),
  },
}));

const SAVED = {
  "row.name_template": "🔥 My Own Row Name",
  "row.size": 25,
};

const DEFAULT_ROW = {
  id: 1,
  slug: "picked",
  name: "Picked for You",
  build: "per_person",
  theme_id: null,
  theme_mode: "fixed",
  seasons: [],
  ends_at: null,
} as unknown as Collection;

/** The server's rows, which `createCollection` adds to. */
let rows: Collection[] = [];

function addRow(body: CollectionBody): Promise<Collection> {
  const made = { ...DEFAULT_ROW, ...body, id: rows.length + 1, slug: `row-${rows.length + 1}` } as Collection;
  rows.push(made);
  return Promise.resolve(made);
}

/** The step with the wizard's own data round-trip, so a tick is remembered. */
function Harness(props: Omit<ComponentProps<typeof StepCustomize>, "data" | "update">) {
  const [data, setData] = useState<ComponentProps<typeof StepCustomize>["data"]>({});
  return <StepCustomize {...props} data={data} update={(patch) => setData((current) => ({ ...current, ...patch }))} />;
}

function renderStep(
  back = vi.fn(),
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  next = vi.fn(),
) {
  return render(
    <QueryClientProvider client={client}>
      <Harness
        next={next}
        complete={vi.fn()}
        back={back}
      />
    </QueryClientProvider>,
  );
}

/** The values sent by the first save. Extracted so strict mode is satisfied once, not four times. */
function firstSave(): Record<string, unknown> {
  const call = putSettings.mock.calls[0];
  if (!call) throw new Error("putSettings was never called");
  return call[0];
}

beforeEach(() => {
  vi.clearAllMocks();
  getSettings.mockResolvedValue(SAVED);
  rows = [DEFAULT_ROW];
  listCollections.mockImplementation(async () => [...rows]);
  createCollection.mockImplementation(addRow);
});

describe("StepCustomize seeds from what is already saved", () => {
  it("returns to the previous step without saving the current draft", async () => {
    const back = vi.fn();
    renderStep(back);
    await userEvent.click(await screen.findByRole("button", { name: "Back" }));
    expect(back).toHaveBeenCalledOnce();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("keeps arbitrary row sizes available beside the preset shortcuts", async () => {
    renderStep();
    await screen.findByDisplayValue("25");
    await userEvent.click(screen.getByRole("button", { name: "10 titles" }));
    const size = screen.getByLabelText("How many titles");
    expect(size).toHaveValue(10);
    await userEvent.clear(size);
    await userEvent.type(size, "17");
    await userEvent.tab();
    await userEvent.click(screen.getByRole("button", { name: "Save & continue" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()["row.size"]).toBe(17);
  });

  it("does not overwrite a custom row name when the owner presses Save", async () => {
    renderStep();
    await screen.findByDisplayValue("25");

    await userEvent.click(
      await screen.findByRole("button", { name: /^save/i }),
    );

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()).toMatchObject({
      "row.name_template": "🔥 My Own Row Name",
      "row.size": 25,
    });
  });

  it("offers one clearly labelled save, with no misleading Skip alias", async () => {
    renderStep();
    expect(await screen.findByRole("button", { name: /^save/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /skip for now/i })).not.toBeInTheDocument();
  });

  it("still saves the defaults on a fresh install with nothing stored", async () => {
    getSettings.mockResolvedValue({});
    renderStep();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());

    await userEvent.click(
      await screen.findByRole("button", { name: /^save/i }),
    );

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()["row.name_template"]).toContain(
      "Picked for You",
    );
  });

  it("does not clobber a choice the owner made before settings arrived", async () => {
    // Functional updaters, same as step-tmdb: a slow fetch must never win against typing.
    let resolve!: (value: Record<string, unknown>) => void;
    getSettings.mockReturnValue(
      new Promise<Record<string, unknown>>((r) => {
        resolve = r;
      }),
    );
    renderStep();

    await userEvent.click(await screen.findByText(/write your own name/i));
    resolve({ "row.name_template": "✨ {library_name} Picked for You" });

    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    await userEvent.click(
      await screen.findByRole("button", { name: /^save/i }),
    );

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()["row.name_template"]).toBe("✨ Fresh picks");
  });
});

describe("StepCustomize after a save", () => {
  it("shows what was just saved after Back and Next, not the settings cached before", async () => {
    let saved: Record<string, unknown> = SAVED;
    getSettings.mockImplementation(async () => saved);
    putSettings.mockImplementationOnce(async (values: Record<string, unknown>) => {
      saved = values;
      return values;
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
    const first = renderStep(vi.fn(), client);
    const name = await screen.findByDisplayValue("🔥 My Own Row Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Saturday picks");
    await userEvent.click(screen.getByRole("button", { name: "Save & continue" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    first.unmount();

    renderStep(vi.fn(), client);

    expect(await screen.findByDisplayValue("Saturday picks")).toBeInTheDocument();
  });

  it("will not save a blank custom name, and previews no name Plex would not get", async () => {
    renderStep();
    const name = await screen.findByDisplayValue("🔥 My Own Row Name");
    await userEvent.clear(name);
    await userEvent.type(name, "  ");

    expect(screen.getByRole("button", { name: "Save & continue" })).toBeDisabled();
    expect(screen.getByText("Enter a name")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Preview" })).toHaveTextContent("Your row name");
    expect(screen.getByRole("region", { name: "Preview" })).not.toHaveTextContent("{library_name}");
  });
});

describe("StepCustomize rows", () => {
  const sent = () => createCollection.mock.calls.map(([body]) => body as CollectionBody);

  it("creates the ticked rows with no schedule", async () => {
    const next = vi.fn();
    renderStep(vi.fn(), undefined, next);
    await screen.findByDisplayValue("25");
    expect(screen.getByRole("checkbox", { name: /Picked for You/ })).toBeDisabled();

    await userEvent.click(screen.getByRole("checkbox", { name: /Popular on this server/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save & continue" }));

    await waitFor(() => expect(next).toHaveBeenCalled());
    expect(sent().map((body) => body.schedule)).toEqual(["", ""]);
    expect(sent().map((body) => body.name)).toEqual([
      "🎯 Because you watched {top_seed}",
      "{season_emoji} {season} picks",
    ]);
  });

  it("a failed row keeps the step and retry adds only the missing ones", async () => {
    const next = vi.fn();
    createCollection
      .mockImplementationOnce(addRow)
      .mockRejectedValueOnce(new ApiError(422, "That name is taken."));
    renderStep(vi.fn(), undefined, next);
    await screen.findByDisplayValue("25");

    await userEvent.click(screen.getByRole("button", { name: "Save & continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t add “Popular on this server”. That name is taken.",
    );
    expect(next).not.toHaveBeenCalled();

    createCollection.mockClear();
    await userEvent.click(screen.getByRole("button", { name: "Save & continue" }));

    await waitFor(() => expect(next).toHaveBeenCalled());
    expect(sent().map((body) => body.name)).toEqual([
      "👥 Popular {library_name} on this server",
      "{season_emoji} {season} picks",
    ]);
  });
});

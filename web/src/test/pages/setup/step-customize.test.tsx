/**
 * `step-customize` must not overwrite settings the owner has already saved.
 *
 * The wizard swaps the step COMPONENT per step, so going Back and forward again remounts this one
 * from scratch. Its three fields were plain `useState` literals and it never read settings at all,
 * so the remount silently reset them to defaults — and then Save wrote those defaults over whatever
 * was stored.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { Collection, CollectionBody } from "@/lib/types";
import { StepCustomize } from "@/pages/setup/step-customize";
import { DEFAULT_ROW, madeRow, wizardFacts, wizardUser } from "@/test/support/wizard-fixtures";

const { getSettings, listCollections, createCollection, updateCollection, putSettings } = vi.hoisted(() => ({
  getSettings: vi.fn(),
  listCollections: vi.fn(),
  createCollection: vi.fn(),
  updateCollection: vi.fn(),
  putSettings: vi.fn((_values: Record<string, unknown>) => Promise.resolve({})),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => getSettings(),
    putSettings: (values: Record<string, unknown>) => putSettings(values),
    listCollections: () => listCollections(),
    createCollection: (body: CollectionBody) => createCollection(body),
    updateCollection: (id: number, body: CollectionBody) => updateCollection(id, body),
    getWizardFacts: async () => wizardFacts(),
    getUsers: async () => [wizardUser(4, "Alex", 1)],
  },
}));

const SAVED = {
  "row.name_template": "🔥 My Own Row Name",
  "row.size": 25,
};

/** The server's rows, which `createCollection` adds to. */
let rows: Collection[] = [];

function addRow(body: CollectionBody): Promise<Collection> {
  const made = madeRow(body, rows.length + 1);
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
  updateCollection.mockImplementation(async (id: number, body: CollectionBody) => madeRow(body, id));
});

describe("StepCustomize seeds from what is already saved", () => {
  it("returns to the previous step without saving the current draft", async () => {
    const back = vi.fn();
    renderStep(back);
    await screen.findByDisplayValue("25");
    await userEvent.click(await screen.findByRole("button", { name: "Back" }));
    expect(back).toHaveBeenCalledOnce();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("calls the row every new server starts with included, not one they already have", async () => {
    renderStep();
    expect(await screen.findByText("Included")).toBeInTheDocument();
    expect(screen.queryByText(/You have this/)).not.toBeInTheDocument();
  });

  it("stops calling the rows suggested once the owner changes something", async () => {
    renderStep();
    await screen.findByDisplayValue("25");
    expect(await screen.findByRole("button", { name: "Use the suggested rows" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "10 titles" }));

    expect(screen.getByRole("button", { name: "Use these rows" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use the suggested rows" })).not.toBeInTheDocument();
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
    await userEvent.click(screen.getByRole("button", { name: "Use these rows" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()["row.size"]).toBe(17);
  });

  it("does not overwrite a custom row name when the owner presses Save", async () => {
    renderStep();
    await screen.findByDisplayValue("25");

    await userEvent.click(
      await screen.findByRole("button", { name: "Use the suggested rows" }),
    );

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(firstSave()).toMatchObject({
      "row.name_template": "🔥 My Own Row Name",
      "row.size": 25,
    });
  });

  it("keeps Picked for You's name and size in a closed disclosure", async () => {
    renderStep();
    const summary = await screen.findByText("Name and size of Picked for You");
    expect(summary.closest("details")).not.toHaveAttribute("open");
  });

  it("still saves the defaults on a fresh install with nothing stored", async () => {
    getSettings.mockResolvedValue({});
    renderStep();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());

    await userEvent.click(
      await screen.findByRole("button", { name: "Use the suggested rows" }),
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

    // The fields are drawn once the rows' facts are in, which needs the settings too.
    resolve({ "row.name_template": "✨ {library_name} Picked for You" });
    await userEvent.click(await screen.findByText(/write your own name/i));

    await userEvent.click(await screen.findByRole("button", { name: "Use these rows" }));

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
    await userEvent.click(screen.getByRole("button", { name: "Use these rows" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    first.unmount();

    renderStep(vi.fn(), client);

    expect(await screen.findByDisplayValue("Saturday picks")).toBeInTheDocument();
  });

  it("says why it cannot go on when a refresh of the settings fails, and carries on after Retry", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["settings"], SAVED);
    getSettings.mockRejectedValueOnce(new Error("offline"));
    renderStep(vi.fn(), client);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t load this");
    expect(await screen.findByRole("button", { name: "Show me real titles" })).toBeDisabled();

    await userEvent.click(within(alert).getByRole("button"));

    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(screen.getByRole("button", { name: "Show me real titles" })).toBeEnabled();
  });

  it("will not save a blank custom name, and previews no name Plex would not get", async () => {
    renderStep();
    const name = await screen.findByDisplayValue("🔥 My Own Row Name");
    await userEvent.clear(name);
    await userEvent.type(name, "  ");

    expect(screen.getByRole("button", { name: "Use these rows" })).toBeDisabled();
    expect(screen.getByText("Enter a name")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Preview" })).toHaveTextContent("Your row name");
    expect(screen.getByRole("region", { name: "Preview" })).not.toHaveTextContent("{library_name}");
  });
});

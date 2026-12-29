import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowWizard } from "@/components/rows/wizard/row-wizard";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { WizardAnswers } from "@/lib/rows/row-wizard";
import type { Collection, CollectionBody, RunRequest } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { DEFAULT_ROW, dryRun, madeRow, titlesEntry, wizardFacts, wizardUser } from "@/test/support/wizard-fixtures";

const api = vi.hoisted(() => ({
  getWizardFacts: vi.fn(),
  getSettings: vi.fn(),
  getUsers: vi.fn(),
  listCollections: vi.fn(),
  createCollection: vi.fn(),
  updateCollection: vi.fn(),
  deleteUnusedCollection: vi.fn(),
  startRun: vi.fn(),
  cancelRun: vi.fn(),
  getRun: vi.fn(),
  tryAgentRow: vi.fn(),
  getAgentRun: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

let rows: Collection[] = [];
let nextId = 2;

beforeEach(() => {
  vi.resetAllMocks();
  rows = [DEFAULT_ROW];
  nextId = 2;
  api.getWizardFacts.mockResolvedValue(wizardFacts());
  api.getSettings.mockResolvedValue({ "row.name_template": "✨ {library_name} Picked for You" });
  api.getUsers.mockResolvedValue([wizardUser(4, "Alex", 1), wizardUser(5, "Sarah", 30)]);
  api.listCollections.mockImplementation(async () => [...rows]);
  api.createCollection.mockImplementation(async (body: CollectionBody) => {
    const made = madeRow(body, nextId++);
    rows.push(made);
    return made;
  });
  api.updateCollection.mockImplementation(async (id: number, body: CollectionBody) => {
    // The server answers with the whole row, not only what was sent.
    const found = rows.find((row) => row.id === id);
    return found ? ({ ...found, ...body } as Collection) : madeRow(body, id);
  });
  api.deleteUnusedCollection.mockImplementation(async (id: number) => {
    rows = rows.filter((row) => row.id !== id);
  });
  api.startRun.mockImplementation(async (body: RunRequest) => ({ run_id: body.dry_run ? (body.user_ids ? 10 : 11) : 99 }));
  api.cancelRun.mockResolvedValue({ cancelling: true });
  api.getRun.mockImplementation(async (id: number) =>
    id === 10
      ? dryRun({
          users: [
            {
              slug: "sarah",
              status: "ok",
              breakdown: [titlesEntry("picked", "✨ Movies Picked for You", "Heat")],
            },
          ] as never,
        })
      : dryRun({ shared_rows: [{ collection_slug: "row-3", status: "skipped", reason: "Nobody overlaps.", breakdown: [] }] as never }),
  );
});

const done = vi.fn();

const PICKED_DEFAULTS = {
  name: DEFAULT_ROW.name,
  refresh_days: 1,
  poster: { mode: "text", title: "✨ {library_name} Picked for You", subtitle: "{user}", style: "" },
};

function Harness({ setup, pickedName = DEFAULT_ROW.name }: { setup?: boolean; pickedName?: string }) {
  const [answers, setAnswers] = useState<WizardAnswers>({});
  const [given, setGiven] = useState<number[]>([]);
  return (
    <RowWizard
      answers={answers}
      onAnswers={setAnswers}
      onDone={done}
      {...(setup
        ? { setup: { pickedName, save: async () => {}, blocked: false, extra: null, given, onGiven: setGiven } }
        : {})}
    />
  );
}

const show = () => userEvent.click(screen.getByRole("button", { name: "Show me real titles" }));
const ready = () => screen.findByRole("button", { name: "Show me real titles" });
const created = () => api.createCollection.mock.calls.map(([body]) => body as CollectionBody);
const runs = () => api.startRun.mock.calls.map(([body]) => body as RunRequest);

describe("choosing rows", () => {
  it("shows the facts and rows, and writes nothing", async () => {
    renderWithProviders(<Harness />);
    await ready();
    expect(screen.getByText(/^We found 48 people, /)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Your 5 rows" })).toBeInTheDocument();
    expect(screen.getByText("You have this")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Remove 👥/ }));
    expect(screen.getByRole("heading", { name: "Your 4 rows" })).toBeInTheDocument();
    expect(api.createCollection).not.toHaveBeenCalled();
  });

  it("links to Settings for a missing AI provider, but not in setup", async () => {
    api.getWizardFacts.mockResolvedValue(wizardFacts({ ai: false }));
    const first = renderWithProviders(<Harness />);
    await ready();
    expect(screen.getByRole("link", { name: "Add one in Settings", hidden: true })).toBeInTheDocument();
    first.unmount();
    renderWithProviders(<Harness setup />);
    await ready();
    expect(screen.getByText(/Go back to add one\./)).toBeInTheDocument();
  });

  it("offers a retry when the facts can't be read", async () => {
    api.getWizardFacts.mockRejectedValueOnce(new ApiError(500, "No facts."));
    renderWithProviders(<Harness />);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await ready()).toBeInTheDocument();
  });
});

describe("the preview", () => {
  it("makes the rows switched off, runs own and shared apart, and switches nothing on", async () => {
    renderWithProviders(<Harness />);
    await ready();
    await show();

    const heading = await screen.findByRole("heading", { name: "This is what Sarah would see" });
    expect(heading).toHaveFocus();
    expect(created().every((body) => body.enabled === false)).toBe(true);
    await waitFor(() =>
      expect(runs()).toEqual([
        { user_ids: [5], collection_ids: [1, 2], dry_run: true },
        { collection_ids: [3], dry_run: true },
      ]),
    );
    expect(await screen.findByRole("heading", { name: "✨ Movies Picked for You" })).toBeInTheDocument();
    expect(screen.getByText("Heat")).toBeInTheDocument();
    expect(await screen.findByText("Nobody overlaps.")).toBeInTheDocument();
    expect(screen.getByText(/^Shows from/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show me now" })).toBeInTheDocument();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
    expect(api.updateCollection).not.toHaveBeenCalled();
  });

  it("works out one person again when another is picked", async () => {
    api.getRun.mockResolvedValue(dryRun({ status: "running", finished_at: null }));
    renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.selectOptions(await screen.findByLabelText("Person"), "4");
    expect(runs().at(-1)).toEqual({ user_ids: [4], collection_ids: [1, 2], dry_run: true });
    expect(runs()).toHaveLength(3);
    // The first person's run is no use now, and the server does one at a time.
    expect(api.cancelRun.mock.calls).toEqual([[10]]);
  });

  it("asks for the shared rows only after one person's, and cancels a run nobody waited for", async () => {
    let answer = (_: { run_id: number }) => {};
    api.startRun.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    const view = renderWithProviders(<Harness />);
    await ready();
    await show();
    await screen.findByRole("heading", { name: "This is what Sarah would see" });
    expect(runs()).toHaveLength(1);
    view.unmount();
    answer({ run_id: 10 });
    await waitFor(() => expect(api.cancelRun.mock.calls).toEqual([[10]]));
    expect(runs()).toHaveLength(1);
  });

  it("names the row that could not be added and adds only the rest on the next try", async () => {
    api.createCollection
      .mockImplementationOnce(async (body: CollectionBody) => {
        const made = madeRow(body, nextId++);
        rows.push(made);
        return made;
      })
      .mockRejectedValueOnce(new ApiError(422, "That name is taken."));
    renderWithProviders(<Harness />);
    await ready();
    await show();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t add “👥 Popular on this server”. That name is taken.",
    );
    api.createCollection.mockClear();
    await show();
    await screen.findByRole("heading", { name: "This is what Sarah would see" });
    expect(created()).toHaveLength(3);
    expect(api.deleteUnusedCollection).not.toHaveBeenCalled();
  });

  it("deletes only the rows no longer wanted after a change", async () => {
    renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Change something" }));
    expect(screen.getByRole("heading", { name: "Your answers" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: /^Remove 👥/ }));
    api.createCollection.mockClear();
    await show();
    await screen.findByRole("heading", { name: "This is what Sarah would see" });
    expect(api.deleteUnusedCollection.mock.calls).toEqual([[3]]);
    expect(api.createCollection).not.toHaveBeenCalled();
  });

  it("deletes the rows it made when left without confirming", async () => {
    const view = renderWithProviders(<Harness />);
    await ready();
    await show();
    await screen.findByText("Nobody overlaps.");
    view.unmount();
    expect(api.deleteUnusedCollection.mock.calls.map(([id]) => id).sort()).toEqual([2, 3, 4, 5]);
    expect(api.cancelRun).not.toHaveBeenCalled();
  });

  it("deletes a row that was still being made when left", async () => {
    let finish = () => {};
    api.createCollection.mockImplementationOnce(
      (body: CollectionBody) => new Promise((resolve) => (finish = () => resolve(madeRow(body, 9)))),
    );
    const view = renderWithProviders(<Harness />);
    await ready();
    await show();
    view.unmount();
    finish();
    await waitFor(() => expect(api.deleteUnusedCollection.mock.calls).toEqual([[9]]));
    expect(api.createCollection).toHaveBeenCalledTimes(1);
  });

  it("cancels the runs still going when left", async () => {
    api.getRun.mockResolvedValue(dryRun({ status: "running", finished_at: null }));
    const view = renderWithProviders(<Harness />);
    await ready();
    await show();
    await waitFor(() => expect(api.getRun.mock.calls.map(([id]) => id)).toEqual(expect.arrayContaining([10, 11])));
    view.unmount();
    expect(api.cancelRun.mock.calls.flat().sort()).toEqual([10, 11]);
  });
});

describe("putting rows on Plex", () => {
  it("switches them on and starts one run, which makes the AI list too", async () => {
    const view = renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Put these rows on Plex" }));

    await waitFor(() => expect(done.mock.calls[0]?.[0]).toBe(99));
    expect(api.updateCollection.mock.calls.map(([id, body]) => [id, (body as CollectionBody).enabled])).toEqual([
      [2, true],
      [3, true],
      [4, true],
      [5, true],
    ]);
    // Picked for You was already on, so it isn't rebuilt.
    expect(runs().at(-1)).toEqual({ collection_ids: [2, 3, 4, 5] });
    view.unmount();
    expect(api.deleteUnusedCollection).not.toHaveBeenCalled();
  });

  it("offers no preview of rows they already have, until another is wanted", async () => {
    renderWithProviders(<Harness />);
    await ready();
    for (const remove of screen.getAllByRole("button", { name: /^Remove / })) await userEvent.click(remove);

    expect(screen.getByText("You already have all of these rows. Tick something else to add one.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Rows" })).toHaveAttribute("href", "/rows");
    expect(screen.queryByRole("button", { name: "Show me real titles" })).toBeNull();

    await userEvent.click(screen.getAllByRole("button", { name: /^Add / })[0]!);
    expect(screen.getByRole("button", { name: "Show me real titles" })).toBeEnabled();
  });

  it("goes on in setup when every row is already there, and starts no run", async () => {
    renderWithProviders(<Harness setup />);
    await ready();
    for (const remove of screen.getAllByRole("button", { name: /^Remove / })) await userEvent.click(remove);
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Use these rows" }));

    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(done.mock.calls[0]?.[0]).toBeNull();
    // Only the poster and cycle setup gives the row every server starts with.
    expect(api.updateCollection.mock.calls).toEqual([[1, PICKED_DEFAULTS]]);
    expect(api.startRun.mock.calls.filter(([body]) => !(body as RunRequest).dry_run)).toEqual([]);
  });

  it("says in setup that the rows go on Plex later", async () => {
    renderWithProviders(<Harness setup />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Use these rows" }));

    expect(screen.getByText(/^They go on Plex at the first run\./)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Put these rows on Plex" })).toBeNull();
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(api.startRun.mock.calls.filter(([body]) => !(body as RunRequest).dry_run)).toEqual([]);
  });

  it("only switches them on in setup", async () => {
    renderWithProviders(<Harness setup />);
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Use the suggested rows" }));

    await waitFor(() => expect(done.mock.calls[0]?.[0]).toBeNull());
    expect(created().map((body) => body.schedule)).toEqual(["", "", "", ""]);
    expect(api.updateCollection).toHaveBeenCalledTimes(5);
    expect(api.startRun).not.toHaveBeenCalled();
  });

  it("runs every row it switched on after a retry", async () => {
    const on = async (id: number, body: CollectionBody) => madeRow(body, id);
    api.updateCollection.mockImplementationOnce(on).mockRejectedValueOnce(new ApiError(503, "Busy."));
    renderWithProviders(<Harness />);
    await ready();
    await show();
    const put = await screen.findByRole("button", { name: "Put these rows on Plex" });
    await screen.findByText("Nobody overlaps.");
    await userEvent.click(put);
    expect(await screen.findByText(/Couldn’t switch on “👥 Popular on this server”\. Busy\./)).toBeInTheDocument();

    api.startRun.mockRejectedValueOnce(new ApiError(503, "Busy again."));
    await userEvent.click(put);
    expect(await screen.findByText(/Busy again\./)).toBeInTheDocument();
    expect(done).not.toHaveBeenCalled();

    await userEvent.click(put);
    await waitFor(() => expect(done.mock.calls[0]?.[0]).toBe(99));
    expect(runs().at(-1)).toEqual({ collection_ids: [2, 3, 4, 5] });
    expect(api.updateCollection.mock.calls.map(([id]) => id)).toEqual([2, 3, 3, 4, 5]);
  });

  it("finds a row switched on in another tab instead of making a second one", async () => {
    renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Change something" }));
    rows = rows.map((row) => (row.id === 3 ? { ...row, enabled: true } : row));
    api.deleteUnusedCollection.mockRejectedValueOnce(new ApiError(409, "This row is switched on."));
    api.createCollection.mockClear();
    await userEvent.click(screen.getByRole("radio", { name: "My household" }));
    await show();
    expect(await screen.findByText(/This row is switched on\./)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText("You have this")).toHaveLength(2));
    await show();
    await screen.findByRole("heading", { name: "This is what Sarah would see" });
    expect(created().filter((body) => body.build === "shared" && body.theme_mode !== "agent")).toEqual([]);
  });

  it("names the row that would not switch on", async () => {
    api.updateCollection.mockRejectedValue(new ApiError(422, "No."));
    renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Put these rows on Plex" }));
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText(/Couldn’t switch on “🎯 Because you watched …”\. No\./)).toBeInTheDocument();
    expect(done).not.toHaveBeenCalled();
  });
});

describe("rows that are already set up", () => {
  const goOn = async (label = "Use the suggested rows") => {
    await ready();
    await userEvent.click(screen.getByRole("button", { name: label }));
    await waitFor(() => expect(done).toHaveBeenCalled());
  };
  const patched = () => api.updateCollection.mock.calls.filter(([id]) => id === DEFAULT_ROW.id);

  it.each([{ refresh_days: 5 }, { poster: { mode: "upload" } }])("setup leaves Picked for You with %o alone", async (own) => {
    rows = [{ ...DEFAULT_ROW, ...own } as Collection];
    renderWithProviders(<Harness setup />);
    await goOn();
    expect(patched()).toEqual([]);
  });

  it("setup gives Picked for You no poster when Plex's own is chosen", async () => {
    renderWithProviders(<Harness setup />);
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Plex’s own" }));
    expect(screen.queryAllByTestId("row-poster")).toHaveLength(0);
    await goOn("Use these rows");
    expect(patched()).toEqual([[1, { name: DEFAULT_ROW.name, refresh_days: 1 }]]);
    expect(created().every((body) => !body.poster?.mode)).toBe(true);
  });

  describe("coming back in setup after using the rows", () => {
    const again = async (label: string) => {
      api.updateCollection.mockClear();
      done.mockClear();
      await waitFor(() => expect(screen.getAllByText("Included").length).toBeGreaterThan(1));
      await userEvent.click(screen.getByRole("button", { name: label }));
    };
    function Renamed() {
      const [name, setName] = useState<string>(DEFAULT_ROW.name);
      return (
        <>
          <button onClick={() => setName("Fresh picks")}>Rename it</button>
          <Harness setup pickedName={name} />
        </>
      );
    }
    const sentPosters = () => api.updateCollection.mock.calls.map(([id, body]) => [id, (body as CollectionBody).poster]);

    beforeEach(() => {
      // As the server does: what is saved is what the next read shows.
      api.updateCollection.mockImplementation(async (id: number, body: CollectionBody) => {
        rows = rows.map((row) => (row.id === id ? ({ ...row, ...body } as Collection) : row));
        return rows.find((row) => row.id === id);
      });
    });

    it("takes its posters off when Plex's own is chosen", async () => {
      renderWithProviders(<Harness setup />);
      await goOn();
      await again("Plex’s own");
      await userEvent.click(screen.getByRole("button", { name: "Use these rows" }));
      await waitFor(() => expect(done).toHaveBeenCalled());
      expect(sentPosters().map(([id]) => id)).toEqual([1, 2, 3, 4, 5]);
      expect(sentPosters().every(([, poster]) => (poster as { mode: string }).mode === "")).toBe(true);
    });

    it("puts them on when Plex's own was chosen first", async () => {
      renderWithProviders(<Harness setup />);
      await ready();
      await userEvent.click(screen.getByRole("button", { name: "Plex’s own" }));
      await goOn("Use these rows");
      await again("Shortlist’s");
      await userEvent.click(screen.getByRole("button", { name: "Use these rows" }));
      await waitFor(() => expect(done).toHaveBeenCalled());
      expect(sentPosters()[0]).toEqual([1, PICKED_DEFAULTS.poster]);
      expect(sentPosters().every(([, poster]) => (poster as { mode: string }).mode === "text")).toBe(true);
    });

    it("puts Picked for You's new name on its poster", async () => {
      renderWithProviders(<Renamed />);
      await goOn();
      await userEvent.click(screen.getByRole("button", { name: "Rename it" }));
      await again("Use the suggested rows");
      await waitFor(() => expect(done).toHaveBeenCalled());
      expect(sentPosters()[0]).toEqual([1, { ...PICKED_DEFAULTS.poster, title: "Fresh picks" }]);
    });

    it("still does so after a row that would not switch on", async () => {
      api.updateCollection.mockImplementationOnce(async (id: number, body: CollectionBody) => {
        rows = rows.map((row) => (row.id === id ? ({ ...row, ...body } as Collection) : row));
        return rows.find((row) => row.id === id);
      });
      api.updateCollection.mockRejectedValueOnce(new ApiError(503, "Busy."));
      renderWithProviders(<Harness setup />);
      await ready();
      await userEvent.click(screen.getByRole("button", { name: "Use the suggested rows" }));
      expect(await screen.findByText(/Busy\./)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Plex’s own" }));
      await goOn("Use these rows");
      expect(rows.every((row) => !row.poster?.mode)).toBe(true);
    });
  });

  it("never changes an existing row outside setup", async () => {
    renderWithProviders(<Harness />);
    await ready();
    await show();
    await userEvent.click(await screen.findByRole("button", { name: "Put these rows on Plex" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(patched()).toEqual([]);
  });

  it("draws each new row's poster with a person's name on their own rows", async () => {
    renderWithProviders(<Harness setup />);
    await ready();
    const posters = screen.getAllByTestId("row-poster");
    expect(posters.length).toBeGreaterThan(1);
    expect(posters[0]).toHaveTextContent("Picked for YouSarah");
  });
});

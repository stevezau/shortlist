import userEvent from "@testing-library/user-event";
import { screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { Collection } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";
import { RowsPage } from "@/pages/rows";
import { renderWithProviders } from "@/test/support/render-app";

const { getUsers, listCollections, getSettings } = vi.hoisted(() => ({
  getSettings: vi.fn(() => Promise.resolve({})),
  getUsers: vi.fn(),
  listCollections: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      listCollections: () => listCollections(),
      // Every card asks how its row is doing; no history, so the card leaves that line out.
      getCollectionEffectiveness: () => Promise.reject(new Error("no history")),
      getSettings: () => getSettings(),
      getLibraries: () => Promise.resolve([]),
    },
  };
});

const SUBSET_ROW: Collection = fullCollection({ audience: "subset", audience_user_ids: [4] });

function renderPage(element = <RowsPage />) {
  return renderWithProviders(element, { at: "/rows" });
}

describe("RowsPage", () => {
  beforeEach(() => {
    getUsers.mockReset();
    listCollections.mockReset();
  });

  it("never says a row reaches 'No one yet' just because the user list failed to load", async () => {
    getUsers.mockRejectedValue(new ApiError(500, "Couldn’t load your users."));
    listCollections.mockResolvedValue([SUBSET_ROW]);
    renderPage();

    // `usersQuery.data ?? []` used to swallow the failure and report a real audience as "No one yet",
    // and would have offered an empty audience list in the editor.
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Couldn’t load your users/i,
    );
    expect(screen.queryByText(/No one yet/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Add a row/i })).toBeDisabled();
  });

  const withAddRowRoute = (
    <Routes>
      <Route path="/rows" element={<RowsPage />} />
      <Route path="/rows/new" element={<p>add a row page</p>} />
    </Routes>
  );

  it("opens the add-a-row page from Add a row", async () => {
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([SUBSET_ROW]);
    renderPage(withAddRowRoute);
    const opener = screen.getByRole("button", { name: "Add a row" });
    await waitFor(() => expect(opener).toBeEnabled());
    await userEvent.click(opener);
    expect(await screen.findByText("add a row page")).toBeInTheDocument();
  });

  it("opens Choose your rows from Suggest rows", async () => {
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([SUBSET_ROW]);
    renderPage(
      <Routes>
        <Route path="/rows" element={<RowsPage />} />
        <Route path="/rows/suggested" element={<p>choose your rows page</p>} />
      </Routes>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Suggest rows" }));
    expect(await screen.findByText("choose your rows page")).toBeInTheDocument();
  });

  it("says when everyone is paused", async () => {
    getSettings.mockResolvedValueOnce({ paused_all: true });
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([]);
    renderPage();

    expect(await screen.findByText("Everyone is paused, so no rows build.")).toBeInTheDocument();
  });

  it("says there are no rows yet and offers to add one", async () => {
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([]);
    renderPage(withAddRowRoute);

    expect(await screen.findByText("No rows yet")).toBeInTheDocument();
    expect(screen.getByText("Add one to get started.")).toBeInTheDocument();
    // The empty state's own button, beside the header's.
    const [, fromEmptyState] = screen.getAllByRole("button", { name: "Add a row" });
    await userEvent.click(fromEmptyState!);
    expect(await screen.findByText("add a row page")).toBeInTheDocument();
  });

  it("names the audience once the users are known", async () => {
    getUsers.mockResolvedValue([
      {
        id: 4,
        username: "sarah",
        slug: "sarah",
        user_type: "shared",
        restricted: false,
        enabled: true,
        cold_start: false,
        history_depth: 10,
        last_run_at: null,
        request_tag: "",
        requested_by_tag: "",
        picks_watched_30d: null,
        last_pick_watched_at: null,
      },
    ]);
    listCollections.mockResolvedValue([SUBSET_ROW]);
    renderPage();

    expect(await screen.findByText(/sarah, 15 titles/i)).toBeTruthy();
  });

  it("reads a name's placeholders as words, with no note to explain them", async () => {
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([{ ...SUBSET_ROW, name: "✨ {library_name} Picked for You" }]);
    renderPage();

    expect(await screen.findByRole("heading", { name: "✨ each library Picked for You" })).toBeInTheDocument();
    expect(screen.queryByText(/chips/i)).toBeNull();
  });
});

describe("RowsPage — day and season schedules", () => {
  beforeEach(() => {
    getUsers.mockReset();
    listCollections.mockReset();
    getUsers.mockResolvedValue([]);
  });

  it("says nothing for a row that appears every day", async () => {
    // The ordinary row must be untouched: a badge on every row would make the schedule look like
    // something every row has.
    listCollections.mockResolvedValue([
      { ...SUBSET_ROW, show_days: [], shown_today: true },
    ]);
    renderPage();

    expect(await screen.findByText("Hidden Gems")).toBeInTheDocument();
    expect(screen.queryByText(/today/i)).toBeNull();
  });

  it("says nothing more about a scheduled row that is on today", async () => {
    listCollections.mockResolvedValue([
      { ...SUBSET_ROW, show_days: [1, 3, 5], shown_today: true },
    ]);
    renderPage();

    expect(await screen.findByText("Hidden Gems")).toBeInTheDocument();
    expect(screen.queryByText(/today/i)).toBeNull();
  });

  it("names the season a seasonal row is showing, and until when", async () => {
    listCollections.mockResolvedValue([
      {
        ...SUBSET_ROW,
        show_days: [],
        shown_today: true,
        seasons: ["halloween", "christmas"],
        season_status: {
          showing: { slug: "halloween", name: "Halloween", emoji: "🎃", starts: "2026-10-01", ends: "2026-10-31" },
          next: { slug: "christmas", name: "Christmas", emoji: "🎄", starts: "2026-11-25", ends: "2026-12-25" },
        },
      },
    ]);
    renderPage();

    expect(await screen.findByText(/Showing 🎃 Halloween until/)).toBeInTheDocument();
    expect(screen.queryByText("Hidden today")).toBeNull();
  });

  it("says a seasonal row is hidden until its next season", async () => {
    // Out of season the row is simply gone from Plex, which is the "my row disappeared" question
    // all over again — the badge answers it with the date it comes back.
    listCollections.mockResolvedValue([
      {
        ...SUBSET_ROW,
        show_days: [],
        shown_today: false,
        seasons: ["christmas"],
        season_status: {
          showing: null,
          next: { slug: "christmas", name: "Christmas", emoji: "🎄", starts: "2026-11-25", ends: "2026-12-25" },
        },
      },
    ]);
    renderPage();

    expect(await screen.findByText(/Hidden until 🎄 Christmas starts on/)).toBeInTheDocument();
  });

  it("says Hidden today for a scheduled row that is off", async () => {
    // The whole reason this badge exists: a scheduled row that is simply absent from Plex is
    // indistinguishable from a broken one, and "my row disappeared" is the question the feature
    // creates. `shown_today` comes from the server, so this never disagrees with Plex.
    listCollections.mockResolvedValue([
      { ...SUBSET_ROW, show_days: [1, 3, 5], shown_today: false },
    ]);
    renderPage();

    expect(await screen.findByText("Hidden today")).toBeInTheDocument();
  });
});

describe("RowsPage — a row's line", () => {
  beforeEach(() => {
    getUsers.mockReset();
    listCollections.mockReset();
    getUsers.mockResolvedValue([]);
  });

  it("gives every row an audience, a size, its media and a schedule", async () => {
    listCollections.mockResolvedValue([
      { ...SUBSET_ROW, audience: "everyone" },
      { ...SUBSET_ROW, id: 2, slug: "manual", name: "Manual", schedule: "", build: "shared", audience: "everyone" },
    ]);
    renderPage();

    expect(await screen.findByText("Everyone, 15 titles, movies and shows")).toBeInTheDocument();
    expect(screen.getByText("One row for everyone, 15 titles, movies and shows")).toBeInTheDocument();
    expect(screen.getAllByText("Manual runs only").length).toBeGreaterThan(0);
    expect(screen.getByText(/^Every day at /)).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Rows" })).getAllByRole("listitem")).toHaveLength(2);
  });
});

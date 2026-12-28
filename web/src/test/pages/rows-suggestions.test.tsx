import userEvent from "@testing-library/user-event";
import { screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SuggestionsPanel } from "@/components/rows/suggestions-panel";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { useCollections } from "@/lib/queries";
import type { Suggestion } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const { listCollections, getSuggestions, acceptSuggestion, declineSuggestion, checkSuggestions } = vi.hoisted(() => ({
  listCollections: vi.fn(),
  getSuggestions: vi.fn(),
  acceptSuggestion: vi.fn(),
  declineSuggestion: vi.fn(),
  checkSuggestions: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      listCollections: () => listCollections(),
      getLibraries: () =>
        Promise.resolve([
          { key: "1", title: "Movies", type: "movie" },
          { key: "2", title: "TV Shows", type: "show" },
        ]),
      getSuggestions: () => getSuggestions(),
      acceptSuggestion: (id: number) => acceptSuggestion(id),
      declineSuggestion: (id: number) => declineSuggestion(id),
      checkSuggestions: () => checkSuggestions(),
    },
  };
});

function suggestion(over: Partial<Suggestion>): Suggestion {
  return {
    id: 1,
    kind: "fewer_people",
    collection_id: 3,
    title: "Show Documentaries to fewer people",
    reason: "47 people have this row and 2 played something from it in the last 30 days.",
    made_at: "2026-12-20T06:00:00Z",
    ...over,
  };
}

function Where() {
  const location = useLocation();
  return <p>{`at ${location.pathname}${location.search}${location.hash} ${JSON.stringify(location.state)}`}</p>;
}

/** Shares the panel's rows query, so what it says is on screen only once the panel has them too. */
function RowsLoaded() {
  const rows = useCollections().data;
  return rows ? <p>{`${rows.length} rows loaded`}</p> : null;
}

function renderPanel() {
  return renderWithProviders(
    <Routes>
      <Route
        path="/rows"
        element={
          <>
            <SuggestionsPanel />
            <RowsLoaded />
          </>
        }
      />
      <Route path="*" element={<Where />} />
    </Routes>,
    { at: "/rows" },
  );
}

describe("SuggestionsPanel", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    listCollections.mockResolvedValue([{ id: 3, name: "Fresh finds", media: "both", library_keys: [] }]);
  });

  it("offers Choose your rows only while the default row is alone", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [] });
    const picked = { id: 1, slug: "picked", name: "Picked for You" };
    listCollections.mockResolvedValue([picked]);
    const alone = renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Choose your rows" }));
    expect(await screen.findByText(/^at \/rows\/suggested/)).toBeInTheDocument();
    alone.unmount();

    getSuggestions.mockResolvedValue({ suggestions: [suggestion({})] });
    listCollections.mockResolvedValue([picked, { ...picked, id: 2, slug: "weekly", name: "Weekly" }]);
    renderPanel();

    expect(await screen.findByText("Show Documentaries to fewer people")).toBeInTheDocument();
    expect(await screen.findByText("2 rows loaded")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Choose your rows" })).toBeNull();
  });

  it("draws nothing when there is nothing to say", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [] });
    renderPanel();

    await waitFor(() => expect(getSuggestions).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Suggestions" })).toBeNull());
  });

  it("says an AI agent checks only when one is set up", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [suggestion({})] });
    renderPanel();

    expect(await screen.findByText(/^Shortlist checks how your rows are used/)).toBeInTheDocument();
  });

  it("opens who gets the row for Choose people", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [suggestion({})] });
    acceptSuggestion.mockResolvedValue({ kind: "fewer_people", collection_id: 3, new_row: null });
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: /^Choose people/ }));

    expect(await screen.findByText(/at \/rows\/3#who-gets-it/)).toBeInTheDocument();
  });

  it("opens the row editor filled in for a new row", async () => {
    getSuggestions.mockResolvedValue({
      suggestions: [suggestion({ kind: "new_agent_row", collection_id: null, title: "Add a row: Award season" })],
    });
    const new_row = { name: "Award season", agent_prompt: "Pick the trending films we have." };
    acceptSuggestion.mockResolvedValue({ kind: "new_agent_row", collection_id: null, new_row });
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: /^Try it/ }));

    expect(await screen.findByText(`at /rows/new/full?template=ai-agent ${JSON.stringify(new_row)}`)).toBeInTheDocument();
  });

  it("drops a suggestion on Not now", async () => {
    getSuggestions
      .mockResolvedValueOnce({ suggestions: [suggestion({})] })
      .mockResolvedValue({ suggestions: [] });
    declineSuggestion.mockResolvedValue(undefined);
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: /^Not now/ }));

    expect(declineSuggestion).toHaveBeenCalledWith(1);
    await waitFor(() => expect(screen.queryByText("Show Documentaries to fewer people")).toBeNull());
  });

  it("keeps the reason on screen when an answer is refused", async () => {
    getSuggestions
      .mockResolvedValueOnce({ suggestions: [suggestion({ kind: "turn_off" })] })
      .mockResolvedValue({ suggestions: [] });
    acceptSuggestion.mockRejectedValue(new ApiError(409, "This no longer applies, so it was removed."));
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: /^Turn off/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This no longer applies, so it was removed.");
  });

  it("shows what Check now found", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [suggestion({})] });
    checkSuggestions.mockResolvedValue({
      suggestions: [suggestion({ id: 2, kind: "refresh_days", title: "Refresh Family night weekly" })],
    });
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Check now" }));

    expect(await screen.findByText("Refresh Family night weekly")).toBeInTheDocument();
  });

  it("says what changed once an accepted card is gone", async () => {
    getSuggestions
      .mockResolvedValueOnce({ suggestions: [suggestion({ kind: "refresh_days" })] })
      .mockResolvedValue({ suggestions: [] });
    acceptSuggestion.mockResolvedValue({ kind: "refresh_days", collection_id: 3, new_row: null });
    renderPanel();
    await waitFor(() => expect(listCollections).toHaveBeenCalled());

    await userEvent.click(await screen.findByRole("button", { name: /^Refresh weekly/ }));

    expect(await screen.findByRole("status")).toHaveTextContent("Fresh finds now refreshes weekly.");
  });

  it("names the row by its libraries, never by a placeholder", async () => {
    listCollections.mockResolvedValue([
      { id: 3, name: "Stale {library_name}", media: "both", library_keys: [], theme_mode: "fixed" },
    ]);
    getSuggestions
      .mockResolvedValueOnce({ suggestions: [suggestion({ kind: "turn_off" })] })
      .mockResolvedValue({ suggestions: [] });
    acceptSuggestion.mockResolvedValue({ kind: "turn_off", collection_id: 3, new_row: null });
    renderPanel();
    await waitFor(() => expect(listCollections).toHaveBeenCalled());

    await userEvent.click(await screen.findByRole("button", { name: /^Turn off/ }));

    expect(await screen.findByRole("status")).toHaveTextContent("Stale Movies and TV Shows is now off.");
  });
});

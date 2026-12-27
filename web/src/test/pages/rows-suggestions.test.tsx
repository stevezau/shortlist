import userEvent from "@testing-library/user-event";
import { screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SuggestionsPanel } from "@/components/rows/suggestions-panel";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { maxSeedsSeed } from "@/lib/rows/row-globals";
import { missingStarters } from "@/lib/rows/starter-rows";
import type { Collection, Settings, Suggestion } from "@/lib/types";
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

function renderPanel() {
  return renderWithProviders(
    <Routes>
      <Route path="/rows" element={<SuggestionsPanel />} />
      <Route path="*" element={<Where />} />
    </Routes>,
    { at: "/rows" },
  );
}

describe("SuggestionsPanel", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    listCollections.mockResolvedValue([{ id: 3, name: "Fresh finds" }]);
  });

  it("offers missing starter rows only while the default row is alone", async () => {
    getSuggestions.mockResolvedValue({ suggestions: [] });
    const picked = {
      id: 1,
      slug: "picked",
      name: "Picked for You",
      build: "per_person",
      theme_id: null,
      theme_mode: "fixed",
      seasons: [],
      ends_at: null,
    };
    listCollections.mockResolvedValue([picked]);
    const alone = renderPanel();

    expect(await screen.findByRole("heading", { name: "Start with a set of rows" })).toBeInTheDocument();
    expect(screen.getAllByRole("checkbox")).toHaveLength(3);
    alone.unmount();

    getSuggestions.mockResolvedValue({ suggestions: [suggestion({})] });
    listCollections.mockResolvedValue([picked, { ...picked, id: 2, slug: "weekly", name: "Weekly" }]);
    renderPanel();

    expect(await screen.findByText("Show Documentaries to fewer people")).toBeInTheDocument();
    await waitFor(() => expect(listCollections).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Start with a set of rows" })).toBeNull());
  });

  it("counts a row that takes turns between recent watches as Because you watched", () => {
    const turns = { id: 2, slug: "turns", name: "More like it", build: "per_person", max_seeds: 1, seasons: [] };
    const settings = { "recommendations.max_seeds": 10 } as unknown as Settings;
    expect(missingStarters([turns as unknown as Collection], maxSeedsSeed(settings))).toEqual([
      "popular-here",
      "seasonal",
    ]);
  });

  it("does not count an AI list row or a row with an end date as Popular", () => {
    const shared = { id: 2, slug: "s", name: "S", build: "shared", theme_id: null, theme_mode: "fixed", seasons: [] };
    const offered = (patch: object) => missingStarters([{ ...shared, ...patch } as unknown as Collection], 10);

    expect(offered({})).not.toContain("popular-here");
    expect(offered({ theme_mode: "agent" })).toContain("popular-here");
    expect(offered({ theme_id: 3 })).toContain("popular-here");
    expect(offered({ ends_at: "2027-01-01T00:00:00Z" })).toContain("popular-here");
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
});

import userEvent from "@testing-library/user-event";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { dayFromNow } from "@/lib/rows/movie-night";
import { MovieNightPage } from "@/pages/movie-night";
import { renderWithProviders } from "@/test/support/render-app";

const { getUsers, getAgentStatus, previewMovieNight, createMovieNight } = vi.hoisted(() => ({
  getUsers: vi.fn(),
  getAgentStatus: vi.fn(),
  previewMovieNight: vi.fn(),
  createMovieNight: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      getAgentStatus: () => getAgentStatus(),
      previewMovieNight: (body: unknown) => previewMovieNight(body),
      createMovieNight: (body: unknown) => createMovieNight(body),
    },
  };
});

const person = (id: number, username: string) => ({ id, username, nickname: "", enabled: true, prefs: {} });

const FILM = {
  tmdb_id: 7,
  title: "Game Night",
  year: 2018,
  minutes: 100,
  rating_key: 107,
  reason: "",
};

function Where() {
  return <p>at {useLocation().pathname}</p>;
}

function renderPage() {
  return renderWithProviders(
    <Routes>
      <Route path="/rows/movie-night" element={<MovieNightPage />} />
      <Route path="*" element={<Where />} />
    </Routes>,
    { at: "/rows/movie-night" },
  );
}

async function chooseTwo() {
  await userEvent.click(await screen.findByRole("button", { name: /Alex/ }));
  await userEvent.click(screen.getByRole("button", { name: /Sam/ }));
}

describe("MovieNightPage", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    getUsers.mockResolvedValue([person(1, "Alex"), person(2, "Sam")]);
    getAgentStatus.mockResolvedValue({ ai_ready: true });
    previewMovieNight.mockResolvedValue({ titles: [FILM], unreadable: [], message: null });
    createMovieNight.mockResolvedValue({ collection_id: 9, ends_at: "2026-12-28T06:00:00Z", run_id: 1 });
  });

  it("lists people by name, and lets a long list be searched without losing who is chosen", async () => {
    const names = ["Zoe", "Alex", "Sam", ...Array.from({ length: 10 }, (_, n) => `Person ${n}`)];
    getUsers.mockResolvedValue(names.map((name, n) => person(n + 1, name)));
    renderPage();
    const list = await screen.findByRole("list", { name: "Who is watching" });
    const shown = () =>
      within(list)
        .getAllByRole("button")
        .map((button) => names.find((name) => button.textContent?.includes(name)));
    expect(shown()).toEqual([...names].sort());

    const search = screen.getByRole("searchbox", { name: "Find a person" });
    await userEvent.type(search, "nobody at all");
    expect(screen.getByText("Nobody matches. Clear the search to see everyone.")).toBeInTheDocument();
    await userEvent.clear(search);

    await userEvent.click(within(list).getByRole("button", { name: /Zoe/ }));
    await userEvent.type(search, "ale");

    expect(shown()).toEqual(["Alex", "Zoe"]);
    expect(screen.getByText("1 chosen")).toBeInTheDocument();
  });

  it("has no search for a short list", async () => {
    renderPage();
    await screen.findByRole("button", { name: /Alex/ });
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  });

  it("says what it is doing while the preview is made, which can take a minute", async () => {
    let finish = (_made: unknown) => {};
    previewMovieNight.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Checking what everyone has seen.");

    finish({ titles: [FILM], unreadable: [], message: null });
    expect(await screen.findByText("Game Night")).toBeInTheDocument();
    expect(screen.queryByText(/Checking what everyone has seen/)).not.toBeInTheDocument();
  });

  it("names an account Shortlist can’t hide the row from, unless it was chosen", async () => {
    getUsers.mockResolvedValue([
      person(1, "Alex"),
      { ...person(2, "Sam"), manage_sharing: false },
      { ...person(3, "Kit"), restriction_profile: "older_kid" },
    ]);
    renderPage();
    expect(await screen.findByText(/Sam, Kit may see this row too/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Sam/ }));

    expect(screen.getByText(/^Kit may see this row too/)).toBeInTheDocument();
  });

  it("needs two people before it can preview or create", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /Alex/ }));

    expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Create row" })).toBeDisabled();
  });

  it("previews for the chosen people and creates the row with the films shown", async () => {
    renderPage();
    await chooseTwo();
    await userEvent.type(screen.getByLabelText("What are you in the mood for?"), "Something funny");
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("heading", { name: "1 film neither has seen" })).toBeInTheDocument();
    expect(screen.getByText("100 minutes")).toBeInTheDocument();
    expect(createMovieNight).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Sunday" }));
    await userEvent.click(screen.getByRole("button", { name: "Create row" }));

    await waitFor(() => expect(screen.getByText("at /rows/9")).toBeInTheDocument());
    expect(createMovieNight).toHaveBeenCalledWith({
      user_ids: [1, 2],
      mood: "Something funny",
      ends: "sunday",
      date: null,
      picks: [{ tmdb_id: 7, title: "Game Night", year: 2018, reason: "" }],
    });
  });

  it("asks Find others to leave out what it has shown", async () => {
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));
    await userEvent.click(await screen.findByRole("button", { name: "Find others" }));

    expect(previewMovieNight).toHaveBeenLastCalledWith({ user_ids: [1, 2], mood: "", skip: [7] });
  });

  it("keeps the last films on screen, and makes the row of them, when there are no others", async () => {
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));
    previewMovieNight.mockResolvedValue({ titles: [], unreadable: [], message: "No other films qualify." });
    await userEvent.click(await screen.findByRole("button", { name: "Find others" }));

    expect(await screen.findByText("No other films qualify.")).toBeInTheDocument();
    expect(screen.getByText("Game Night")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Create row" }));
    await waitFor(() =>
      expect(createMovieNight).toHaveBeenCalledWith(
        expect.objectContaining({ picks: [expect.objectContaining({ tmdb_id: 7 })] }),
      ),
    );
  });

  it.each([-1, 31])("won’t create a row that ends %i days from now, and says why", async (days) => {
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Another date" }));
    fireEvent.change(screen.getByLabelText("Last evening"), { target: { value: dayFromNow(days) } });

    expect(screen.getByText("Pick a date in the next 30 days.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create row" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Last evening"), { target: { value: dayFromNow(30) } });
    expect(screen.getByRole("button", { name: "Create row" })).toBeEnabled();
  });

  it("turns the mood box off and says why without an AI provider", async () => {
    getAgentStatus.mockResolvedValue({ ai_ready: false });
    renderPage();

    expect(await screen.findByText(/This needs an AI provider/)).toBeInTheDocument();
    expect(screen.getByLabelText("What are you in the mood for?")).toBeDisabled();
  });

  it("says whose watching could not be read", async () => {
    previewMovieNight.mockResolvedValue({
      titles: [],
      unreadable: ["Sam"],
      message: "Could not read what Sam has watched or can see.",
    });
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Could not read what Sam has watched");
  });

  it("can't create a row after a preview that found no film", async () => {
    previewMovieNight.mockResolvedValue({ titles: [], unreadable: [], message: "No film here qualifies." });
    renderPage();
    await chooseTwo();
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByText("No film here qualifies.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create row" })).toBeDisabled();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowTrailerNote } from "@/components/rows/editor/row-trailer-note";
import { TrailersSection } from "@/components/settings/trailers-section";
import type * as Api from "@/lib/api";
import type { TrailerStatus } from "@/lib/types";

const getTrailerStatus = vi.fn();
const checkTrailers = vi.fn();
const runJob = vi.fn();
const putSettings = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getTrailerStatus: () => getTrailerStatus(),
      checkTrailers: () => checkTrailers(),
      runJob: (kind: string) => runJob(kind),
      putSettings: (values: unknown) => putSettings(values),
      trailerClipUrl: (heading: string, line: string) => `/clip.png?${heading}|${line}`,
    },
  };
});

const status = (over: Partial<TrailerStatus> = {}): TrailerStatus => ({
  watchlist_on: true,
  rows: 1,
  films: 0,
  shows: 0,
  missing_on_file: false,
  no_access: 0,
  safe_mode: false,
  preparing: false,
  last: null,
  ...over,
});

const SAVED = { "trailers.movie_path": "/trailers", "trailers.movie_plex_path": "/data/trailers", "trailers.max_titles": 100 };

function show(ui = <TrailersSection settings={SAVED} />, path = "/settings/ask") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  getTrailerStatus.mockReset().mockResolvedValue(status());
  checkTrailers.mockReset();
  runJob.mockReset().mockResolvedValue({});
  putSettings.mockReset().mockResolvedValue({});
});

describe("Settings, Let people ask, Trailers", () => {
  it("saves only what changed, trimmed, and lets nothing run on unsaved folders", async () => {
    show();
    const folder = screen.getByLabelText("TV trailers folder, as Shortlist sees it");
    await userEvent.type(folder, " /tv ");
    expect(screen.getByRole("button", { name: "Check" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Prepare trailers now" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save trailers" }));
    expect(putSettings).toHaveBeenCalledWith({ "trailers.show_path": "/tv" });
    expect(screen.getByRole("button", { name: "Check" })).toBeEnabled();
  });

  it("shows the clip with the words as typed, and saves them", async () => {
    show();
    expect(screen.getByRole("img", { name: /Not on this server yet/ })).toHaveAttribute("src", "/clip.png?|");
    await userEvent.type(screen.getByLabelText("First line"), "Not here");

    const clip = await screen.findByRole("img", { name: "The clip: Not here. Add it to your Watchlist to ask for it" });
    expect(clip).toHaveAttribute("src", "/clip.png?Not here|");
    await userEvent.click(screen.getByRole("button", { name: "Save trailers" }));
    expect(putSettings).toHaveBeenCalledWith({ "trailers.clip_heading": "Not here" });
  });

  it.each(["", "0", "501"])("won’t save %j as the most trailers", async (typed) => {
    show();
    const most = screen.getByLabelText("Most trailers on disk");
    await userEvent.clear(most);
    if (typed) await userEvent.type(most, typed);
    expect(screen.getByRole("button", { name: "Save trailers" })).toBeDisabled();
    expect(most).toHaveAccessibleDescription("Enter a number from 1 to 500.");
  });

  it("shows what each check proved and where it stopped", async () => {
    checkTrailers.mockResolvedValue({
      safe_mode: false,
      checks: [
        {
          media: "movie",
          ok: false,
          steps: [
            { label: "Folder", ok: true, message: "" },
            { label: "Plex library", ok: false, message: "No library uses this folder" },
          ],
          notes: ["Plex Pass is off, so no trailer plays."],
        },
      ],
    });
    show();
    await userEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText("Films: not ready")).toBeVisible();
    expect(screen.getByText("✗ Plex library. No library uses this folder")).toBeVisible();
    expect(screen.getByText("Plex Pass is off, so no trailer plays.")).toBeVisible();
  });

  it("follows a preparation it started and then says what is on disk", async () => {
    show();
    getTrailerStatus.mockResolvedValue(status({ preparing: true }));
    await userEvent.click(await screen.findByRole("button", { name: "Prepare trailers now" }));
    expect(runJob).toHaveBeenCalledWith("trailers.prepare");
    expect(await screen.findByRole("button", { name: "Preparing…" })).toBeDisabled();

    getTrailerStatus.mockResolvedValue(
      status({
        films: 2,
        shows: 1,
        no_access: 1,
        last: { at: "2026-12-27T02:00:00Z", added: 3, removed: 0, problems: ["Up: Plex could not match it"] },
      }),
    );
    expect(await screen.findByText("Trailers on disk: 2 film, 1 TV.", undefined, { timeout: 8000 })).toBeVisible();
    expect(screen.getByText(/1 person has no access to a trailer library/)).toBeVisible();
    expect(screen.getByText("Up: Plex could not match it")).toBeVisible();
    expect(screen.getByRole("button", { name: "Prepare trailers now" })).toBeEnabled();
  });

  it("keeps following a preparation after one failed read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      getTrailerStatus.mockResolvedValueOnce(status({ preparing: true })).mockRejectedValueOnce(new Error("offline"));
      show();
      expect(await screen.findByRole("button", { name: "Preparing…" })).toBeDisabled();
      await act(() => vi.advanceTimersByTimeAsync(3500)); // the read that fails
      expect(getTrailerStatus).toHaveBeenCalledTimes(2);
      await act(() => vi.advanceTimersByTimeAsync(15_500));
      expect(await screen.findByRole("button", { name: "Prepare trailers now" })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads nothing while another tab is showing", () => {
    show(undefined, "/settings/defaults");
    expect(getTrailerStatus).not.toHaveBeenCalled();
  });
});

describe("the trailer row’s note", () => {
  const on = { "requests.enabled": true, "requests.watchlist_mode": "wait" };

  it.each([
    [{}, "Turn on Find missing titles first", "/settings/requests#requests"],
    [
      { "requests.enabled": true },
      "First choose what happens under Watchlist requests",
      "/settings/ask#watchlist-requests",
    ],
    [on, "Set up the trailer folders first", "/settings/ask#trailers"],
    [{ ...on, ...SAVED }, "Trailer settings", "/settings/ask#trailers"],
  ])("names the next step for %j", (settings, words, to) => {
    show(<RowTrailerNote settings={settings} />);
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByRole("link", { name: words })).toHaveAttribute("href", to);
  });
});

describe("Settings, Let people ask, Trailers with nothing prepared", () => {
  it.each([
    [
      false,
      "No trailers yet. They come from titles your rows found missing, so run your rows first, then press Prepare trailers now.",
    ],
    [true, "No trailers yet. Press Prepare trailers now."],
  ])("says what to do (missing titles on file: %s)", async (missing_on_file, words) => {
    getTrailerStatus.mockResolvedValue(status({ missing_on_file }));
    show();

    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("asks for the folders before anything else", async () => {
    getTrailerStatus.mockResolvedValue(status({ missing_on_file: true }));
    show(<TrailersSection settings={{}} />);
    expect(await screen.findByText("No trailers yet. Fill in the folders first.")).toBeVisible();
  });
});

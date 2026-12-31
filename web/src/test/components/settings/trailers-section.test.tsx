import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowTrailerNote } from "@/components/rows/editor/row-trailer-note";
import { TrailersSection } from "@/components/settings/trailers-section";
import type * as Api from "@/lib/api";
import type { Settings, TrailerLook, TrailerStatus } from "@/lib/types";

const getTrailerStatus = vi.fn();
const getTrailerSetup = vi.fn();
const turnTrailersOn = vi.fn();
const turnTrailersOff = vi.fn();
const putSettings = vi.fn();
const getWatchlistStatus = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getTrailerStatus: () => getTrailerStatus(),
      getTrailerSetup: (folder: string) => getTrailerSetup(folder),
      turnTrailersOn: (body: unknown) => turnTrailersOn(body),
      turnTrailersOff: () => turnTrailersOff(),
      putSettings: (values: unknown) => putSettings(values),
      getWatchlistStatus: () => getWatchlistStatus(),
      trailerClipUrl: (heading: string, line: string) => `/clip.png?${heading}|${line}`,
    },
  };
});

const status = (over: Partial<TrailerStatus> = {}): TrailerStatus => ({
  on: false,
  libraries: [],
  folder: "",
  films: 0,
  shows: 0,
  waiting: 0,
  removing: false,
  missing_on_file: false,
  no_access: 0,
  safe_mode: false,
  paused: false,
  preparing: false,
  last: null,
  email_account: false,
  ...over,
});
const ON = { on: true, libraries: ["Movies", "TV Shows"], folder: "/media/.shortlist-clips" };

const look = (over: Partial<TrailerLook> = {}): TrailerLook => ({
  films: [
    { key: "1", title: "Movies" },
    { key: "3", title: "4K Movies" },
  ],
  shows: [{ key: "2", title: "TV Shows" }],
  film_library: "1",
  show_library: "2",
  folder: "/media",
  to_share: "",
  needs: [],
  ...over,
});

function show(settings: Settings = {}, path = "/settings/requests#trailers") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <TrailersSection settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const button = (name: string) => screen.getByRole("button", { name });
const findButton = (name: string) => screen.findByRole("button", { name });
/** A sentence split by the bold library names. */
const sentence = (text: string) => (_: string, element: Element | null) =>
  element?.tagName === "SPAN" && element.textContent === text;

beforeEach(() => {
  getTrailerStatus.mockReset().mockResolvedValue(status());
  getTrailerSetup.mockReset().mockResolvedValue(look());
  turnTrailersOn.mockReset().mockResolvedValue(status(ON));
  turnTrailersOff.mockReset().mockResolvedValue(status({ removing: true }));
  putSettings.mockReset().mockResolvedValue({});
  getWatchlistStatus.mockReset().mockResolvedValue({
    active: true,
    read_at: null,
    unread: [],
    feed_checked_at: new Date().toISOString(),
    on_schedule_only: ["Sam"],
  });
});

describe("Row in Plex, off", () => {
  it("turns on in one click with the suggested libraries", async () => {
    show();
    expect(await screen.findByText("✓ Found a folder Plex can open too")).toBeVisible();
    expect(screen.getByText(sentence("Goes in Movies and TV Shows"))).toBeVisible();
    expect(screen.getByText("Off")).toBeVisible();
    getTrailerStatus.mockResolvedValue(status(ON));
    await userEvent.click(button("Turn on"));

    expect(turnTrailersOn).toHaveBeenCalledWith({ film_library: "1", show_library: "2", folder: "", emails: false });
    expect(await screen.findByText("On")).toBeVisible();
  });

  it("sends the libraries chosen, with None for the kind left out, and needs at least one", async () => {
    show();
    await userEvent.click(await findButton("Change"));
    await userEvent.selectOptions(screen.getByLabelText("Films"), "");
    await userEvent.selectOptions(screen.getByLabelText("TV"), "");
    expect(screen.getByText("Choose a library for films or for TV.")).toBeVisible();
    expect(button("Turn on")).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Films"), "3");
    await userEvent.click(button("Turn on"));

    expect(turnTrailersOn).toHaveBeenCalledWith({ film_library: "3", show_library: null, folder: "", emails: false });
  });

  it("goes back to the suggested libraries on Cancel", async () => {
    show();
    await userEvent.click(await findButton("Change"));
    await userEvent.selectOptions(screen.getByLabelText("TV"), "");
    await userEvent.click(button("Cancel"));
    await userEvent.click(button("Turn on"));

    expect(turnTrailersOn).toHaveBeenCalledWith({ film_library: "1", show_library: "2", folder: "", emails: false });
  });

  it("shows what stands in the way and holds the button", async () => {
    getTrailerSetup.mockResolvedValue(look({ needs: ["Safe mode is on."] }));
    show();
    expect(await screen.findByText("Safe mode is on.")).toBeVisible();
    expect(button("Turn on")).toBeDisabled();
  });

  it("gives the Docker line, then takes a folder typed under another name", async () => {
    getTrailerSetup.mockImplementation((folder: string) =>
      Promise.resolve(folder ? look() : look({ folder: "", to_share: "/data/media" })),
    );
    show();
    expect(await screen.findByText("/data/media:/data/media")).toBeVisible();
    const inDocker = (_: string, element: Element | null) =>
      element?.textContent === "If Plex runs in Docker too, copy the line Plex has for /data/media instead.";
    expect(screen.getByText(inDocker)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
    await userEvent.click(button("Check again"));
    expect(getTrailerSetup).toHaveBeenCalledTimes(2);

    await userEvent.click(screen.getByText("Shortlist can already open it under another name"));
    await userEvent.type(screen.getByLabelText("The folder as Shortlist sees it"), " /media ");
    await userEvent.click(await findButton("Use this folder"));
    expect(getTrailerSetup).toHaveBeenLastCalledWith("/media");
    await userEvent.click(await findButton("Turn on"));
    expect(turnTrailersOn).toHaveBeenCalledWith({ film_library: "1", show_library: "2", folder: "/media", emails: false });
  });

  it("says when there is no library to make a line from", async () => {
    getTrailerSetup.mockResolvedValue(look({ folder: "", films: [], shows: [], film_library: null, show_library: null }));
    show();
    expect(await screen.findByText(/has no film or TV library/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy" })).not.toBeInTheDocument();
  });

  it("shows why turning on was refused", async () => {
    turnTrailersOn.mockRejectedValue(new Error("x"));
    show();
    await userEvent.click(await findButton("Turn on"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t turn on Row in Plex.");
  });

  it.each([
    [false, "Removing the clips…"],
    [true, "Shortlist is paused, so the clips are removed after you resume it."],
  ])("says the clips are being removed (paused: %s)", async (paused, words) => {
    getTrailerStatus.mockResolvedValue(status({ removing: true, paused }));
    show();
    expect(await screen.findByText(words)).toBeVisible();
  });
});

describe("Row in Plex, on", () => {
  it.each([
    [{ films: 2, shows: 1 }, "3 clips in Plex: 2 films, 1 show"],
    [{ films: 1 }, "1 clip in Plex"],
    [{ preparing: true }, "Making the first clips…"],
    [{}, "Clips are made after your rows have run once, for the titles they find missing."],
    [{ films: 3, waiting: 2 }, "1 clip in Plex"],
    [{ films: 3, waiting: 2 }, "2 more are waiting for Plex to list them."],
  ])("says how many clips there are for %j", async (over, words) => {
    getTrailerStatus.mockResolvedValue(status({ ...ON, ...over }));
    show();
    expect(await screen.findByText(words)).toBeVisible();
  });

  it("shows who is left out, what failed, safe mode and a pause, and asks Plex nothing", async () => {
    getTrailerStatus.mockResolvedValue(
      status({
        ...ON,
        no_access: 1,
        safe_mode: true,
        paused: true,
        last: { at: "2026-12-27T02:00:00Z", added: 0, removed: 0, problems: ["Up: Plex could not match it"] },
      }),
    );
    show();
    expect(await screen.findByText(/1 person can’t open Movies or TV Shows/)).toBeVisible();
    expect(screen.getByText("Up: Plex could not match it")).toBeVisible();
    expect(screen.getByText("Safe mode is on, so no clip is added or removed.")).toBeVisible();
    expect(screen.getByText("Shortlist is paused, so no clip is added or removed.")).toBeVisible();
    expect(screen.getByText(sentence("In Movies and TV Shows"))).toBeVisible();
    expect(getTrailerSetup).not.toHaveBeenCalled();
  });

  it("changes the libraries once Change is opened", async () => {
    getTrailerStatus.mockResolvedValue(status(ON));
    show();
    await userEvent.click(await findButton("Change"));
    const films = await screen.findByLabelText("Films");
    // The clip words have a Save of their own.
    const save = () => within(films.closest("div.p-4") as HTMLElement).getByRole("button", { name: "Save" });
    expect(save()).toBeDisabled();
    await userEvent.selectOptions(films, "3");
    expect(save()).toBeEnabled();
    await userEvent.selectOptions(films, "1");
    expect(save()).toBeDisabled();
    await userEvent.selectOptions(films, "3");
    await userEvent.click(save());
    expect(turnTrailersOn).toHaveBeenCalledWith({ film_library: "3", show_library: "2", folder: "", emails: false });
  });

  it("asks before turning off", async () => {
    getTrailerStatus.mockResolvedValue(status(ON));
    show();
    await userEvent.click(await findButton("Turn off and remove the clips"));
    const dialog = within(await screen.findByRole("dialog", { name: "Turn off Row in Plex?" }));
    expect(dialog.getByText(/People’s Watchlists are not touched/)).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Keep it on" }));
    expect(turnTrailersOff).not.toHaveBeenCalled();

    await userEvent.click(button("Turn off and remove the clips"));
    getTrailerStatus.mockResolvedValue(status({ removing: true }));
    await userEvent.click(await findButton("Turn off and remove"));
    expect(turnTrailersOff).toHaveBeenCalled();
    expect(await screen.findByText("Removing the clips…")).toBeVisible();
  });

  it("shows the clip with the words as typed, and saves only those, trimmed", async () => {
    getTrailerStatus.mockResolvedValue(status(ON));
    show();
    await userEvent.click(await screen.findByText("Change what the clip says"));
    await userEvent.type(screen.getByLabelText("First line"), "Not here ");
    const clip = await screen.findByRole("img", { name: /The clip: Not here/ });
    expect(clip).toHaveAttribute("src", "/clip.png?Not here |");
    await userEvent.click(button("Save"));
    expect(putSettings).toHaveBeenCalledWith({ "trailers.clip_heading": "Not here" });
  });

  it("keeps following a preparation after one failed read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      getTrailerStatus
        .mockResolvedValue(status({ ...ON, films: 1 }))
        .mockResolvedValueOnce(status({ ...ON, preparing: true }))
        .mockRejectedValueOnce(new Error("offline"));
      show();
      expect(await screen.findByText("Making the first clips…")).toBeVisible();
      await act(() => vi.advanceTimersByTimeAsync(3500)); // the read that fails
      expect(getTrailerStatus).toHaveBeenCalledTimes(2);
      await act(() => vi.advanceTimersByTimeAsync(15_500));
      expect(await screen.findByText("1 clip in Plex")).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads nothing while another tab is showing", () => {
    show({}, "/settings/defaults");
    expect(getTrailerStatus).not.toHaveBeenCalled();
    expect(getTrailerSetup).not.toHaveBeenCalled();
  });
});

describe("the trailer row’s note", () => {
  it.each([
    [false, "Turn on Row in Plex first"],
    [true, "Row in Plex settings"],
  ])("names the next step (on: %s)", async (on, words) => {
    getTrailerStatus.mockResolvedValue(status({ on }));
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <RowTrailerNote />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("link", { name: words })).toHaveAttribute("href", "/settings/requests#trailers");
    expect(screen.getAllByRole("link")).toHaveLength(1);
  });
});

describe("Row in Plex and the Watchlist checks", () => {
  it("says when the Watchlists were checked under the clip count while the row is on", async () => {
    getTrailerStatus.mockResolvedValue(status({ ...ON, films: 2 }));
    show();
    expect(await screen.findByText(/^Watchlists checked \d+ seconds? ago\.$/)).toBeInTheDocument();
    expect(screen.getByText("Sam is only checked at each scheduled read.")).toBeInTheDocument();
    expect(screen.getByText("2 clips in Plex")).toBeInTheDocument();
  });

  it("asks nothing about Watchlists while the row is off", async () => {
    show();
    expect(await findButton("Turn on")).toBeInTheDocument();
    expect(getWatchlistStatus).not.toHaveBeenCalled();
  });
});

describe("Row in Plex and its emails", () => {
  const REQUEST = "Email people when we get their request";
  const READY = "Email them when it’s ready to watch";

  it.each([
    [true, 0],
    [false, 1],
  ])("switches both emails on with the row: %s", async (emails, presses) => {
    getTrailerStatus.mockResolvedValue(status({ email_account: true }));
    show();
    const both = await screen.findByRole("switch", { name: `${REQUEST}, and when it’s ready to watch` });
    expect(both).toBeChecked();
    expect(both).toHaveAccessibleDescription("They go to everyone with an email address on their Plex account, except people you switched off and accounts with an age limit.");
    for (let i = 0; i < presses; i++) await userEvent.click(both);
    await userEvent.click(button("Turn on"));
    expect(turnTrailersOn).toHaveBeenCalledWith(expect.objectContaining({ emails }));
  });

  it("saves each email as it is switched, and puts back one that was refused", async () => {
    getTrailerStatus.mockResolvedValue(status({ ...ON, email_account: true }));
    show({ "email.on_ready": true, "email.audience": "chosen" });
    expect(await screen.findByRole("switch", { name: REQUEST })).not.toBeChecked();
    expect(screen.getByText("They go to the people you chose under Email.")).toBeVisible();
    await userEvent.click(screen.getByRole("switch", { name: REQUEST }));
    expect(putSettings).toHaveBeenCalledWith({ "email.on_request": true });
    expect(screen.getByRole("switch", { name: REQUEST })).toBeChecked();

    putSettings.mockRejectedValue(new Error("no"));
    await userEvent.click(screen.getByRole("switch", { name: READY }));
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByRole("switch", { name: READY })).toBeChecked();
  });

  it("keeps their switches in reach while the row is off, and turning it on leaves them alone", async () => {
    getTrailerStatus.mockResolvedValue(status({ email_account: true }));
    turnTrailersOn.mockResolvedValue(status({ ...ON, email_account: true }));
    show({ "email.on_ready": true });
    expect(await screen.findByRole("switch", { name: READY })).toBeChecked();
    expect(screen.getByRole("switch", { name: REQUEST })).not.toBeChecked();
    await userEvent.click(button("Turn on"));
    expect(turnTrailersOn).toHaveBeenCalledWith(expect.objectContaining({ emails: false }));

    await userEvent.click(screen.getByRole("switch", { name: READY }));
    expect(putSettings).toHaveBeenCalledWith({ "email.on_ready": false });
    expect(screen.getByRole("switch", { name: READY })).not.toBeChecked();
  });

  it.each([status(), status(ON)])("leads to the email account when there is none", async (given) => {
    getTrailerStatus.mockResolvedValue(given);
    show({ "email.on_ready": true });
    const link = await screen.findByRole("link", { name: "connect an email account" });
    expect(link).toHaveAttribute("href", "/settings/requests#email");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });
});

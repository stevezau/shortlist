/**
 * The "Your requests" row's own block in the editor (issue #127): the window field, the sources
 * panel, and the own-tags preview.
 *
 * The panel is what tells an owner whether the row CAN know who asked for what, so what it pins is
 * that every source's state is shown as the server read it (never inferred from `problems`), that
 * the panel loads once and then only on Check (the endpoint makes dozens of external calls), and
 * that the tag preview says plainly when a tag fits more than one person.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { YourRequestsBlock } from "@/components/rows/row-kind-settings";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { blankInput } from "@/lib/collections";
import { visibleSettings } from "@/lib/row-kinds";
import type { CollectionInput, RowSources } from "@/lib/types";
import { CTX } from "@/test/row-kind-fixtures";

const { getRequestRowSources } = vi.hoisted(() => ({
  getRequestRowSources: vi.fn<(pattern: string, rowId: number | null) => Promise<RowSources>>(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getRequestRowSources: (pattern: string, rowId: number | null = null) => getRequestRowSources(pattern, rowId),
    },
  };
});

const CONNECTED: RowSources = {
  overseerr: "connected",
  radarr: "off",
  sonarr: "off",
  complete: true,
  problems: [],
  seerr_requests: 7,
  seerr_requesters: 6,
  seerr_linked: 6,
  servers: [],
  tagged_movies: 0,
  tagged_shows: 0,
  people: [],
  tags: [],
};

const NOTHING: RowSources = {
  ...CONNECTED,
  overseerr: "off",
  complete: false,
  seerr_requests: 0,
  seerr_requesters: 0,
  seerr_linked: 0,
};

/** The block on a live form: `set` merges into the row, as the editor's does. */
function Harness({
  initial,
  set,
  rowId = null,
}: {
  initial: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  rowId?: number | null;
}) {
  const [input, setInput] = useState(initial);
  return (
    <YourRequestsBlock
      input={input}
      set={(patch) => {
        set(patch);
        setInput((current) => ({ ...current, ...patch }));
      }}
      ctx={CTX}
      shown={visibleSettings(input, CTX)}
      hidden={[]}
      settings={undefined}
      users={[]}
      rowId={rowId}
    />
  );
}

function renderBlock(input: CollectionInput, rowId: number | null = null) {
  const set = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Harness initial={input} set={set} rowId={rowId} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return set;
}

const requestsRow = (patch: Partial<CollectionInput> = {}): CollectionInput => ({
  ...blankInput(),
  requests_row: true,
  requests_window_days: 90,
  ...patch,
});

beforeEach(() => {
  getRequestRowSources.mockReset();
  getRequestRowSources.mockResolvedValue(CONNECTED);
});

describe("YourRequestsBlock", () => {
  it("shows each source's state and the window field", async () => {
    renderBlock(requestsRow());
    expect(screen.getByLabelText("Show titles that landed in the last")).toHaveValue(90);
    expect(await screen.findByText("Connected")).toBeInTheDocument();
    expect(screen.getByText(/7 requests/)).toBeInTheDocument();
    expect(screen.getAllByText("Off")).toHaveLength(2);
    expect(
      screen.getByText(
        "Older arrivals drop off. 0 keeps every title until they’ve watched it.",
      ),
    ).toBeInTheDocument();
  });

  it("offers an early-refresh switch that writes requests_early_refresh", () => {
    const set = renderBlock(requestsRow({ requests_early_refresh: true }));
    const toggle = screen.getByRole("switch", { name: "Update as soon as a request lands" });
    expect(toggle).toBeChecked();
    expect(
      screen.getByText(
        "Adds a request to their row soon after it lands on Plex, without waiting for the schedule.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(set).toHaveBeenLastCalledWith({ requests_early_refresh: false });
  });

  it("writes the window back as a whole number of days, never below 0", () => {
    const set = renderBlock(requestsRow());
    const field = screen.getByLabelText("Show titles that landed in the last");
    fireEvent.change(field, { target: { value: "30" } });
    expect(set).toHaveBeenLastCalledWith({ requests_window_days: 30 });
    expect(field).toHaveValue(30);
    fireEvent.change(field, { target: { value: "-4" } });
    expect(set).toHaveBeenLastCalledWith({ requests_window_days: 0 });
    fireEvent.change(field, { target: { value: "2.6" } });
    expect(set).toHaveBeenLastCalledWith({ requests_window_days: 3 });
  });

  it("reads the sources once on mount with the saved pattern, and again only on Check", async () => {
    renderBlock(requestsRow({ requests_tag_pattern: "req-{username}" }));
    await screen.findByText("Connected");
    expect(getRequestRowSources).toHaveBeenCalledTimes(1);
    expect(getRequestRowSources).toHaveBeenCalledWith("req-{username}", null);

    const pattern = screen.getByLabelText("Tag pattern");
    await userEvent.type(pattern, "-x");
    expect(pattern).toHaveValue("req-{username}-x");
    expect(getRequestRowSources).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "Check" }));
    await waitFor(() => expect(getRequestRowSources).toHaveBeenCalledTimes(2));
    expect(getRequestRowSources).toHaveBeenLastCalledWith("req-{username}-x", null);

    // The same pattern again is still a fresh read, not a cache hit.
    await userEvent.click(await screen.findByRole("button", { name: "Check" }));
    await waitFor(() => expect(getRequestRowSources).toHaveBeenCalledTimes(3));
  });

  it("passes the saved row's id on every read so the server judges the tag against the other rows too", async () => {
    renderBlock(requestsRow({ requests_tag_pattern: "req-{username}" }), 7);
    await screen.findByText("Connected");
    expect(getRequestRowSources).toHaveBeenLastCalledWith("req-{username}", 7);

    await userEvent.type(screen.getByLabelText("Tag pattern"), "-x");
    await userEvent.click(screen.getByRole("button", { name: "Check" }));
    await waitFor(() => expect(getRequestRowSources).toHaveBeenCalledTimes(2));
    expect(getRequestRowSources).toHaveBeenLastCalledWith("req-{username}-x", 7);
  });

  it("lists the tags it found, and says when one fits more than one person", async () => {
    getRequestRowSources.mockResolvedValue({
      ...CONNECTED,
      tags: [
        { label: "req-sarah", source: "pattern", user_id: 2, display_name: "Sarah", titles: 4, ambiguous: false },
        { label: "req-mike", source: "pattern", user_id: null, display_name: "", titles: 1, ambiguous: true },
      ],
    });
    renderBlock(requestsRow({ requests_tag_pattern: "req-{username}" }));
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]!).getByText("req-sarah")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Sarah")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("4")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("No one")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("Fits more than one person")).toBeInTheDocument();
  });

  it("points an Overseerr tag nobody holds at the person's page, but not while Overseerr can't be read", async () => {
    const unheld = { label: "12-sarah", source: "overseerr" as const, user_id: null, display_name: "", titles: 1, ambiguous: false };
    getRequestRowSources.mockResolvedValue({ ...CONNECTED, tags: [unheld] });
    renderBlock(requestsRow());
    expect(await screen.findByText("Choose this account on the person’s page")).toBeInTheDocument();
    cleanup();

    // During an outage every Overseerr tag names nobody: the cause is the outage, not a missing choice.
    getRequestRowSources.mockResolvedValue({ ...CONNECTED, overseerr: "unreachable", tags: [unheld] });
    renderBlock(requestsRow());
    expect(await screen.findByText("12-sarah")).toBeInTheDocument();
    expect(screen.queryByText("Choose this account on the person’s page")).toBeNull();
  });

  it("repeats the server's problems word for word", async () => {
    getRequestRowSources.mockResolvedValue({
      ...CONNECTED,
      overseerr: "unreachable",
      problems: ["Overseerr: connection refused"],
    });
    renderBlock(requestsRow());
    expect(await screen.findByText("Unreachable")).toBeInTheDocument();
    expect(screen.getByText("Overseerr: connection refused")).toBeInTheDocument();
  });

  it("says when nothing can tell it who asked for what, and where to fix that", async () => {
    getRequestRowSources.mockResolvedValue(NOTHING);
    renderBlock(requestsRow());
    expect(await screen.findAllByText("Off")).toHaveLength(3);
    expect(
      screen.getByText(
        /Needs Overseerr or Jellyseerr, or Radarr\/Sonarr with request tags\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Settings/ })).toHaveAttribute("href", "/settings#connections");
  });

  it("re-reads the sources from Check again in the panel header, with the pattern as it stands", async () => {
    // Check lives inside the folded "Use my own tags" details, so re-checking a source that just
    // came back needed the pattern opened first.
    renderBlock(requestsRow({ requests_tag_pattern: "req-{username}" }));
    await screen.findByText("Connected");
    expect(getRequestRowSources).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(getRequestRowSources).toHaveBeenCalledTimes(2));
    expect(getRequestRowSources).toHaveBeenLastCalledWith("req-{username}", null);
  });

  it("shows the server's reason for a failed check as text, not as a hover title", async () => {
    getRequestRowSources.mockRejectedValueOnce(new ApiError(502, "Overseerr didn't answer."));
    renderBlock(requestsRow());

    expect(await screen.findByText(/Overseerr didn't answer\./)).not.toHaveAttribute("title");
  });

  it("says when the check itself failed, and Check tries again", async () => {
    getRequestRowSources.mockRejectedValueOnce(new Error("boom"));
    renderBlock(requestsRow());
    expect(await screen.findByText(/Couldn.t check the sources/)).toBeInTheDocument();
    getRequestRowSources.mockResolvedValue(CONNECTED);
    await userEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText("Connected")).toBeInTheDocument();
  });

  it("explains that a person with nothing ready gets no row", async () => {
    renderBlock(requestsRow());
    expect(
      screen.getByText(
        "A person with nothing ready gets no row. It appears on the first run after something they asked for lands, and goes again once they’ve watched everything in it.",
      ),
    ).toBeInTheDocument();
  });

  it("counts people, not persons", async () => {
    getRequestRowSources.mockResolvedValue({
      ...CONNECTED,
      people: [
        { user_id: 3, display_name: "Sarah", linked: true, ready: 2 },
        { user_id: 4, display_name: "Mike", linked: true, ready: 1 },
      ],
    });
    renderBlock(requestsRow());

    expect(await screen.findByText("7 requests from 6 people, 6 linked to someone here")).toBeInTheDocument();
    expect(screen.getByText("2 people with something ready on Plex")).toBeInTheDocument();
  });

  it("says 0 people when nobody has anything ready", async () => {
    getRequestRowSources.mockResolvedValue({
      ...CONNECTED,
      people: [{ user_id: 3, display_name: "Sarah", linked: true, ready: 0 }],
    });
    renderBlock(requestsRow());

    expect(await screen.findByText("0 people with something ready on Plex")).toBeInTheDocument();
  });

  it("keeps the tags panel open while the pattern is cleared to type a new one", async () => {
    renderBlock(requestsRow({ requests_tag_pattern: "r" }));
    const panel = screen.getByText("Use my own tags").closest("details")!;
    expect(panel).toHaveAttribute("open");

    await userEvent.clear(screen.getByLabelText("Tag pattern"));

    expect(panel).toHaveAttribute("open");
  });

  it("keeps the tags panel open after a failed check succeeds on a row with no pattern", async () => {
    getRequestRowSources.mockRejectedValueOnce(new Error("boom"));
    renderBlock(requestsRow());
    await screen.findByText(/Couldn.t check the sources/);
    const panel = screen.getByText("Use my own tags").closest("details")!;
    expect(panel).toHaveAttribute("open");

    await userEvent.click(screen.getByRole("button", { name: "Check" }));
    await screen.findByText("Connected");

    expect(panel).toHaveAttribute("open");
  });

  it("opens and closes the tags panel from its summary", async () => {
    renderBlock(requestsRow());
    const summary = screen.getByText("Use my own tags");
    const panel = summary.closest("details")!;
    expect(panel).not.toHaveAttribute("open");

    await userEvent.click(summary);
    await waitFor(() => expect(panel).toHaveAttribute("open"));
    await userEvent.type(screen.getByLabelText("Tag pattern"), "r{Backspace}");

    expect(panel).toHaveAttribute("open");
  });
});

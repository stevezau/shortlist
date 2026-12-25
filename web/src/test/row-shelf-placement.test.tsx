import type { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowShelfPlacement } from "@/components/rows/row-shelf-placement";
import type * as ApiModule from "@/lib/api";
import type { HubAnchorMap } from "@/lib/types";
import { renderWithProviders } from "@/test/render-app";

const { getLibraries, getLibraryCollections, listCollections } = vi.hoisted(
  () => ({
    getLibraries: vi.fn(),
    getLibraryCollections: vi.fn(),
    listCollections: vi.fn(),
  }),
);

// Preserve the real module (notably the `ApiError` export QueryBoundary's ErrorState relies on for
// `error instanceof ApiError`); override only the `api` client. A bare `{ api }` mock drops ApiError
// and the error-state render throws.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getLibraries: () => getLibraries(),
      getLibraryCollections: (key: string) => getLibraryCollections(key),
      listCollections: () => listCollections(),
    },
  };
});

/** Controlled harness that records the latest hub_anchor the control emits. */
function Harness({
  start,
  onChange,
  pinnedTop,
  onConsumePin,
}: {
  start: HubAnchorMap;
  onChange: (m: HubAnchorMap) => void;
  pinnedTop?: boolean;
  onConsumePin?: () => void;
}) {
  const [value, setValue] = useState<HubAnchorMap>(start);
  return (
    <RowShelfPlacement
      value={value}
      libraryKeys={[]}
      media="both"
      rowSlug="because"
      pinnedTop={pinnedTop}
      onConsumePin={onConsumePin}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
    />
  );
}

function renderControl(
  start: HubAnchorMap = {},
  opts: { pinnedTop?: boolean; onConsumePin?: () => void } = {},
) {
  const latest = { value: start, client: undefined as unknown as QueryClient };
  const { client } = renderWithProviders(<Harness start={start} onChange={(m) => (latest.value = m)} {...opts} />);
  latest.client = client;
  return latest;
}

describe("RowShelfPlacement", () => {
  beforeEach(() => {
    getLibraries.mockResolvedValue([
      { key: "2", title: "TV Shows", type: "show" },
    ]);
    getLibraryCollections.mockResolvedValue([
      { title: "New Series", on_shelf: true },
      { title: "Trending", on_shelf: true },
      // A real collection in the library that is on no Plex shelf (issue #106).
      { title: "Archive 2019", on_shelf: false },
    ]);
    // The row being edited ("because") plus two siblings — only the siblings may be offered.
    listCollections.mockResolvedValue([
      {
        slug: "because",
        name: "Because you watched",
        media: "both",
        library_keys: [],
      },
      {
        slug: "picked",
        name: "Picked for You",
        media: "both",
        library_keys: [],
      },
      {
        slug: "popular",
        name: "Popular on Home Server",
        media: "both",
        library_keys: [],
      },
      // Movies-only: it builds nothing in the TV library this control renders, so it must not be
      // offered there — saving it would look fine and then be skipped every run, silently.
      {
        slug: "movie-only",
        name: "Movie Nights",
        media: "movie",
        library_keys: [],
      },
    ]);
  });

  it("defaults each targeted library to the top of the shelf", async () => {
    // Not "inherit a per-library default" any more: that default was a second source of truth and
    // disagreed with the engine about what its own "Wherever Plex puts them" option meant.
    renderControl();
    expect(await screen.findByText("TV Shows")).toBeTruthy();
    expect(screen.getByLabelText("Position")).toHaveValue("top");
  });

  it("offers 'don't place this row'", async () => {
    const latest = renderControl();
    await screen.findByText("TV Shows");

    await userEvent.selectOptions(screen.getByLabelText("Position"), "off");
    await waitFor(() => expect(latest.value).toEqual({ "2": { enabled: false } }));
  });

  it("sets a per-row anchor when a collection is chosen, and clears it back to default", async () => {
    const latest = renderControl();
    await screen.findByText("TV Shows");

    await userEvent.selectOptions(screen.getByLabelText("Position"), "before");
    await userEvent.selectOptions(
      await screen.findByLabelText("Before"),
      "coll:New Series",
    );
    await waitFor(() =>
      expect(latest.value).toEqual({
        "2": { anchor: "New Series", row: "", before: true },
      }),
    );

    await userEvent.selectOptions(screen.getByLabelText("Position"), "top");
    await waitFor(() => expect(latest.value).toEqual({ "2": { top: true } }));
  });

  it("offers the OTHER Shortlist rows as anchors, and never the row being edited", async () => {
    // Issue #81. The picker used to offer forty identical-looking "Picked for You" entries — one
    // Plex collection per person, all rendering the same — and placing any of them did nothing. A
    // row is chosen as a ROW, so there is exactly one entry for it whatever the roster size.
    renderControl();
    await screen.findByText("TV Shows");
    await userEvent.selectOptions(screen.getByLabelText("Position"), "after");

    const select = await screen.findByLabelText("After");
    const labels = Array.from(select.querySelectorAll("option")).map(
      (o) => o.textContent,
    );
    expect(labels).toContain("Picked for You");
    expect(labels).toContain("Popular on Home Server");
    expect(labels).not.toContain("Because you watched");
  });

  it("never offers a row that builds nothing in this library", async () => {
    renderControl();
    await screen.findByText("TV Shows");
    await userEvent.selectOptions(screen.getByLabelText("Position"), "after");

    const select = await screen.findByLabelText("After");
    const labels = Array.from(select.querySelectorAll("option")).map(
      (o) => o.textContent,
    );
    expect(labels).toContain("Picked for You");
    expect(labels).not.toContain("Movie Nights");
  });

  it("saves a row anchor as a slug, not a title", async () => {
    // A title names ONE account's copy of a per-person row, so it can only ever place the row for
    // that one account. The slug names the row itself, and each library resolves it to that row's
    // own collections.
    const latest = renderControl();
    await screen.findByText("TV Shows");

    await userEvent.selectOptions(screen.getByLabelText("Position"), "after");
    await userEvent.selectOptions(
      await screen.findByLabelText("After"),
      "row:picked",
    );

    await waitFor(() =>
      expect(latest.value).toEqual({
        "2": { row: "picked", anchor: "", before: false },
      }),
    );
  });

  it("keeps showing a saved row anchor whose row is gone, rather than reading as unset", async () => {
    const latest = renderControl({
      "2": { row: "deleted-row", before: false },
    });
    await screen.findByText("TV Shows");

    const select = await screen.findByLabelText("After");
    expect(
      Array.from(select.querySelectorAll("option")).map((o) => o.textContent),
    ).toContain("deleted-row (row not found)");
    expect(latest.value).toEqual({
      "2": { row: "deleted-row", before: false },
    });
  });

  it("offers an off-shelf collection only as an unselectable option, and says why", async () => {
    // Issue #106: the picker listed every collection the library can manage. One that is not on the
    // Recommended shelf has no position to sit after, so following it buried the row at the very
    // bottom — and nothing on this screen said the setting could never work.
    renderControl({ "2": { anchor: "Archive 2019", row: "", before: false } });
    await screen.findByText("TV Shows");

    const select = await screen.findByLabelText("After");
    const offShelf = Array.from(select.querySelectorAll("option")).find(
      (o) => o.textContent === "Archive 2019",
    );
    expect(offShelf?.disabled).toBe(true);
    expect(
      screen.getByText(/isn’t on any of this library’s Plex shelves/),
    ).toBeTruthy();
    // The ones that CAN anchor are still selectable.
    const onShelf = Array.from(select.querySelectorAll("option")).find(
      (o) => o.textContent === "New Series",
    );
    expect(onShelf?.disabled).toBe(false);
  });

  it("keeps a saved 'before <row>' selected, and states the condition it needs", async () => {
    // Suppressing the row optgroup made the <select> match no option, so the browser fell back to
    // the first enabled one and the screen showed "New Series" — a placement the owner never chose.
    //
    // The condition stated here used to be the INVERSE of the engine's ("only works if Shortlist
    // isn't also positioning that row"). `_shelf_sequence` honours a row-to-row relation only when
    // it is placing BOTH rows, so the requirement is that the other row's placement is ON.
    renderControl({ "2": { row: "picked", anchor: "", before: true } });
    await screen.findByText("TV Shows");

    const select = await screen.findByLabelText<HTMLSelectElement>("Before");
    expect(select.value).toBe("row:picked");
    expect(
      screen.getByText(/other row must be placed by Shortlist/),
    ).toBeTruthy();
  });

  it("states the same condition for 'after <row>', not only 'before'", async () => {
    // The engine's fallback is direction-agnostic: a row whose named row is not placed goes to the
    // top of the shelf whichever side it asked to sit on. Gating the note on `before` left the more
    // common setting with nothing on screen saying so.
    renderControl({ "2": { row: "picked", anchor: "", before: false } });
    await screen.findByText("TV Shows");

    const select = await screen.findByLabelText<HTMLSelectElement>("After");
    expect(select.value).toBe("row:picked");
    expect(
      screen.getByText(/other row must be placed by Shortlist/),
    ).toBeTruthy();
    expect(screen.getByText(/goes to the top of the shelf/)).toBeTruthy();
  });

  it("says a half-finished choice goes to the top, and keeps each select to its own width", async () => {
    renderControl({ "2": { anchor: "", row: "", before: false } });
    await screen.findByText("TV Shows");

    expect(screen.getByText("Pick a row or collection to sit after. Until you do, this row goes to the top of the shelf.")).toBeInTheDocument();
    expect(screen.getByLabelText("Position")).toHaveClass("w-52");
    expect(screen.getByLabelText("Position")).not.toHaveClass("w-full");
    expect(await screen.findByLabelText("After")).not.toHaveClass("w-full");
  });

  it("names the other row's setting with the words of the Position option", async () => {
    renderControl({ "2": { row: "picked", anchor: "", before: false } });
    await screen.findByText("TV Shows");

    const option = screen.getByRole("option", { name: "Don’t place this row" });
    expect(screen.getByText(option.textContent ?? "", { selector: "strong" })).toBeInTheDocument();
  });

  it("sets a per-row 'Top' with no anchor dropdown", async () => {
    const latest = renderControl();
    await screen.findByText("TV Shows");

    await userEvent.selectOptions(screen.getByLabelText("Position"), "top");
    await waitFor(() => expect(latest.value).toEqual({ "2": { top: true } }));
    expect(screen.queryByLabelText("After")).toBeNull();
    expect(screen.queryByLabelText("Before")).toBeNull();
  });

  it("carries a legacy row-level pin over into per-library Top, once, and consumes the pin", async () => {
    const onConsumePin = vi.fn();
    const latest = renderControl({}, { pinnedTop: true, onConsumePin });

    await screen.findByText("TV Shows");
    await waitFor(() => expect(latest.value).toEqual({ "2": { top: true } }));
    expect(onConsumePin).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Position")).toHaveValue("top");
  });

  it("leaves a library's own placement alone when it carries the old pin over", async () => {
    getLibraries.mockResolvedValue([
      { key: "2", title: "TV Shows", type: "show" },
      { key: "3", title: "Kids Shows", type: "show" },
    ]);
    const onConsumePin = vi.fn();
    const latest = renderControl({ "2": { enabled: false } }, { pinnedTop: true, onConsumePin });

    await waitFor(() => expect(onConsumePin).toHaveBeenCalledTimes(1));
    expect(latest.value).toEqual({ "2": { enabled: false }, "3": { top: true } });
  });

  it("does not consume the pin (so pin_top survives) when libraries can't load", async () => {
    getLibraries.mockRejectedValue(new Error("Plex is down"));
    const onConsumePin = vi.fn();
    const latest = renderControl({}, { pinnedTop: true, onConsumePin });

    // The failed read has landed in the cache; the flush lets the effect (not) fire on it.
    await waitFor(() =>
      expect(latest.client.getQueryCache().getAll().some((q) => q.state.status === "error")).toBe(true),
    );
    await act(async () => {});
    expect(onConsumePin).not.toHaveBeenCalled(); // pin_top left intact by the editor
    expect(latest.value).toEqual({});
  });

  it("does not re-pin a library the user has moved off Top", async () => {
    const latest = renderControl({}, { pinnedTop: true });
    await screen.findByText("TV Shows");
    await waitFor(() => expect(latest.value).toEqual({ "2": { top: true } }));

    await userEvent.selectOptions(screen.getByLabelText("Position"), "off");
    await waitFor(() => expect(latest.value).toEqual({ "2": { enabled: false } })); // the move landed
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0)); // give the effect a chance to (wrongly) re-materialize
    });
    expect(latest.value).toEqual({ "2": { enabled: false } }); // the ref guard keeps Top from coming back
  });
});

describe("RowShelfPlacement when a library's collections can't be read", () => {
  it("says so and reads them again on Try again", async () => {
    getLibraries.mockResolvedValue([{ key: "2", title: "TV Shows", type: "show" }]);
    listCollections.mockResolvedValue([]);
    getLibraryCollections.mockReset();
    getLibraryCollections
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValue([{ title: "New Series", on_shelf: true }]);
    renderControl({ "2": { anchor: "New Series", before: false } });

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t load this library’s collections.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("option", { name: "New Series" })).toBeInTheDocument();
  });
});

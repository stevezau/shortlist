import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LibraryPicker } from "@/components/rows/fields/library-picker";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";

const { getLibraries } = vi.hoisted(() => ({ getLibraries: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getLibraries: () => getLibraries() } };
});

function renderPicker(
  libraryKeys: string[],
  media: "movie" | "show" | "both" = "both",
  onChange: (next: {
    library_keys: string[];
    media: string;
  }) => void = () => {},
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <LibraryPicker
        libraryKeys={libraryKeys}
        media={media}
        onChange={onChange}
      />
    </QueryClientProvider>,
  );
}

describe("LibraryPicker", () => {
  // Braces matter: an arrow that RETURNS the mock hands vitest a teardown callback, which it then
  // calls — invoking the rejecting mock with nobody listening.
  beforeEach(() => {
    getLibraries.mockReset();
  });

  it("doesn't claim a targeted row will build everywhere when the library list fails", async () => {
    getLibraries.mockRejectedValue(new ApiError(0, "Plex is unreachable."));
    renderPicker(["2"]);

    const alert = await screen.findByRole("alert");
    // A row with saved library_keys goes on building ONLY in those.
    expect(alert).toHaveTextContent(/Plex is unreachable/i);
    expect(alert).toHaveTextContent(/keeps building in the library you picked/i);
    expect(screen.getByRole("button", { name: /Try again/i })).toBeTruthy();
  });

  it("says the row follows every library when it has no targets and the list fails", async () => {
    getLibraries.mockRejectedValue(new ApiError(0, "Plex is unreachable."));
    renderPicker([]);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /keeps building in every library/i,
    );
  });

  it("retries the library list on demand", async () => {
    getLibraries.mockRejectedValueOnce(new ApiError(0, "Plex is unreachable."));
    getLibraries.mockResolvedValue([
      { key: "1", title: "Movies", type: "movie" },
    ]);
    renderPicker([]);

    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: /Try again/i }));

    expect(await screen.findByText("Movies")).toBeTruthy();
  });

  it("distinguishes an empty Plex server from a failed lookup", async () => {
    getLibraries.mockResolvedValue([]);
    renderPicker([]);

    expect(
      await screen.findByText(/no movie or TV libraries/i),
    ).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("LibraryPicker — an empty selection means every library OF THE ROW'S TYPE", () => {
  const BOTH_TYPES = [
    { key: "1", title: "Movies", type: "movie" },
    { key: "2", title: "TV Shows", type: "show" },
  ];

  it("does not tick libraries a typed row will never build in", async () => {
    // A movies-only row rendered its TV libraries ticked while never building there — and the
    // shelf-position list directly below it disagreed, naming only the movie ones.
    getLibraries.mockResolvedValue(BOTH_TYPES);
    renderPicker([], "movie");

    expect(
      await screen.findByRole("checkbox", { name: /Movies/ }),
    ).toBeChecked();
    expect(
      screen.getByRole("checkbox", { name: /TV Shows/ }),
    ).not.toBeChecked();
  });

  it("leaves the explanation to the editor when every library is ticked", async () => {
    getLibraries.mockResolvedValue(BOTH_TYPES);
    renderPicker([], "both");

    await screen.findByRole("checkbox", { name: /Movies/ });
    expect(screen.queryByText(/One collection per ticked library/)).toBeNull();
  });

  it("explains one collection per library when only some are ticked", async () => {
    getLibraries.mockResolvedValue(BOTH_TYPES);
    renderPicker(["1"], "movie");

    expect(await screen.findByText(/One collection per ticked library/)).toBeInTheDocument();
  });

  it("still ticks everything for a row that covers both", async () => {
    getLibraries.mockResolvedValue(BOTH_TYPES);
    renderPicker([], "both");

    expect(
      await screen.findByRole("checkbox", { name: /Movies/ }),
    ).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /TV Shows/ })).toBeChecked();
  });

  it("keeps the follow-the-server form when a typed row's libraries are all ticked", async () => {
    // Storing explicit keys here would quietly stop the row picking up a library added later.
    // Compared against the libraries of that TYPE, not against every library on the server.
    getLibraries.mockResolvedValue([
      ...BOTH_TYPES,
      { key: "3", title: "4K Movies", type: "movie" },
    ]);
    const onChange = vi.fn();
    renderPicker(["1"], "movie", onChange);

    await screen.findByRole("checkbox", { name: /4K Movies/ });
    await userEvent.click(screen.getByRole("checkbox", { name: /4K Movies/ }));

    expect(onChange).toHaveBeenCalledWith({ library_keys: [], media: "movie" });
  });

  it("switches the row to both when a library of the other type is added", async () => {
    getLibraries.mockResolvedValue(BOTH_TYPES);
    const onChange = vi.fn();
    renderPicker([], "movie", onChange);

    await screen.findByRole("checkbox", { name: /TV Shows/ });
    await userEvent.click(screen.getByRole("checkbox", { name: /TV Shows/ }));

    // Deliberate, and now visible: ticking a TV library on a movies row makes it a both row.
    expect(onChange).toHaveBeenCalledWith({
      library_keys: [],
      media: "both",
    });
  });
});

describe("LibraryPicker — a saved library that is no longer on the server", () => {
  const MOVIE_LIBRARIES = [
    { key: "1", title: "Movies", type: "movie" },
    { key: "3", title: "4K Movies", type: "movie" },
    { key: "4", title: "Kids Movies", type: "movie" },
  ];

  it("is not counted towards every library being ticked", async () => {
    getLibraries.mockResolvedValue(MOVIE_LIBRARIES);
    const onChange = vi.fn();
    renderPicker(["9", "1"], "movie", onChange);

    await userEvent.click(await screen.findByRole("checkbox", { name: /4K Movies/ }));

    expect(onChange).toHaveBeenCalledWith({ library_keys: ["1", "3"], media: "movie" });
  });

  it("says why the last ticked box cannot be unticked", async () => {
    getLibraries.mockResolvedValue([
      { key: "1", title: "Movies", type: "movie" },
      { key: "3", title: "4K Movies", type: "movie" },
    ]);
    renderPicker(["1"], "movie");

    const last = await screen.findByRole("checkbox", { name: /^Movies/ });
    expect(last).toBeDisabled();
    expect(last).toHaveAccessibleDescription("A row needs at least one library.");
    expect(screen.getByRole("checkbox", { name: /4K Movies/ })).toBeEnabled();
  });

  it("says when a saved library is no longer on Plex, and only then", async () => {
    getLibraries.mockResolvedValue([
      { key: "1", title: "Movies", type: "movie" },
      { key: "3", title: "4K Movies", type: "movie" },
    ]);
    renderPicker(["9", "1"], "movie");
    expect(await screen.findByText("A library this row was set to is no longer on Plex.")).toBeInTheDocument();

    cleanup();
    renderPicker(["1"], "movie");
    await screen.findByRole("checkbox", { name: /4K Movies/ });
    expect(screen.queryByText(/no longer on Plex/)).toBeNull();
  });

  it("does not let the last real library be unticked", async () => {
    getLibraries.mockResolvedValue(MOVIE_LIBRARIES);
    const onChange = vi.fn();
    renderPicker(["9", "1"], "movie", onChange);

    await userEvent.click(await screen.findByRole("checkbox", { name: /^Movies/ }));

    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows nothing ticked when every saved library is gone", async () => {
    getLibraries.mockResolvedValue(MOVIE_LIBRARIES);
    renderPicker(["9"], "movie");

    for (const box of await screen.findAllByRole("checkbox")) expect(box).not.toBeChecked();
  });

  it("names the checkboxes as one group", async () => {
    getLibraries.mockResolvedValue(MOVIE_LIBRARIES);
    renderPicker([]);

    await screen.findAllByRole("checkbox");
    expect(screen.getByRole("group", { name: "Libraries" })).toBeInTheDocument();
  });
});

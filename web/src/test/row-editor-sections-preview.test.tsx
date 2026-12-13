import { renderEditor, row, updateCollection, settingsData } from "@/test/row-editor-support";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { RowEditor } from "@/components/rows/row-editor";
import { overrideName } from "@/test/override-name";
import type { Collection } from "@/lib/types";

describe("RowEditor — one page of sections, one way around it", () => {
  const SECTIONS = [
    ["Name & look", "name-and-look"],
    ["Who gets it", "who-gets-it"],
    ["What goes in", "what-goes-in"],
    ["Schedule", "schedule"],
    ["Placement", "placement"],
    ["Requests", "requests"],
    ["Danger zone", "danger-zone"],
  ] as const;
  const section = (name: string) => screen.getByRole("region", { name });

  it("lists the seven sections in order, each a link to that section on the page", () => {
    renderEditor(row(), [], false);
    const nav = screen.getByRole("navigation", { name: "Row settings sections" });
    const links = within(nav).getAllByRole("link");

    // The first text node is the label; a hint such as "1 override" follows it in its own span.
    expect(links.map((link) => link.firstChild?.textContent)).toEqual(SECTIONS.map(([label]) => label));
    expect(links.map((link) => link.getAttribute("href"))).toEqual(SECTIONS.map(([, id]) => `#${id}`));
    const regions = SECTIONS.map(([label, id]) => {
      const region = section(label);
      expect(region).toHaveAttribute("id", id);
      return region;
    });
    // In document order, the order the list gives them.
    regions.slice(1).forEach((region, index) => {
      expect(regions[index]!.compareDocumentPosition(region) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

  it("folds only placement: no section chips, every section on the page, Edit placement opens its controls", async () => {
    renderEditor(row(), [], false);
    expect([...document.querySelectorAll("details[data-settings-group]")].map((group) => group.getAttribute("data-settings-group"))).toEqual(["Placement"]);
    expect(screen.queryByRole("button", { name: "Appearance" })).toBeNull();
    for (const [label] of SECTIONS) expect(section(label)).toBeVisible();
    // Closed, the line says where the row shows; the controls wait behind Edit placement.
    const placement = section("Placement");
    expect(within(placement).getByText("Recommended shelf on · Home screen on · every day")).toBeVisible();
    expect(within(placement).getByLabelText("Sort title prefix")).not.toBeVisible();
    await userEvent.click(within(placement).getByText("Edit placement"));
    expect(within(placement).getByLabelText("Sort title prefix")).toBeVisible();
  });

  it("has no Danger zone for a row being created, which has nothing on Plex yet", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <RowEditor collection={null} users={[]} onClose={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    const nav = screen.getByRole("navigation", { name: "Row settings sections" });
    expect(within(nav).queryByRole("link", { name: "Danger zone" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Live on Plex" })).toBeNull();
  });

  it("keeps everything people see about the row together at the top", () => {
    // The name, description and poster used to be three groups apart — the last two folded near the
    // bottom — so the settings that decide what someone sees on Plex were the hardest to find.
    renderEditor(row());

    const looks = section("Name & look");
    expect(within(looks).getByText("Changed with Rename on Plex")).toBeInTheDocument();
    expect(within(looks).getByLabelText("Description")).toBeInTheDocument();
    expect(within(looks).getByRole("button", { name: "Plex default" })).toBeInTheDocument();
    expect(within(looks).getByText("On Plex")).toBeInTheDocument();
  });

  it("puts each setting in the section that answers its question", () => {
    renderEditor(row());

    expect(within(section("What goes in")).getByText("How many titles")).toBeInTheDocument();
    expect(within(section("What goes in")).getByRole("button", { name: "Best match" })).toBeInTheDocument();
    expect(within(section("What goes in")).getByText("Row type: Picked for You")).toBeInTheDocument();
    expect(within(section("Schedule")).getByText("Runs on…", { selector: "label" })).toBeInTheDocument();
    expect(within(section("What goes in")).getByText("Titles refresh every…")).toBeInTheDocument();
    expect(within(section("Placement")).getByLabelText("Sort title prefix")).toBeInTheDocument();
    expect(within(section("Placement")).getByRole("button", { name: "Every day" })).toBeInTheDocument();
  });

  it("shows the Requests settings outright when requests are on", async () => {
    settingsData.current = { "requests.enabled": true };
    renderEditor(row({ request_tag: "family-picks" }));

    expect(await within(section("Requests")).findByDisplayValue("family-picks")).toBeVisible();
  });

  it("says in the Requests section when requests are off", async () => {
    settingsData.current = { "requests.enabled": false };
    renderEditor(row({ request_tag: "family-picks" }));

    const requests = section("Requests");
    expect(await within(requests).findByText(/Requests are turned off/)).toBeInTheDocument();
    expect(within(requests).queryByLabelText(/Request tag/)).toBeNull();
  });

  it("shows a warning that used to be buried in a collapsed group", () => {
    // The reason the accordions had to go. This advice decides whether a movies-and-TV row builds
    // at all, and it lived inside a section that started closed.
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        media: "both",
        max_seeds: 1,
      }),
    );

    expect(
      screen.getByText(/one of your two libraries would get nothing/i),
    ).toBeVisible();
  });
});

describe("RowEditor — a typed row says so", () => {
  it("summarises an empty library selection as that row's TYPE, not every library", async () => {
    // "[]" means every library OF THIS ROW'S TYPE. Saying "every library" on a movies row
    // contradicted the picker directly below it, which ticks only the movie ones.
    renderEditor(row({ media: "movie", library_keys: [] }));
    expect(screen.getByText(/every movie library/)).toBeInTheDocument();

    cleanup();
    renderEditor(row({ media: "show", library_keys: [] }));
    expect(screen.getByText(/every TV library/)).toBeInTheDocument();

    cleanup();
    renderEditor(row({ media: "both", library_keys: [] }));
    expect(screen.getByText(/every library/)).toBeInTheDocument();
  });

  it("saves a description and sort title prefix, and shows what the row sorts as", async () => {
    renderEditor(row());

    await userEvent.type(screen.getByLabelText("Description"), "Picked nightly");
    await userEvent.type(screen.getByLabelText("Sort title prefix"), "!010_");
    expect(screen.getByText("!010_Hidden Gems")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(-1)?.[1] as Collection;
    expect(body.description).toBe("Picked nightly");
    expect(body.sort_title_prefix).toBe("!010_");
  });

  it("shows a TV-only row sorting under a TV library's name, not a movie library's", () => {
    // The editor has to hand the field the row's media: the field defaulted to "Movies" on its own.
    renderEditor(
      row({
        media: "show",
        name_template: "More {library_name} to watch",
        sort_title_prefix: "!010_",
      }),
    );

    expect(screen.getByText("!010_More TV Shows to watch")).toBeInTheDocument();
    expect(screen.queryByText("!010_More Movies to watch")).not.toBeInTheDocument();
  });

  it("previews the description on the Plex card as the sample person would see it", async () => {
    renderEditor(row());

    await userEvent.type(
      screen.getByLabelText("Description"),
      "Picked for {{user}",
    );

    const looks = screen.getByRole("region", { name: "Name & look" });
    expect(within(looks).getByText("Picked for Sarah")).toBeInTheDocument();
  });

  it("offers the recently-finished cooldown only on a watch-it-again row", () => {
    // It only changes a rewatch row; on any other row it would be a dial that does nothing.
    renderEditor(row({ rewatch: false }));
    expect(
      screen.queryByLabelText(/Skip titles finished in the last/i),
    ).not.toBeInTheDocument();

    cleanup();
    renderEditor(row({ rewatch: true, watched_pct: 1 }));
    expect(screen.getByLabelText(/Skip titles finished in the last/i)).toHaveValue(30);
  });

  it("saves a changed cooldown", async () => {
    renderEditor(row({ rewatch: true, watched_pct: 1 }));

    const input = screen.getByLabelText(/Skip titles finished in the last/i);
    await userEvent.clear(input);
    await userEvent.type(input, "90");
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(-1)?.[1] as Collection;
    expect(body.rewatch_cooldown_days).toBe(90);
  });

  it("names the rewatch switch after the row someone wants", () => {
    // The old label ("Lead with things they've seen") could only be understood by someone who had
    // already understood that the percentage above is a ceiling. The switch is now a kind.
    renderEditor(row());
    expect(
      screen.getByRole("radio", { name: "Watch it again" }),
    ).toBeInTheDocument();
  });
});

describe("RowEditor — settings that would do nothing are not offered", () => {
  it("hides the AI-search cap on a row that doesn't use AI web search", async () => {
    // It caps ONE source's lookups. On a row without that source it changes nothing, and it sits
    // next to the row-wide seed budget, so leaving it on such a row read as a rival answer to the
    // same question.
    settingsData.current = { "candidates.sources": ["tmdb_similar"] };
    renderEditor(row({ recent_count: 5 }));

    expect(
      await screen.findByText("Recent watches to match"),
    ).toBeInTheDocument();
    expect(
      screen.queryByLabelText(/Recent watches for AI web search/i),
    ).not.toBeInTheDocument();
  });

  it("offers it once the row's own sources include AI web search", async () => {
    settingsData.current = { "candidates.sources": ["tmdb_similar"] };
    renderEditor(row({ recent_count: 5, candidate_sources: ["llm_web"] }));

    expect(
      await screen.findByLabelText(/^Recent watches for AI web search$/i),
    ).toBeInTheDocument();
  });
});

describe("RowEditor — history mix", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("is hidden on a row without AI web search", async () => {
    settingsData.current = { "candidates.sources": ["tmdb_similar"] };
    renderEditor(row());
    await screen.findByText("Recent watches to match");
    expect(screen.queryByText("History for AI web search")).not.toBeInTheDocument();
  });

  it("names the server's preset while the row follows it", async () => {
    settingsData.current = {
      "candidates.sources": ["llm_web"],
      "recommendations.favourite_count": 6,
      "recommendations.older_count": 6,
    };
    renderEditor(row({ favourite_count: null, older_count: null }));
    expect(await screen.findByText("History for AI web search")).toBeInTheDocument();
    expect(screen.getByText("Balanced")).toBeInTheDocument();
  });

  it("round-trips a per-row mix into the PATCH body, starting from the server's counts", async () => {
    settingsData.current = {
      "candidates.sources": ["llm_web"],
      "recommendations.favourite_count": 3,
      "recommendations.older_count": 3,
    };
    renderEditor(row({ favourite_count: null, older_count: null }));
    await userEvent.click(
      await screen.findByRole("button", { name: overrideName(/history for ai web search/i) }),
    );
    await userEvent.click(screen.getByRole("radio", { name: "Deep" }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const saved = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(saved.favourite_count).toBe(10);
    expect(saved.older_count).toBe(10);
  });
});

describe("RowEditor — the outcome preview", () => {
  beforeEach(() => {
    settingsData.current = {};
  });

  it("shows what a templated name becomes, not the raw placeholder", () => {
    renderEditor(row({ name_template: "Because you watched {top_seed}" }));

    expect(screen.getByText(/“Because you watched Fargo”/)).toBeInTheDocument();
  });
});

describe("RowEditor — the preview tells the truth about who varies", () => {
  it("does not claim a SHARED row is named per person", () => {
    // A shared row is one Plex collection everybody sees. Only {library_name} moves.
    renderEditor(
      row({ build: "shared", name_template: "Popular {library_name} here" }),
    );

    expect(
      screen.queryByText(/each person gets their own name/i),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/each library gets its own/i)).toBeInTheDocument();
  });

  it("says a per-person row is named per person", () => {
    renderEditor(
      row({
        build: "per_person",
        name_template: "Because you watched {top_seed}",
      }),
    );

    expect(
      screen.getByText(/each person gets their own name/i),
    ).toBeInTheDocument();
  });
});

describe("RowEditor — the preview's sample library", () => {
  it("previews a TV-only row with a TV library, not a movie one", () => {
    // "More Movies to watch" on a shows-only row is a name it can never produce.
    renderEditor(
      row({ media: "show", name_template: "More {library_name} to watch" }),
    );

    expect(screen.getByText(/“More TV Shows to watch”/)).toBeInTheDocument();
  });
});

describe("RowEditor — only series they haven't started", () => {
  beforeEach(() => {
    updateCollection.mockClear();
    settingsData.current = {};
  });

  it("offers the switch on a films-and-shows row, not just a shows-only one", () => {
    // The bug: gated on `media === "show"`, so the default "both" row — the one most installs have —
    // could never turn this on, even though the API accepts it and the engine honours it. The API
    // refuses exactly one combination, movies-only, and the control now matches that.
    renderEditor(row({ media: "both" }));

    expect(
      screen.getByRole("switch", {
        name: /only series they have not started/i,
      }),
    ).toBeInTheDocument();
  });

  it("hides it on a movies-only row, which is the one thing the API refuses", () => {
    renderEditor(row({ media: "movie" }));

    expect(
      screen.queryByRole("switch", {
        name: /only series they have not started/i,
      }),
    ).not.toBeInTheDocument();
  });

  it("says the switch only matters once already-watched titles are allowed", () => {
    // Since 1.2 a 0% row drops started shows anyway, so the old copy ("normally only finished shows
    // are skipped") described a rule that no longer exists.
    renderEditor(row({ media: "show" }));

    expect(
      screen.getByText(
        /Only matters if already-watched titles are allowed/i,
      ),
    ).toBeInTheDocument();
  });

  it("round-trips the flag on a both row into the PATCH body", async () => {
    renderEditor(row({ media: "both", unstarted_only: false }));

    await userEvent.click(
      screen.getByRole("switch", {
        name: /only series they have not started/i,
      }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const call = updateCollection.mock.calls.at(0);
    expect((call?.[1] as Collection).unstarted_only).toBe(true);
  });
});

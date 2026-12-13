import { renderEditor, row, updateCollection, settingsData, librariesData } from "@/test/row-editor-support";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RowEditor } from "@/components/rows/row-editor";
import { overrideName } from "@/test/override-name";
import type { Collection, User } from "@/lib/types";

describe("RowEditor — recent releases", () => {
  beforeEach(() => {
    updateCollection.mockClear();
    settingsData.current = {};
  });

  it("shows the slider only when the row overrides the global default", () => {
    renderEditor(row({ recency: 0.8 }));
    expect(
      screen.getByRole("slider", { name: /release date counts/i }),
    ).toHaveValue("80");
    expect(
      screen.getByRole("button", { name: overrideName(/recent releases/) }),
    ).toHaveTextContent("Reset");
  });

  it("hides the slider while the row is inheriting", () => {
    renderEditor(row({ recency: null }));
    expect(
      screen.queryByRole("slider", { name: /release date counts/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: overrideName(/recent releases/) }),
    ).toHaveTextContent("Override");
  });

  it("stops inheriting at the global's own value, not at zero", async () => {
    // Same trap freshness hit: dropping to 0 on un-inherit silently changes what the row does, so
    // the switch reads as broken. Here it would ALSO be indistinguishable from a deliberate
    // "any era" row, which is a real setting someone might have chosen.
    settingsData.current = { "recommendations.recency": 0.6 };
    renderEditor(row({ recency: null }));

    // The toggle seeds from the global, so wait for the settings read its hint is drawn from.
    await screen.findByText(/60%: leans towards recent releases/i);
    await userEvent.click(
      screen.getByRole("button", { name: overrideName(/recent releases/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect((updateCollection.mock.calls.at(0)?.[1] as Collection).recency).toBe(
      0.6,
    );
  });

  it("offers the control on a row that follows a watch, where freshness is withheld", async () => {
    // A `{top_seed}` row is forced to a nightly cadence, so the editor hides its freshness slider.
    // Which titles win is still a free choice there, so this control must NOT be hidden with it.
    renderEditor(
      row({ name_template: "Because you watched {top_seed}", recency: 0.5 }),
    );

    expect(
      screen.queryByRole("button", { name: overrideName(/refresh every/) }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("slider", { name: /release date counts/i }),
    ).toBeInTheDocument();
  });
});

describe("RowEditor — a shared row hides the dials that do not apply to it", () => {
  beforeEach(() => {
    settingsData.current = {};
  });

  // The "watch it again" switch that was on this list is a kind now, offered on every row by the
  // kind picker, so it is no longer a per-person dial to hide.
  const perPersonOnly = [
    ["button", overrideName(/already-watched/)],
    ["button", overrideName(/refresh every/)],
    ["switch", /not started/i],
    ["button", overrideName(/fallback for new people/)],
  ] as const;

  it("offers them on a per-person row", () => {
    // The control: without it, the shared-row assertions below could pass on a broken editor.
    renderEditor(row({ build: "per_person" }));
    for (const [role, name] of perPersonOnly) {
      expect(screen.getByRole(role, { name })).toBeInTheDocument();
    }
  });

  it("hides them on a shared row, rather than promising what the engine ignores", () => {
    // `_shared_row` never calls `_apply_watched_cap`, `_prefer_watched` or `_is_refresh_night`, and
    // cold-start is meaningless for a row built from aggregate history. Showing a control the
    // engine drops is worse than showing none — it states a behaviour.
    renderEditor(row({ build: "shared", min_watchers: 2 }));
    for (const [role, name] of perPersonOnly) {
      expect(screen.queryByRole(role, { name })).not.toBeInTheDocument();
    }
  });

  it("hides every search control, because a shared row does not search", () => {
    // A shared row is a straight tally of the server's most-watched titles. Sources, the seed budget
    // and the AI web-search dials were all inert here the moment it stopped searching, and a control
    // the engine ignores is worse than no control — it promises a behaviour.
    renderEditor(row({ build: "shared", min_watchers: 2 }));

    expect(
      screen.queryByText(/sources you enabled in/i),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText(/shows your server’s most-watched titles/i),
    ).toBeInTheDocument();
  });

  it("still offers those controls on a PER-PERSON row", () => {
    // The matrix cell that keeps the fix honest: hiding them for everyone would gut the per-person
    // row, which is where they all still do something.
    renderEditor(row({ build: "per_person" }));

    expect(
      screen.queryByText(/shows your server’s most-watched titles/i),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText(/sources you enabled in/i),
    ).toBeInTheDocument();
  });

  it("keeps the controls a shared row DOES honour", () => {
    // Sources, libraries and display order all work on the shared path — hiding those would remove
    // real function.
    renderEditor(row({ build: "shared", min_watchers: 2 }));
    expect(screen.getByRole("group", { name: /order/i })).toBeInTheDocument();
  });

  it("does not ask which watch a shared row follows, even with a small seed budget stored", () => {
    // A shared row has no seeds to follow: it is the server's most-watched titles. A budget of 1 or 2 left
    // over from its per-person days used to bring the question back while the budget itself stayed hidden.
    renderEditor(row({ build: "shared", min_watchers: 2, max_seeds: 1 }));
    expect(
      screen.queryByLabelText(/Take turns between their last/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Based on" })).toBeNull();
  });

  it("hides the release-date weight, which a shared row has nothing to apply it to", () => {
    // Recency weights a title's release date inside a SCORED CANDIDATE POOL. A shared row is the
    // server's most-watched titles ranked by how many people watched them, so there is no pool and
    // no score for the weight to act on — offering a dial that silently does nothing is the bug
    // this row type already had with `watched_pct` and `rewatch`. "Newest first" is how a shared
    // row leans modern now.
    renderEditor(row({ build: "shared", min_watchers: 2 }));
    expect(
      screen.queryByRole("button", { name: overrideName(/recent releases/) }),
    ).not.toBeInTheDocument();
  });
});

describe("RowEditor — which days a row appears", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("shows every day by default and says so", () => {
    renderEditor(row({ show_days: [] }));

    expect(
      screen.getByRole("button", { name: "Every day" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByText(/Shows every day/i),
    ).toBeInTheDocument();
  });

  it("names the days it is hidden, which is the question people actually have", () => {
    renderEditor(row({ show_days: [1, 3, 5] }));

    expect(
      screen.getByText(/Hidden on Tuesday, Thursday, Saturday and Sunday/i),
    ).toBeInTheDocument();
  });

  it("round-trips chosen days into the PATCH body as ISO weekdays", async () => {
    renderEditor(row({ show_days: [1] }));

    await userEvent.click(screen.getByRole("button", { name: "Wed" }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.show_days).toEqual([1, 3]);
  });

  it("clears the schedule back to every day", async () => {
    renderEditor(row({ show_days: [1, 3] }));

    await userEvent.click(screen.getByRole("button", { name: "Every day" }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.show_days).toEqual([]);
  });

  it("refuses to deselect the last remaining day", async () => {
    // [] means EVERY day to the API, so letting the last chip off would turn "only Mondays" into
    // "always on" — the exact opposite of the click. Clearing is what "Every day" is for.
    renderEditor(row({ show_days: [1] }));

    await userEvent.click(screen.getByRole("button", { name: "Mon" }));

    expect(screen.getByRole("button", { name: "Mon" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});

describe("RowEditor — seasons", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("round-trips the seasons and their days into the PATCH body", async () => {
    renderEditor(row({ name: "{season} picks", seasons: ["christmas"] }));

    await userEvent.click(await screen.findByRole("checkbox", { name: /Halloween/ }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.seasons).toEqual(["halloween", "christmas"]);
    expect(body.season_lead_days).toBe(30);
  });

  it("tells the owner AI web search sits out on a seasonal row", () => {
    // The engine drops it there, so a sources control that still offers it without a word would
    // promise searches the row never makes.
    renderEditor(row({ seasons: ["christmas"] }));

    expect(screen.getByText(/AI web search is off on a seasonal row/i)).toBeInTheDocument();
  });

  it("says nothing about seasons on an ordinary row's sources", () => {
    renderEditor(row());

    expect(screen.queryByText(/AI web search is off on a seasonal row/i)).toBeNull();
  });

  it("does not offer seasons on the default row", () => {
    // Its title is the global template every person's row renders, which follows no season; the server
    // refuses seasons there, so the group would only offer a save that fails.
    renderEditor(row({ slug: "picked", name: "✨ {library_name} Picked for You" }));

    expect(screen.queryByRole("checkbox", { name: /Halloween/ })).toBeNull();
    expect(screen.queryByText("Not seasonal")).toBeNull();
  });
});

describe("RowEditor — switching to a day schedule does not guess at today", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("ticks the whole week, which still means every day", async () => {
    // It used to seed the BROWSER's weekday. Days turn over on the server's clock, so with the two
    // either side of midnight that pre-selected a day which was not today on the server — and saving
    // straight away hid the row. Seen live: browser on Wednesday, server already on Thursday.
    renderEditor(row({ show_days: [] }));

    await userEvent.click(
      screen.getByRole("button", { name: "Only on these days" }),
    );

    for (const name of ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    }
  });

  it("narrows only when you untick a day", async () => {
    renderEditor(row({ show_days: [] }));

    await userEvent.click(
      screen.getByRole("button", { name: "Only on these days" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Sun" }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.show_days).toEqual([1, 2, 3, 4, 5, 6]);
  });
});


describe("RowEditor — audience availability", () => {
  it("does not present a failed roster as an empty audience", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const retry = vi.fn();
    render(<MemoryRouter><QueryClientProvider client={client}><RowEditor collection={row()} users={[]} audienceState="error" onRetryAudience={retry} onClose={() => {}} /></QueryClientProvider></MemoryRouter>);
    expect(screen.queryByText(/No users yet/)).not.toBeInTheDocument();
    const audience = within(screen.getByRole("region", { name: "Who gets it" }));
    expect(audience.getByRole("alert")).toHaveTextContent("Couldn’t load the audience. Your saved audience is unchanged.");
    await userEvent.click(audience.getByRole("button", { name: "Retry audience" }));
    expect(retry).toHaveBeenCalledOnce();
  });
});


it("asks before a rename discards unsaved row settings", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rename = vi.fn();
  render(<MemoryRouter><QueryClientProvider client={client}><RowEditor collection={row()} users={[]} onClose={() => {}} onRename={rename} /></QueryClientProvider></MemoryRouter>);
  await userEvent.type(screen.getByLabelText("Description"), "a draft description");
  await userEvent.click(screen.getByRole("button", { name: "Rename on Plex…" }));
  await userEvent.type(screen.getByLabelText("New name"), " updated");
  await userEvent.click(screen.getByRole("button", { name: "Rename on Plex" }));
  expect(screen.getByRole("dialog", { name: "Discard unsaved settings and rename?" })).toBeInTheDocument();
  expect(rename).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  expect(screen.getByLabelText("Description")).toHaveValue("a draft description");
});

describe("RowEditor — the overview a row opens with", () => {
  beforeEach(() => {
    settingsData.current = {};
    librariesData.current = [
      { key: "1", title: "Movies", type: "movie" },
      { key: "2", title: "TV Shows", type: "show" },
    ];
  });

  it("names the row as written and lists what it is called in each library", async () => {
    renderEditor(row({ name: "✨ {library_name} Picked for You", name_template: "✨ {library_name} Picked for You" }));

    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading).toHaveTextContent("✨ Picked for You");
    expect(heading).not.toHaveTextContent("library name");
    expect(await screen.findByText("✨ Movies Picked for You")).toBeInTheDocument();
    expect(screen.getByText("✨ TV Shows Picked for You")).toBeInTheDocument();
  });

  it("counts a row's overrides beside the section they sit in, and says when it follows the server", () => {
    renderEditor(row({ min_rating: 6.5, refresh_days: 3 }));

    const nav = screen.getByRole("navigation", { name: "Row settings sections" });
    expect(within(nav).getByRole("link", { name: /What goes in/ })).toHaveTextContent("2 overrides");
    expect(within(nav).getByRole("link", { name: /Schedule/ })).not.toHaveTextContent("override");
    expect(within(nav).getByRole("link", { name: /Requests/ })).toHaveTextContent("server default");
  });

  it("shows an inherited setting as one line with its server value, and an override as such", async () => {
    settingsData.current = { "recommendations.refresh_days": 8 };
    renderEditor(row({ refresh_days: null }));

    const field = document.querySelector("[data-setting='refresh_days']") as HTMLElement;
    expect(within(field).getByText("server default")).toBeInTheDocument();
    await userEvent.click(within(field).getByRole("button", { name: overrideName(/refresh every/) }));
    expect(within(field).getByText("overridden here")).toBeInTheDocument();
  });

  it("offers the usual row sizes as one tap", async () => {
    renderEditor(row({ size: 15 }));

    await userEvent.click(screen.getByRole("button", { name: "30 titles" }));
    expect(screen.getByRole("button", { name: "30 titles" })).toHaveAttribute("aria-pressed", "true");
  });

  it("reads placement back as what the people who get it see and what the owner sees", () => {
    renderEditor(row({ placement: "library", placement_friends: "home" }), [
      { id: 4, username: "sarah", display_name: "sarah", enabled: true, user_type: "shared", prefs: {} } as unknown as User,
    ]);

    const placement = screen.getByRole("region", { name: "Placement" });
    expect(within(placement).getByText("What sarah sees")).toBeInTheDocument();
    expect(within(placement).getByText(/Their own row on the Home screen\./)).toBeInTheDocument();
    expect(within(placement).getByText(/Your own row on the Recommended shelf\./)).toBeInTheDocument();
  });
});

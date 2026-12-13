import { user, renderEditor, row, updateCollection, settingsData } from "@/test/row-editor-support";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { RowEditor } from "@/components/rows/row-editor";
import { overrideName } from "@/test/override-name";
import type { Collection } from "@/lib/types";

describe("RowEditor — recent watches to search", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("shows the number field only when the row overrides the global default", async () => {
    settingsData.current = { "candidates.sources": ["llm_web"] };
    renderEditor(row({ recent_count: 5 }));
    expect(
      await screen.findByLabelText(/^Recent watches for AI web search$/i),
    ).toHaveValue(5);
    expect(
      screen.getByRole("button", { name: overrideName(/recent watches for ai web search/) }),
    ).toHaveTextContent("Reset");
  });

  it("round-trips a per-row recent_count into the PATCH body", async () => {
    settingsData.current = { "candidates.sources": ["llm_web"] };
    renderEditor(row({ recent_count: null }));
    await screen.findByRole("button", { name: overrideName(/recent watches for ai web search/) });

    await userEvent.click(
      screen.getByRole("button", { name: overrideName(/recent watches for ai web search/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).recent_count,
    ).toBe(10);
  });
});

describe("RowEditor — recent watches to match", () => {
  beforeEach(() => {
    updateCollection.mockClear();
    settingsData.current = {};
  });

  it("shows the number field only when the row overrides the default", () => {
    renderEditor(row({ max_seeds: 3 }));
    expect(
      screen.getByLabelText(/^Recent watches to match$/i),
    ).toHaveValue(3);
    expect(
      screen.getByRole("button", { name: overrideName(/recent watches to match/) }),
    ).toHaveTextContent("Reset");
  });

  it("round-trips a per-row max_seeds into the PATCH body", async () => {
    // Making a "Because you watched X" row honest — 1 watch on a movies-only row — used to be done by
    // turning this switch off. It is now the Because you watched row's own "Based on" choice.
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        max_seeds: null,
        media: "movie",
      }),
    );

    await userEvent.click(
      screen.getByRole("radio", { name: "Their latest film" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).max_seeds,
    ).toBe(1);
  });

  it("stops inheriting a Picked for You row's count at the global, so it stays Picked for You", async () => {
    // 1 or 2 would make it a Because you watched row, which only the kind picker should do.
    settingsData.current = { "recommendations.max_seeds": 25 };
    renderEditor(row({ max_seeds: null, media: "movie" }));

    // The toggle seeds from the global, so wait for the settings read its hint is drawn from.
    await screen.findByText("25 watches");
    await userEvent.click(
      await screen.findByRole("button", { name: overrideName(/recent watches to match/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).max_seeds,
    ).toBe(25);
  });

  it("round-trips a per-row cold_start into the PATCH body", async () => {
    renderEditor(row({ cold_start: null }));

    await userEvent.click(
      screen.getByRole("button", { name: overrideName(/fallback for new people/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    // "skip", not the global's value: the only reason to reach for this control is to differ from
    // the global, and it is one flip away again.
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).cold_start,
    ).toBe("skip");
  });

  it("a row that inherits sends no cold_start override at all", async () => {
    // The regression that would pin every row to today's global: an editor that materialises
    // "popular" the moment it renders, so opening and saving a row silently ends its inheritance.
    renderEditor(row({ cold_start: null }));

    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).cold_start,
    ).toBeNull();
  });

  it("opens at 2, not 1, for a row covering movies AND TV", async () => {
    // Seeds are balanced across the media types present, so a budget of 1 yields ONE type — a
    // "both" row at 1 gathers nothing for its other half and that library never builds. Making a
    // row about one watch is now the switch to Because you watched.
    renderEditor(row({ max_seeds: null, media: "both" }));

    await userEvent.click(
      screen.getByRole("radio", { name: "Because you watched" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).max_seeds,
    ).toBe(2);
  });

  it("tells a {top_seed} blend that its name mentions only one of its watches", () => {
    // Neutral help now, not an amber "Set it to 1" (owner-approved mockup): a blend is a real choice.
    renderEditor(
      row({ name_template: "Because you watched {top_seed}", media: "movie" }),
    );
    expect(
      screen.getByText(/the name shows the latest/i),
    ).toBeInTheDocument();
    // A movies-only row has no other half to strand, so it must not get the both-media caveat.
    expect(
      screen.queryByText(/one of your two libraries would get nothing/i),
    ).not.toBeInTheDocument();
  });

  it("tells a movies-and-TV {top_seed} row why 1 would strand half of it", () => {
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        media: "both",
        max_seeds: 1,
      }),
    );
    expect(
      screen.getByText(/one of your two libraries would get nothing/i),
    ).toBeInTheDocument();
  });

  it("does not cry 'empty library' at a movies-and-TV row on the global default", () => {
    // At 30 seeds both media types get seeded, so the row builds in both libraries — its problem is
    // that the NAME won't match the contents, which is a different sentence. Saying a library would
    // get nothing there would be plain wrong.
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        media: "both",
        max_seeds: null,
      }),
    );

    expect(
      screen.queryByText(/one of your two libraries would get nothing/i),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText(/the name shows the latest/i),
    ).toBeInTheDocument();
  });

  it("stays quiet for a row whose name makes no such promise", () => {
    renderEditor(row({ name_template: "{library_name} Picked for You" }));
    expect(
      screen.queryByText(/names one watch and fills itself/i),
    ).not.toBeInTheDocument();
  });
});

describe("RowEditor — how often it changes", () => {
  const cadenceBlock = () => screen.queryByText(/Titles refresh every/i);
  const cadenceToggle = () =>
    screen.queryByRole("button", { name: overrideName(/refresh every/) });

  it("drops the setting entirely on a row named after a watch", () => {
    // The engine runs these rows nightly whatever is stored, so there is no cadence to choose. It
    // was left as a slider, and the global default quietly made the row keep naming last week's film
    // (issue #57, reported twice). Replacing it with a heading and a paragraph explaining a control
    // that isn't there was just something else to read past — the section summary already says
    // "refreshes nightly".
    renderEditor(row({ name_template: "Because you watched {top_seed}" }));

    expect(cadenceBlock()).not.toBeInTheDocument();
    expect(cadenceToggle()).not.toBeInTheDocument();
  });

  it("drops it for a cycling row too, named or not", () => {
    // The engine forces nightly for `_names_a_seed(spec) OR seed_window > 1`. Gating the UI on only
    // the first left an unnamed cycling row showing a cadence field — and reporting "frozen" in
    // the section summary — while the engine ran it every night.
    renderEditor(
      row({ name_template: "Tonight's pick", max_seeds: 2, seed_window: 3 }),
    );

    expect(cadenceBlock()).not.toBeInTheDocument();
    expect(cadenceToggle()).not.toBeInTheDocument();
  });

  it("keeps it for a row that follows no watch", () => {
    // Scoped to rows that follow a watch. Everywhere else this is still a real choice, and removing
    // it would take away the only control over how often a row re-curates.
    renderEditor(row({ name_template: "{library_name} Picked for You" }));

    expect(cadenceBlock()).toBeInTheDocument();
    expect(cadenceToggle()).toBeInTheDocument();
  });
});

describe("RowEditor — which watch it follows", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("offers the cycle only to a row built from one or two watches", () => {
    // Above two the row is blending a history and has no single watch to follow, so the question
    // has no answer and asking it would be noise.
    renderEditor(row({ max_seeds: 1 }));
    expect(
      screen.getByLabelText(/Take turns between their last/i),
    ).toBeEnabled();

    cleanup();
    renderEditor(row({ max_seeds: 30 }));
    expect(
      screen.queryByLabelText(/Take turns between their last/i),
    ).not.toBeInTheDocument();
  });

  it("says what the number means, and warns only once it actually cycles", () => {
    renderEditor(row({ max_seeds: 1, seed_window: 1 }));
    expect(
      screen.getByText(/Always the last thing they finished/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/writes to Plex most nights/i),
    ).not.toBeInTheDocument();

    cleanup();
    renderEditor(row({ max_seeds: 1, seed_window: 3 }));
    expect(
      screen.getByText(/Cycles through their last 3 watches/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/writes to Plex most nights/i)).toBeInTheDocument();
  });

  it("stops cycling when the budget grows past the control's range", async () => {
    // The control only renders for a 1..2-seed row. Widening the budget without clearing the window
    // left the row cycling — and forced to nightly rebuilds — with the control gone from the editor,
    // so there was nothing to see it by and no way to undo it.
    // Named after a watch: only then does a blend stay a Because you watched row (`rowKindOf`).
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        max_seeds: 1,
        seed_window: 4,
      }),
    );

    // The budget is "Based on" on a Because you watched row; a blend is the wider budget.
    await userEvent.click(
      screen.getByRole("radio", { name: /A blend of their last/i }),
    );

    expect(
      screen.getByLabelText(/Take turns between their last/i),
    ).toBeDisabled();
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).seed_window,
    ).toBe(1);
  });

  it("round-trips the window into the PATCH body", async () => {
    renderEditor(row({ max_seeds: 1, seed_window: 1 }));

    const field = screen.getByLabelText(/Take turns between their last/i);
    await userEvent.clear(field);
    await userEvent.type(field, "3");
    await userEvent.tab();
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).seed_window,
    ).toBe(3);
  });
});

describe("RowEditor — a shared row that can never build", () => {
  const sharedRow = (patch: Partial<Collection> = {}) =>
    row({ build: "shared", min_watchers: 2, ...patch });
  const warning = () => screen.queryByText(/This row can’t build yet/i);

  it("warns when only one person in the audience is active in runs", () => {
    // The exact shape of issue #3: a shared row on a server with one enabled user can never reach
    // its 2-watcher floor, so it silently reports "skipped" every night forever.
    renderEditor(sharedRow(), [
      user({ id: 1, username: "sarah" }),
      user({ id: 2, username: "mike", enabled: false }),
    ]);
    expect(warning()).toBeInTheDocument();
    expect(
      screen.getByText(/only 1 of them is active in runs/i),
    ).toBeInTheDocument();
  });

  it("counts a PAUSED user as inactive — the engine drops them before any row is built", () => {
    renderEditor(sharedRow(), [
      user({ id: 1, username: "sarah" }),
      user({ id: 2, username: "mike", prefs: { paused: true } }),
    ]);
    expect(warning()).toBeInTheDocument();
  });

  it("says nobody rather than 'only 0' when the audience is empty", () => {
    renderEditor(sharedRow({ audience: "subset", audience_user_ids: [] }), [
      user({ id: 1, username: "sarah" }),
      user({ id: 2, username: "mike" }),
    ]);
    expect(
      screen.getByText(/nobody in its audience is active in runs/i),
    ).toBeInTheDocument();
  });

  it("stays quiet once the row can actually build", () => {
    renderEditor(sharedRow(), [
      user({ id: 1, username: "sarah" }),
      user({ id: 2, username: "mike" }),
    ]);
    expect(warning()).toBeNull();
  });

  it("stays quiet on a per-person row, which has no watcher floor at all", () => {
    renderEditor(row({ build: "per_person" }), [user({ id: 1 })]);
    expect(warning()).toBeNull();
  });
});

describe("RowEditor — name template variables", () => {
  function renderNewRow() {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <RowEditor collection={null} users={[]} onClose={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
  }

  it("tells you which variables the name accepts", () => {
    renderNewRow();
    // Without this the Name box looks like plain text and nobody discovers per-person naming.
    expect(screen.getByText("{user}")).toBeInTheDocument();
    expect(screen.getByText("{library_name}")).toBeInTheDocument();
    expect(screen.getByText("{top_seed}")).toBeInTheDocument();
  });

  it("previews what a templated name becomes on Plex", async () => {
    const user = userEvent.setup();
    renderNewRow();

    // `{{` is user-event's escape for a literal brace, so this types "{user}'s Picks".
    await user.type(screen.getByLabelText("Name"), "{{user}'s Picks");
    expect(within(screen.getByRole("region", { name: "Name & look" })).getByText(/Sarah's Picks/)).toBeInTheDocument();
  });

  it("shows no preview for a plain name — there is nothing to substitute", async () => {
    const user = userEvent.setup();
    renderNewRow();

    await user.type(screen.getByLabelText("Name"), "Hidden Gems");
    expect(screen.queryByText(/would see/)).not.toBeInTheDocument();
  });
});

describe("RowEditor — order", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("marks the row's current order as the pressed option", () => {
    renderEditor(row({ pick_order: "rating" }));

    expect(
      screen.getByRole("button", { name: "Highest rated" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Best match" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("names the rating service the server is configured for", async () => {
    // "Highest rated" alone does not say WHOSE score. The answer lives in a setting the owner may
    // never have opened, so the editor states it where the choice is made.
    settingsData.current = { "recommendations.rating_source": "imdb" };
    renderEditor(row({ pick_order: "rating" }));

    expect(
      await screen.findByText(/Highest IMDb score first/i),
    ).toBeInTheDocument();
  });

  it("explains what the chosen order does, and names shuffle's cost", async () => {
    renderEditor(row({ pick_order: "best" }));
    expect(
      screen.getByText(/Strongest suggestions first/i),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Shuffled" }));

    // The one order that rewrites the collection on Plex when nothing else changed — the owner
    // should not have to discover that from their run history.
    expect(screen.getByText(/Shuffles daily/i)).toBeInTheDocument();
    expect(screen.getByText(/writes to Plex/i)).toBeInTheDocument();
  });

  // Every chip, not just one. The failure this catches is a label reaching the PATCH body as the
  // wrong value, and the six sit next to each other in one control — "Newest released" beside "Just
  // added", "Shuffled" beside "Taking turns" — which is exactly where a mix-up would land.
  it.each([
    ["Best match", "best"],
    ["Highest rated", "rating"],
    ["Newest released", "newest"],
    ["Shuffled", "shuffle"],
    ["Just added", "new_first"],
    ["Taking turns", "rotate"],
  ])("round-trips the %s order into the PATCH body", async (label, value) => {
    // Start on an order that is never the one under test, so a chip that silently fails to register
    // cannot pass by leaving the row on the value we are asserting.
    renderEditor(row({ pick_order: value === "best" ? "shuffle" : "best" }));

    await userEvent.click(screen.getByRole("button", { name: label }));
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).pick_order,
    ).toBe(value);
  });

  it("warns that taking turns writes to Plex on otherwise-unchanged days", async () => {
    renderEditor(row({ pick_order: "best" }));

    await userEvent.click(screen.getByRole("button", { name: "Taking turns" }));

    // Same disclosure "Shuffled" carries above: these are the only two orders that cost a Plex
    // write on a night the row itself did not change, and the owner should not have to find that
    // out from their run history.
    expect(
      screen.getByText(/Rotates the front by one title/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/writes to Plex/i)).toBeInTheDocument();
  });
});

describe("RowEditor — who sorts the row", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  const PLEX_HINT = "Plex builds this row faster. It can only sort by its own rating, by release date, or shuffle.";
  const SHORTLIST_HINT = "Any order below. Plex opens these rows more slowly, most of all in large libraries.";
  const FADED = "The faded orders need Shortlist to sort the row.";

  it("sits directly above the order block, with Shortlist pressed by default", () => {
    renderEditor(row());

    const block = document.querySelector('[data-setting="sorted_by"]') as HTMLElement;
    const order = document.querySelector('[data-setting="pick_order"]') as HTMLElement;
    expect(within(block).getByText("Who sorts this row")).toBeInTheDocument();
    expect(block.compareDocumentPosition(order) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(block.nextElementSibling).toBe(order);
    expect(within(block).getByRole("button", { name: "Shortlist" })).toHaveAttribute("aria-pressed", "true");
    expect(within(block).getByRole("button", { name: "Plex" })).toHaveAttribute("aria-pressed", "false");
    expect(within(block).getByText(SHORTLIST_HINT)).toBeInTheDocument();
    expect(screen.queryByText(FADED)).not.toBeInTheDocument();
  });

  it("says what Plex sorting does and fades the three orders only Shortlist can apply", async () => {
    renderEditor(row({ pick_order: "rating" }));

    await userEvent.click(screen.getByRole("button", { name: "Plex" }));

    expect(screen.getByText(PLEX_HINT)).toBeInTheDocument();
    expect(screen.queryByText(SHORTLIST_HINT)).not.toBeInTheDocument();
    expect(screen.getByText(FADED)).toBeInTheDocument();
    for (const name of ["Best match", "Just added", "Taking turns"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    for (const name of ["Highest rated", "Newest released", "Shuffled"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
  });

  it("leaves every order available when Shortlist sorts", () => {
    renderEditor(row());
    for (const name of ["Best match", "Highest rated", "Newest released", "Shuffled", "Just added", "Taking turns"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
  });

  it("selects no order and blocks saving when Plex is chosen over an order only Shortlist applies", async () => {
    renderEditor(row({ pick_order: "best" }));

    await userEvent.click(screen.getByRole("button", { name: "Plex" }));

    expect(screen.getByText("Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row.")).toBeInTheDocument();
    for (const name of ["Best match", "Highest rated", "Newest released", "Shuffled", "Just added", "Taking turns"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-pressed", "false");
    }
    expect(screen.getByRole("button", { name: /Save changes/i })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Newest released" }));

    expect(screen.queryByText("Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row.")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const sent = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect([sent.sorted_by, sent.pick_order]).toEqual(["plex", "newest"]);
  });

  it("does not block a row Plex already sorts by a valid order", () => {
    renderEditor(row({ sorted_by: "plex", pick_order: "shuffle" }));

    expect(screen.queryByText("Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Shuffled" })).toHaveAttribute("aria-pressed", "true");
  });

  it("describes each order the way Plex applies it", async () => {
    renderEditor(row({ sorted_by: "plex", pick_order: "rating" }));
    expect(screen.getByText("Highest audience rating in Plex first.")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Newest released" }));
    expect(screen.getByText("Most recently released first.")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Shuffled" }));
    expect(screen.getByText("Plex shuffles it again each time it rebuilds the row.")).toBeInTheDocument();
  });

  it("shows Rated by only when Shortlist sorts", async () => {
    renderEditor(row({ pick_order: "rating" }));
    expect(screen.getByLabelText("Rated by · global setting")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Plex" }));

    expect(screen.queryByLabelText("Rated by · global setting")).not.toBeInTheDocument();
  });

  it("round-trips the choice into the PATCH body", async () => {
    renderEditor(row({ sorted_by: "plex", pick_order: "rating" }));

    await userEvent.click(screen.getByRole("button", { name: "Shortlist" }));
    await userEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect((updateCollection.mock.calls.at(0)?.[1] as Collection).sorted_by).toBe("shortlist");
  });

  it("is not offered on a row whose order is fixed", () => {
    renderEditor(row({ requests_row: true }));

    expect(document.querySelector('[data-setting="sorted_by"]')).toBeNull();
  });
});

describe("RowEditor — rating source is answerable where the order is chosen", () => {
  it("reveals the source only when the order actually uses one", async () => {
    // "Highest rated" raises "rated by whom?" at that moment. Answering it in Settings — a different
    // screen, under a different heading — is how the setting stayed undiscovered.
    settingsData.current = { "recommendations.rating_source": "imdb" };
    renderEditor(row({ pick_order: "best" }));
    expect(screen.queryByLabelText("Rated by · global setting")).not.toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("button", { name: "Highest rated" }),
    );

    expect(await screen.findByLabelText("Rated by · global setting")).toHaveValue("imdb");
    expect(screen.getByRole("link", { name: "Global row defaults" })).toHaveAttribute("href", "/settings#defaults");
  });
});

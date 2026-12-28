import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowCard } from "@/components/rows/row-card";
import type * as ApiModule from "@/lib/api";
import type { Collection, User } from "@/lib/types";
import { queryKeys } from "@/lib/queries";
import { fullCollection } from "@/test/support/collection-builders";
import { makeUser } from "@/test/support/user-fixtures";

const updateCollection = vi.fn((_id: number, _body: unknown) =>
  Promise.resolve({}),
);
const getSettings = vi.fn((): Promise<Record<string, unknown>> => Promise.resolve({ "row.size": 25 }));
const startRun = vi.fn((_body: unknown) => Promise.resolve({ run_id: 42 }));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    posterImageUrl: (id: number, version = "") =>
      `/api/collections/${id}/poster/image?v=${encodeURIComponent(version)}`,
    // Not the size the rows below store, so a card shows which of the two it read.
    getSettings: () => getSettings(),
    getLibraries: () =>
      Promise.resolve([
        { key: "1", title: "Movies", type: "movie" },
        { key: "2", title: "4K Movies", type: "movie" },
      ]),
    updateCollection: (id: number, body: unknown) => updateCollection(id, body),
    startRun: (body: unknown) => startRun(body),
  },
}));

const PEOPLE = [makeUser({ id: 3, slug: "sarah" }), makeUser({ id: 4, slug: "mike" })];

const collection = fullCollection;

function renderCard(value: Collection, users: User[] = []) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        {/* A real route table, so "Run lands you on the run it started" is asserted as navigation
            rather than as a mocked callback that could point anywhere. */}
        <Routes>
          <Route
            path="/"
            element={
              <RowCard collection={value} users={users} onEdit={() => {}} />
            }
          />
          <Route path="/runs/:id" element={<p>run detail</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

describe("RowCard", () => {
  beforeEach(() => {
    startRun.mockClear();
    updateCollection.mockClear();
  });

  it("names a fixed AI row for its theme and marks it AI", async () => {
    renderCard(
      collection({
        name: "{theme_emoji} {theme}",
        name_template: "{theme_emoji} {theme}",
        theme_id: 5,
        theme_name: "Heist films",
        theme_emoji: "🕶️",
      }),
    );

    expect(await screen.findByRole("heading", { name: "🕶️ Heist films" })).toBeInTheDocument();
    expect(screen.getByText("AI row")).toBeInTheDocument();
    expect(screen.queryByText("theme emoji")).not.toBeInTheDocument();
  });

  it("drops the emoji slot cleanly when the theme has none", async () => {
    renderCard(
      collection({ name: "{theme_emoji} {theme}", theme_id: 5, theme_name: "Heist films", theme_emoji: null }),
    );

    expect(await screen.findByRole("heading", { name: "Heist films" })).toBeInTheDocument();
  });

  it.each([
    ["{theme_emoji} {theme}", "AI row, a theme each"],
    ["🧭 {theme}", "AI row, a theme each"],
    ["Tonight for you: {theme}", "Tonight for you:"],
  ])("names an Explore row called %s, which has no one theme, without its placeholder", async (name, shown) => {
    renderCard(collection({ name, theme_id: 5, theme_mode: "explore", theme_name: null, theme_emoji: null }));

    expect(await screen.findByRole("heading", { name: shown })).toBeInTheDocument();
    expect(screen.getByText("AI row")).toBeInTheDocument();
  });

  it("does not mark an ordinary row AI", async () => {
    renderCard(collection());

    await screen.findByRole("heading", { name: "Hidden Gems" });
    expect(screen.queryByText("AI row")).not.toBeInTheDocument();
  });

  it("runs just this row, and lands on the run it started", async () => {
    // `collection_ids` has always been part of POST /api/runs; the only way to reach it was the
    // "Run selected rows…" dialog on the Runs page, where you re-picked the row you were looking at.
    renderCard(collection());

    await userEvent.click(
      await screen.findByRole("button", { name: /Run Hidden Gems now/i }),
    );

    // The ids are the whole contract of this button — asserting only that a run started would pass
    // just as happily for "rebuild every row on the server".
    expect(startRun).toHaveBeenCalledWith({ collection_ids: [1] });
    expect(await screen.findByText("run detail")).toBeInTheDocument();
  });

  it("won't run a row that is switched off", async () => {
    // A run SKIPS a disabled row and then takes it off Plex, so "Run" there does the opposite of
    // what the word promises.
    renderCard(collection({ enabled: false }));

    const run = await screen.findByRole("button", {
      name: /Run Hidden Gems now/i,
    });
    expect(run).toBeDisabled();
    await userEvent.click(run, { pointerEventsCheck: 0 });
    expect(startRun).not.toHaveBeenCalled();
  });

  it("offers the way out on the default row, same as every other row", async () => {
    // The default row used to hide this control, so the first card in the list lacked what every
    // card below it had, with nothing on screen explaining why. Disabling it is still the
    // reversible option; deleting it is allowed.
    renderCard(collection({ slug: "picked", name: "Picked for You" }));

    // In the card's "⋯" menu now, so no red text sits on the list until someone opens it.
    await userEvent.click(screen.getByRole("button", { name: "More actions for Picked for You" }));
    expect(screen.getByRole("menuitem", { name: "Remove or delete…" })).toBeInTheDocument();
  });

  it("offers ONE way out, pointing at the editor that explains the difference", async () => {
    // "Remove from Plex" and "Delete" sat here side by side with nothing saying which one loses the
    // row's settings. A hover title cannot say it, because there is no hover on a phone.
    // The editor's danger section already states the difference above the same two buttons.
    renderCard(collection({ id: 9, slug: "gems", name: "Hidden Gems" }));

    await userEvent.click(screen.getByRole("button", { name: "More actions for Hidden Gems" }));
    const out = screen.getByRole("menuitem", { name: "Remove or delete…" });
    expect(out).toHaveAttribute("href", "/rows/9#remove-this-row");
    // Neither of the two ambiguous buttons may survive on the card.
    expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /Remove Hidden Gems from Plex/ }),
    ).toBeNull();
  });

  it("keeps a row's own sources and libraries off the list, where nothing is wrong with them", async () => {
    renderCard(collection({ library_keys: ["2"], refresh_days: 3 }));
    await screen.findByText(/titles, /);
    expect(screen.queryByText(/4K Movies|Titles refresh|^Sources:/)).toBeNull();
  });

  it.each([
    ["a source that isn't set up", { candidate_sources: ["trakt"] }, "Needs setup: Related titles (Trakt)"],
    ["a library that has gone", { library_keys: ["9"] }, "A library it uses is gone from Plex"],
    ["paused AI", { theme_id: 3, ai_paused: true }, "AI paused"],
    ["a day schedule that hides it", { show_days: [1], shown_today: false }, "Hidden today"],
  ] as const)("says %s", async (_what, patch, words) => {
    renderCard(collection(patch as Partial<Collection>));
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("does not read a failed settings load as sources that are fine", async () => {
    getSettings.mockRejectedValueOnce(new Error("boom"));
    renderCard(collection({ candidate_sources: ["trakt"] }));
    expect(await screen.findByText("Couldn’t check where its picks come from")).toBeInTheDocument();
  });

  it("says when a row reaches nobody", async () => {
    renderCard(collection({ audience: "subset", audience_user_ids: [] }), PEOPLE);
    expect(await screen.findByText("No one gets it")).toBeInTheDocument();
  });

  it("reads the row's real libraries into its name", async () => {
    renderCard(collection({ name: "✨ {library_name} Picked for You", library_keys: ["1", "2"] }));
    expect(
      await screen.findByRole("heading", { name: "✨ Movies and 4K Movies Picked for You" }),
    ).toBeInTheDocument();
  });

  // The poster slot is fixed-width whether or not there's an image, so every card in the list lines
  // up. Rendering the <img> conditionally with nothing in its place shifted posterless rows left.
  it("keeps a poster-sized slot for a row with no poster", () => {
    const { container } = renderCard(collection());
    expect(container.querySelector("img")).toBeNull();
    const slot = container.querySelector('[title^="No poster"]');
    expect(slot).toBeTruthy();
    expect(slot?.className).toContain("h-16");
    expect(slot?.className).toContain("w-11");
  });

  it("shows the image, and no placeholder, for a row that has a poster", () => {
    const { container } = renderCard(
      collection({
        poster: {
          mode: "upload",
          title: "",
          subtitle: "",
          style: "",
          has_image: true, image_version: null,
        },
      }),
    );
    const img = container.querySelector("img");
    expect(img).toBeTruthy();
    expect(img?.className).toContain("h-16");
    expect(container.querySelector('[title^="No poster"]')).toBeNull();
  });

  const POSTER = { mode: "upload", title: "", subtitle: "", style: "", has_image: true, image_version: null } as Collection["poster"];
  const picks = (...keys: number[]) => keys.map((rating_key) => ({ rating_key, title: `Title ${rating_key}` }));

  it("shows a cached configured poster ahead of four latest picks", () => {
    const { container } = renderCard(collection({ preview_titles: picks(11, 12, 13, 14), poster: POSTER }));
    const sources = [...container.querySelectorAll("img")].map((img) => img.getAttribute("src"));
    expect(sources).toHaveLength(1);
    expect(sources[0]).toMatch(/^\/api\/collections\/1\/poster\/image/);
    expect(container.querySelector('[title^="No poster"]')).toBeNull();
  });

  it("asks for a replaced upload again instead of the cached picture", () => {
    const poster = { ...POSTER, image_version: "2026-01-02T03:04:05" } as Collection["poster"];
    const { container } = renderCard(collection({ poster }));
    expect(container.querySelector("img")?.getAttribute("src")).toContain("2026-01-02T03%3A04%3A05");
  });

  it("renders configured text with representative library and current season context instead of a collage", async () => {
    const { container } = renderCard(
      collection({
        library_keys: ["2"],
        preview_titles: picks(11, 12, 13, 14),
        poster: {
          mode: "text",
          title: "{season_emoji} {season} Favourites",
          subtitle: "From {library_name}",
          style: "midnight cinema",
          has_image: true, image_version: null,
        },
        season_status: {
          showing: { slug: "christmas", name: "Christmas", emoji: "🎄", starts: "2026-12-01", ends: "2026-12-26" },
          next: null,
        },
      }),
    );

    expect(await screen.findByText("🎄 Christmas Favourites")).toBeInTheDocument();
    expect(await screen.findByText("From 4K Movies")).toBeInTheDocument();
    expect(container.querySelectorAll("img")).toHaveLength(0);
    // One neutral tile: the server picks the real colours, so a local tint would promise ones Plex won't show.
    const tile = container.querySelector<HTMLElement>("[data-poster-words]")!;
    expect(tile).toHaveTextContent("🎄 Christmas FavouritesFrom 4K Movies");
    expect(tile.style.backgroundImage).toBe("");
  });

  it("falls back to the latest-pick collage when no configured poster can render", () => {
    const { container } = renderCard(collection({ preview_titles: picks(11, 12, 13, 14) }));
    const sources = [...container.querySelectorAll("img")].map((img) => img.getAttribute("src"));
    expect(sources).toEqual([
      "/api/picks/11/poster",
      "/api/picks/12/poster",
      "/api/picks/13/poster",
      "/api/picks/14/poster",
    ]);
  });

  it("falls back to the latest-pick collage if a cached poster image no longer loads", () => {
    const { container } = renderCard(collection({ preview_titles: picks(11, 12, 13, 14), poster: POSTER }));
    fireEvent.error(container.querySelector("img")!);
    const sources = [...container.querySelectorAll("img")].map((img) => img.getAttribute("src"));
    expect(sources).toEqual([
      "/api/picks/11/poster",
      "/api/picks/12/poster",
      "/api/picks/13/poster",
      "/api/picks/14/poster",
    ]);
  });

  it("falls back to the placeholder when it has neither enough picks nor a poster", () => {
    const { container } = renderCard(collection({ preview_titles: picks(11) }));
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector('[title^="No poster"]')).toBeTruthy();
  });

  it("asks before turning a row OFF, and does not save until you confirm", async () => {
    // The toggle's consequence reaches past this screen: saving it takes the row off Plex for everyone
    // who has it straight away (`rows/changes.py`, RECONCILE collection.disable). A switch is the wrong
    // amount of ceremony for that on its own.
    const user = userEvent.setup();
    updateCollection.mockClear();
    renderCard(collection({ enabled: true }));

    await user.click(await screen.findByRole("switch"));

    expect(updateCollection).not.toHaveBeenCalled();
    expect(screen.getByText(/removes the row from Plex now, for everyone who has it/i)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /Turn it off/i }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(updateCollection.mock.calls[0]?.[1]).toMatchObject({
      enabled: false,
    });
  });

  it("keeps the row on if you back out of the confirmation", async () => {
    const user = userEvent.setup();
    updateCollection.mockClear();
    renderCard(collection({ enabled: true }));

    await user.click(await screen.findByRole("switch"));
    await user.click(screen.getByRole("button", { name: /Keep it on/i }));

    expect(updateCollection).not.toHaveBeenCalled();
  });

  it("turns a row back ON in one click — enabling removes nothing", async () => {
    const user = userEvent.setup();
    updateCollection.mockClear();
    renderCard(collection({ enabled: false }));

    await user.click(await screen.findByRole("switch"));

    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(updateCollection.mock.calls[0]?.[1]).toMatchObject({
      enabled: true,
    });
  });

  it("keeps Edit, Runs, Rename and the way out in one menu, and no red until it opens", async () => {
    // Four actions sat on every card as buttons, one of them red, so a list of four rows carried four
    // red "Remove or delete" labels before anyone had decided to remove anything.
    const { container } = renderCard(collection({ id: 9, slug: "gems", name: "Hidden Gems" }));

    expect(screen.queryByRole("menu")).toBeNull();
    expect(container.querySelector(".text-destructive-text")).toBeNull();
    // Never renamed in place: renaming is the menu's link to the rename screen.
    expect(screen.queryByRole("button", { name: /^Rename$/i })).toBeNull();

    const trigger = screen.getByRole("button", { name: "More actions for Hidden Gems" });
    expect(trigger).toHaveAttribute("aria-haspopup", "menu");
    await userEvent.click(trigger);

    const menu = screen.getByRole("menu", { name: "More actions for Hidden Gems" });
    const items = within(menu).getAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual(["Edit", "Runs", "Rename on Plex…", "Remove or delete…"]);
    expect(items[1]).toHaveAttribute("href", "/runs?row=gems");
    expect(items[2]).toHaveAttribute("href", "/rows/9/rename");
    expect(items[3]).toHaveAttribute("href", "/rows/9#remove-this-row");
    expect(items[3]).toHaveClass("text-destructive-text");
    expect(items[0]).toHaveFocus();
  });

  it("says when the row last built, and that an off row is on nobody's Plex", async () => {
    const today = new Date();
    today.setHours(2, 30, 0, 0);
    const time = today.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });

    const { unmount } = renderCard(collection({ last_delivered_at: today.toISOString(), on_plex: true }));
    expect(await screen.findByText(`Built today ${time}`)).toBeInTheDocument();
    unmount();

    const offAndOn = renderCard(collection({ last_delivered_at: today.toISOString(), on_plex: false }));
    expect((await screen.findAllByText("Not on Plex until it next builds")).length).toBeGreaterThan(0);
    offAndOn.unmount();

    renderCard(collection({ enabled: false, last_delivered_at: today.toISOString() }));
    // Said twice in the DOM: the wide column, and the line that stands in for it on narrow screens.
    expect((await screen.findAllByText("Off, not on Plex")).length).toBeGreaterThan(0);
  });

  it("walks the menu with the arrow keys and closes it on Escape, back on its button", async () => {
    renderCard(collection());
    const trigger = screen.getByRole("button", { name: "More actions for Hidden Gems" });
    trigger.focus();
    await userEvent.keyboard("{Enter}");

    const items = within(screen.getByRole("menu")).getAllByRole("menuitem");
    await userEvent.keyboard("{ArrowDown}");
    expect(items[1]).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}{ArrowUp}");
    expect(items[3]).toHaveFocus();

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveFocus();
  });

  it("reads a template token as words, keeping the words around it", async () => {
    renderCard(collection({ name: "✨ {user} Picked for You" }));

    expect(screen.getByRole("heading", { name: "✨ each person’s name Picked for You" })).toBeInTheDocument();
    expect(screen.queryByText(/\{user\}/)).toBeNull();
  });

  it("leaves a token the engine does not substitute exactly as typed", () => {
    // The name field is free text and no whitelist is enforced server-side, so `{genre}` reaches
    // Plex as literal braces in the collection title. Dressing it up as a resolved placeholder
    // would hide the typo on the one screen that could show it before the next run ships it.
    renderCard(collection({ name: "Best of {genre}" }));

    expect(screen.getByText(/Best of \{genre\}/)).toBeTruthy();
    expect(screen.queryByText("genre")).toBeNull();
  });

  it("shows the size from Settings on the default row, and each other row's own size", async () => {
    const { unmount } = renderCard(collection({ slug: "picked", size: 15 }));
    expect(await screen.findByText(/, 25 titles,/)).toBeInTheDocument();
    unmount();

    const { client } = renderCard(collection({ size: 15 }));
    // After the settings land, so this can't pass before the default row's size could have been applied.
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));
    expect(screen.getByText(/, 15 titles,/)).toBeInTheDocument();
  });

  it("says a row with no delivery on record is not built yet", async () => {
    renderCard(collection());

    expect((await screen.findAllByText("Not built yet")).length).toBeGreaterThan(0);
  });

  it("says a shared row is one row for everyone", async () => {
    renderCard(collection({ build: "shared", audience: "everyone" }), PEOPLE);

    expect(await screen.findByText(/^One row for everyone, /)).toBeInTheDocument();
  });

  it("says when a movie night ends instead of its schedule", async () => {
    const ends = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000);
    ends.setHours(6, 0, 0, 0);
    renderCard(collection({ movie_night: true, ends_at: ends.toISOString(), schedule: "0 4 * * *" }));

    const day = ends.toLocaleDateString("en-GB", { weekday: "short" });
    expect((await screen.findAllByText(`Ends ${day} 06:00`)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Every day|Daily/i)).toBeNull();
  });

  const agent = (patch: Partial<Collection>) =>
    collection({ theme_mode: "agent", agent_scope: "person", last_delivered_at: null, theme_name: null, ...patch });

  it.each([
    ["\u2728 {theme}", "AI row, a list each"],
    ["{theme_emoji} {theme}", "AI row, a list each"],
    ["Tonight for you: {theme}", "Tonight for you:"],
  ])("names a per-person agent row called %s without its placeholder", async (name, shown) => {
    renderCard(agent({ name, name_template: name }));
    expect(await screen.findByRole("heading", { name: shown })).toBeInTheDocument();
  });

  it("gives an agent row with no list its next step", async () => {
    renderCard(agent({}));
    expect((await screen.findAllByText("No list yet. Run now makes the first one.")).length).toBeGreaterThan(0);
  });
});

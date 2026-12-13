import { renderEditor, switchTo, save, kindRadio, buildRadio, savedBody, updateCollection, settingsData, librariesData } from "@/test/row-editor-kinds-support";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { RowEnableToggle } from "@/components/rows/row-enable-toggle";
import { overrideName } from "@/test/override-name";
import { toInput } from "@/lib/collections";
import { followsAWatch, NIGHTLY_LINE, rowKindOf } from "@/lib/row-kinds";
import type { Collection, CollectionInput } from "@/lib/types";
import { BYW_NAME, CTX, named, row } from "@/test/row-kind-fixtures";

describe("the dialog's nightly line", () => {
  it("appears once the optional {top_seed} name is switched on", async () => {
    renderEditor(row());
    await userEvent.click(kindRadio("Because you watched"));
    const dialog = await screen.findByRole("dialog");
    const lines = () =>
      within(within(dialog).getByRole("list", { name: "What this changes" }))
        .getAllByRole("listitem")
        .map((line) => line.textContent);

    expect(lines()).not.toContain(NIGHTLY_LINE);
    await userEvent.click(within(dialog).getByRole("switch", { name: /Name it after their latest watch/i }));
    expect(lines()).toContain(NIGHTLY_LINE);
  });
});

describe("focus after the dialog", () => {
  it("goes back to the kind that was picked when the dialog is cancelled", async () => {
    renderEditor(row());
    await userEvent.click(buildRadio("Shared"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(buildRadio("Shared")).toHaveFocus());
  });

  it("goes back to the kind that was picked when the dialog is closed with Escape", async () => {
    renderEditor(row());
    await userEvent.click(kindRadio("Watch it again"));
    await screen.findByRole("dialog");
    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(kindRadio("Watch it again")).toHaveFocus());
  });
});

describe("Picked for You's watch count with a global of 1 or 2", () => {
  it("won't follow the global, which would make it a Because you watched row, and says why", async () => {
    settingsData.current = { "recommendations.max_seeds": 2 };
    renderEditor(row({ max_seeds: 5 }));
    const toggle = screen.getByRole("button", { name: overrideName(/recent watches to match/) });

    await waitFor(() => expect(toggle).toBeDisabled());
    expect(toggle).toHaveAccessibleDescription(
      "Following the global default (2) would make this a Because you watched row.",
    );
  });

  it("follows a global of 3 or more as before", async () => {
    settingsData.current = { "recommendations.max_seeds": 3 };
    renderEditor(row({ max_seeds: null }));
    // Only once settings have loaded does the toggle name the global it follows.
    expect(await screen.findByText("3 watches")).toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: overrideName(/recent watches to match/) });
    expect(toggle).toBeEnabled();
    expect(toggle).toHaveTextContent("Override");
  });
});

describe("a Because you watched blend named after a watch", () => {
  it("offers the global default, and keeps a row that follows it following it", async () => {
    settingsData.current = { "recommendations.max_seeds": 30 };
    const collection = row({ ...named(BYW_NAME), max_seeds: null });
    renderEditor(collection);
    const basedOn = screen.getByRole("radiogroup", { name: "Based on" });

    expect(within(basedOn).getByRole("radio", { name: /A blend of their last/ })).toBeChecked();
    const inherit = await within(basedOn).findByRole("switch", { name: "Use the global default (30)" });
    expect(inherit).toBeChecked();
    expect((await savedBody()).max_seeds).toBeNull();
  });

  it("sets the row's own count at the global's value when it stops following it", async () => {
    settingsData.current = { "recommendations.max_seeds": 30 };
    renderEditor(row({ ...named(BYW_NAME), max_seeds: null }));
    await userEvent.click(await screen.findByRole("switch", { name: "Use the global default (30)" }));

    expect((await savedBody()).max_seeds).toBe(30);
  });

  it("follows the global again when switched back on", async () => {
    settingsData.current = { "recommendations.max_seeds": 30 };
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 5, seed_window: 1 }));
    await userEvent.click(await screen.findByRole("switch", { name: "Use the global default (30)" }));

    const body = await savedBody();
    expect(body.max_seeds).toBeNull();
    expect(body.seed_window).toBe(1);
  });

  it("isn't offered on a row whose name doesn't follow a watch, where following a large global reads as Picked for You", () => {
    renderEditor(row({ max_seeds: 2 }));
    expect(screen.queryByRole("switch", { name: /Use the global default \(/ })).toBeNull();
  });

  it("explains a blend in neutral words, without telling the owner to change it", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 5 }));
    const help = screen.getByText(
      "Picks mix all of these watches; the name shows the latest. Taking turns is off while blending.",
    );
    expect(help.className).not.toMatch(/warning/);
    expect(help).not.toHaveAttribute("role");
    expect(screen.queryByText(/Set it to/)).toBeNull();
  });
});

describe("Take turns, disabled", () => {
  it("shows only why, not what the number would do", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 3 }));
    expect(screen.getByLabelText(/Take turns between their last/i)).toBeDisabled();
    expect(screen.getByText(/Doesn't work with a blend of 3 or more/)).toBeInTheDocument();
    expect(screen.queryByText(/Always the last thing they finished/)).toBeNull();
  });
});

describe("Watch it again's new picks", () => {
  it("can take turns when they match 1 or 2 watches, set under When their finished titles run out", async () => {
    renderEditor(row({ rewatch: true, watched_pct: 1, max_seeds: 2, seed_window: 3 }));
    const fillUp = screen.getByRole("region", { name: "When their finished titles run out" });
    const turns = within(fillUp).getByLabelText(/Take turns between their last/i);
    expect(turns).toBeEnabled();
    expect(turns).toHaveValue(3);

    await userEvent.clear(turns);
    await userEvent.type(turns, "4");
    await userEvent.tab();
    expect((await savedBody()).seed_window).toBe(4);
  });
});

describe("a switch never leaves a pair the API refuses", () => {
  it.each(["Watch it again", "Popular on this server"])(
    "turns Only series they haven't started off on the way back from %s once the row only holds movies",
    async (away) => {
      // `collections._validate_pairing` refuses the flag on a movies-only row. The narrowing clears it
      // on screen, but the kind switched to doesn't show it, so the loaded value waits in the baseline.
      librariesData.current = [
        { key: "1", title: "Movies", type: "movie" },
        { key: "2", title: "TV Shows", type: "show" },
      ];
      renderEditor(row({ ...named("✨ {library_name} Picks"), unstarted_only: true }));
      await switchTo(away);
      await userEvent.click(await screen.findByRole("checkbox", { name: /TV Shows/ }));

      await userEvent.click(away === "Popular on this server" ? buildRadio("Per person") : kindRadio("Picked for You"));
      const dialog = await screen.findByRole("dialog");
      const lines = within(within(dialog).getByRole("list", { name: "What this changes" }))
        .getAllByRole("listitem")
        .map((line) => line.textContent);
      expect(lines.join(" ")).not.toContain("Only series they haven't started");
      await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

      const body = await savedBody();
      expect(body.media).toBe("movie");
      expect(body.unstarted_only).toBe(false);
      expect(body.rewatch).toBe(false);
    },
  );
});

describe("a hand edit's side effects stay with the kind they were made in", () => {
  it("keeps a Watch it again row's rotation when Only series they haven't started is turned on in Picked for You", async () => {
    const collection = row({
      ...named("☕ {library_name} you've already seen"),
      rewatch: true,
      watched_pct: 1,
      max_seeds: 2,
      seed_window: 3,
    });
    renderEditor(collection);
    await switchTo("Picked for You");
    await userEvent.click(screen.getByRole("switch", { name: "Only series they have not started" }));
    await switchTo("Watch it again");

    const body = await savedBody();
    expect(body.seed_window).toBe(3);
    expect(body).toEqual(toInput(collection));
  });

  it("keeps a Watch it again row's rotation when a blend is chosen in Because you watched", async () => {
    // Choosing a blend stops taking turns, but Based on is Because you watched's own setting: the
    // rotation it resets there belongs to that switch, not to the row as loaded.
    const collection = row({ ...named(BYW_NAME), rewatch: true, watched_pct: 1, media: "show", max_seeds: 2, seed_window: 3 });
    renderEditor(collection);
    await switchTo("Because you watched");
    const blend = screen.getByLabelText("How many shows to blend");
    await userEvent.clear(blend);
    await userEvent.type(blend, "4");
    await userEvent.tab();
    await switchTo("Watch it again");

    expect(await savedBody()).toEqual(toInput(collection));
  });
});

describe("a pending rename never changes the kind on screen", () => {
  it("keeps the kind the switch chose while the Name box holds a name it can't take, and switches back from there", async () => {
    const collection = row({ ...named(BYW_NAME), max_seeds: 2 });
    const { onRename } = renderEditor(collection);
    await switchTo("Picked for You");
    const name = screen.getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Picks {{top_seed}");

    expect(kindRadio("Picked for You")).toBeChecked();
    expect(screen.getByText(/only works on a row that follows a watch/)).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

    await switchTo("Because you watched");
    expect(kindRadio("Because you watched")).toBeChecked();
    expect(screen.queryByText(/to match its new kind/i)).toBeNull();
    // The Name box exists only while a switch's rename is pending; back to the saved name, it is gone.
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(await savedBody()).toEqual(toInput(collection));
    expect(onRename).not.toHaveBeenCalled();
  });
});

describe("the on/off switch at the top", () => {
  const OFF_NOTE = "This row is off, so it isn't on Plex. These settings apply when you turn it on.";

  it("isn't undone by saving the page after switching the row off there", async () => {
    renderEditor(row());
    await userEvent.click(await screen.findByRole("switch", { name: /Enable Hidden Gems/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Turn it off" }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect((updateCollection.mock.calls[0]?.[1] as CollectionInput).enabled).toBe(false);

    await waitFor(() => expect(screen.getByText(/^Off\. The row is removed from Plex/)).toBeInTheDocument());
    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    await userEvent.click(kindRadio("Watch it again"));
    expect(within(await screen.findByRole("dialog")).getByText(OFF_NOTE)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));

    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    expect((updateCollection.mock.calls[1]?.[1] as CollectionInput).enabled).toBe(false);
  });

  it("isn't undone by saving the page after switching the row on there", async () => {
    renderEditor(row({ enabled: false }));
    await userEvent.click(await screen.findByRole("switch", { name: /Enable Hidden Gems/ }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));

    await waitFor(() => expect(screen.queryByText(/^Off\. The row is removed from Plex/)).toBeNull());
    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    await userEvent.click(kindRadio("Watch it again"));
    expect(within(await screen.findByRole("dialog")).queryByText(OFF_NOTE)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));

    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    expect((updateCollection.mock.calls[1]?.[1] as CollectionInput).enabled).toBe(true);
  });
});

describe("a pending rename keeps what the switch confirmed", () => {
  const SEASON_ROW = row({ ...named("{season_emoji} {season} picks"), seasons: ["halloween"] });

  /** Leaves Seasonal for Picked for You, confirming the given name in the dialog. */
  async function leaveSeasonalAs(newName: string) {
    await userEvent.click(kindRadio("Picked for You"));
    const dialog = await screen.findByRole("dialog");
    const box = within(dialog).getByLabelText("New name");
    await userEvent.clear(box);
    await userEvent.type(box, newName);
    return dialog;
  }

  it("says the season is the only reason a seasonal name must change on the way to Picked for You", async () => {
    renderEditor(SEASON_ROW);
    const dialog = await leaveSeasonalAs("Halloween all year");
    expect(within(dialog).getByText(/Only a seasonal row can fill/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/Its name follows one watch/)).toBeNull();
  });

  it("refuses {top_seed} on the way to Picked for You, in the dialog and in the Name box", async () => {
    renderEditor(SEASON_ROW);
    const dialog = await leaveSeasonalAs("Because you watched {{top_seed}");
    expect(within(dialog).getByRole("button", { name: "Change it" })).toBeDisabled();
    const box = within(dialog).getByLabelText("New name");
    await userEvent.clear(box);
    await userEvent.type(box, "Halloween all year");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const name = screen.getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Because you watched {{top_seed}");
    expect(kindRadio("Picked for You")).toBeChecked();
    expect(screen.getByText(/only works on a row that follows a watch/)).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

    await userEvent.clear(name);
    await userEvent.type(name, "Halloween forever");
    const body = await savedBody();
    expect(body.name_template).toBe("Halloween forever");
    expect(rowKindOf(body, CTX).kind).toBe("picked");
  });

  it("won't drop {top_seed} from a Because you watched name the switch confirmed", async () => {
    renderEditor(row({ ...named("Hidden Gems"), refresh_days: 7 }));
    await userEvent.click(kindRadio("Because you watched"));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("switch", { name: /Name it after their latest watch/i }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const name = screen.getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Hidden Gems again");
    expect(
      screen.getByText("Keep {top_seed} in the name: the change you confirmed names the row after their latest watch."),
    ).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

    // Kept, it saves the row on screen: Because you watched, rebuilt nightly as the editor says.
    await userEvent.clear(name);
    await userEvent.type(name, "Hidden Gems from {{top_seed}");
    expect(screen.getByText(/Changes every night/)).toBeInTheDocument();
    const body = await savedBody();
    expect(body.name_template).toBe("Hidden Gems from {top_seed}");
    expect(rowKindOf(body, CTX).kind).toBe("byw");
    expect(followsAWatch(body, CTX)).toBe(true);
  });
});

describe("the on/off switch and page Save never overlap", () => {
  /** Holds the next PATCH open until `release` is called. */
  function holdNextSave() {
    let release: () => void = () => {};
    updateCollection.mockImplementationOnce(
      (id: number, body: unknown) =>
        new Promise((resolve) => {
          release = () => resolve({ ...(body as object), id });
        }),
    );
    return () => release();
  }

  it("holds page Save and Rename on Plex… while the switch's change is being saved", async () => {
    renderEditor(row());
    expect(screen.getByRole("button", { name: "Rename on Plex…" })).toBeEnabled();

    const release = holdNextSave();
    await userEvent.click(await screen.findByRole("switch", { name: /Enable Hidden Gems/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Turn it off" }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Rename on Plex…" })).toBeDisabled();

    release();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Rename on Plex…" })).toBeEnabled();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    expect((updateCollection.mock.calls[1]?.[1] as CollectionInput).enabled).toBe(false);
  });

  it("can't be switched while the page is being saved", async () => {
    renderEditor(row());
    const release = holdNextSave();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("switch", { name: /Enable Hidden Gems/ })).toBeDisabled();

    release();
    await waitFor(() => expect(screen.getByRole("switch", { name: /Enable Hidden Gems/ })).toBeEnabled());
    expect(updateCollection).toHaveBeenCalledTimes(1);
  });
});

describe("a {top_seed} name on the way to Watch it again", () => {
  it("stays, since the engine names a Watch it again row after a watch too, and the dialog says it rebuilds nightly", async () => {
    const collection = row({ ...named(BYW_NAME), max_seeds: 2 });
    renderEditor(collection);
    await userEvent.click(kindRadio("Watch it again"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByLabelText("New name")).toBeNull();
    expect(within(dialog).getByText(NIGHTLY_LINE)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    const body = await savedBody();
    expect(body.name_template).toBe(BYW_NAME);
    expect(rowKindOf(body, CTX).kind).toBe("again");
    expect(followsAWatch(body, CTX)).toBe(true);
  });

  it("can be kept by a row leaving Seasonal, and can't be dropped from the Name box after", async () => {
    renderEditor(row({ ...named("{season} rewatch: {top_seed}"), seasons: ["halloween"], rewatch: true, watched_pct: 1 }));
    await userEvent.click(kindRadio("Watch it again"));
    const dialog = await screen.findByRole("dialog");
    const lines = () =>
      within(within(dialog).getByRole("list", { name: "What this changes" }))
        .getAllByRole("listitem")
        .map((line) => line.textContent);
    expect(lines()).not.toContain(NIGHTLY_LINE);
    const box = within(dialog).getByLabelText("New name");
    await userEvent.clear(box);
    await userEvent.type(box, "Rewatch: {{top_seed}");
    expect(lines()).toContain(NIGHTLY_LINE);
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const name = screen.getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Rewatch");
    expect(screen.getByText(/Keep \{top_seed\} in the name/)).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

    await userEvent.clear(name);
    await userEvent.type(name, "Rewatch again: {{top_seed}");
    const body = await savedBody();
    expect(body.name_template).toBe("Rewatch again: {top_seed}");
    expect(rowKindOf(body, CTX).kind).toBe("again");
    expect(followsAWatch(body, CTX)).toBe(true);
  });
});

describe("the on/off switch's Try again", () => {
  it("is held while the page is being saved", async () => {
    renderEditor(row({ description: "old" }));
    updateCollection.mockImplementationOnce(() => Promise.reject(new Error("boom")));
    await userEvent.click(await screen.findByRole("switch", { name: /Enable Hidden Gems/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Turn it off" }));
    const alert = (await screen.findByText(/This row is still on/)).closest("[role=alert]") as HTMLElement;
    const retry = within(alert).getByRole("button", { name: "Try again" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled());

    let release: () => void = () => {};
    updateCollection.mockImplementationOnce(
      (id: number, body: unknown) =>
        new Promise((resolve) => {
          release = () => resolve({ ...(body as object), id });
        }),
    );
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    expect(retry).toBeDisabled();
    await userEvent.click(retry);
    expect(updateCollection).toHaveBeenCalledTimes(2);
    release();
  });

  it("sends the row as it is now with only the switch changed, never the request that failed", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const at = (collection: Collection) => (
      <QueryClientProvider client={client}>
        <RowEnableToggle collection={collection} />
      </QueryClientProvider>
    );
    const { rerender } = render(at(row({ description: "old" })));
    updateCollection.mockImplementationOnce(() => Promise.reject(new Error("boom")));
    await userEvent.click(screen.getByRole("switch", { name: /Enable Hidden Gems/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Turn it off" }));
    await screen.findByText(/This row is still on/);

    // The row changed on the server since (a page Save, another tab); the list refetched it.
    const current = row({ description: "new", size: 25 });
    rerender(at(current));
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    expect(updateCollection.mock.calls[1]?.[1]).toEqual({ ...toInput(current), enabled: false });
  });
});

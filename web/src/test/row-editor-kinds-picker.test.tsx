import { renderEditor, catalogueData, save, kindRadio, buildRadio, savedBody, updateCollection, createCollection, settingsData } from "@/test/row-editor-kinds-support";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { toInput } from "@/lib/collections";
import { applyRowKind, describeKindChange, type RowKindChoice } from "@/lib/row-kinds";
import type { CollectionInput } from "@/lib/types";
import { BYW_NAME, CTX, named, row } from "@/test/row-kind-fixtures";
import { CATALOGUE } from "@/test/season-fixtures";

describe("the kind picker", () => {
  it("lists the personal kinds with what viewers see, the row's own kind checked", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    const group = screen.getByRole("radiogroup", { name: "What kind of row is this?" });
    const titles = [
      "Picked for You",
      "Because you watched",
      "Watch it again",
      "Your requests",
      "From your watchlist",
      "Seasonal",
    ];
    const radios = within(group).getAllByRole("radio");
    expect(radios).toHaveLength(titles.length);
    radios.forEach((radio, i) => expect(radio).toHaveAccessibleName(titles[i]));
    expect(kindRadio("Because you watched")).toBeChecked();
    expect(kindRadio("Because you watched")).toHaveAccessibleDescription(
      'More like one thing they watched recently. Named after it, like "Because you watched Dune".',
    );
  });

  it("disables Seasonal on the default row and says why", async () => {
    renderEditor(row({ slug: "picked", name: "✨ {library_name} Picked for You" }));
    expect(kindRadio("Seasonal")).toBeDisabled();
    expect(kindRadio("Seasonal")).toHaveAccessibleDescription(/The default row can't be seasonal/);
    expect(buildRadio("Shared")).toBeEnabled();
  });

  it("switches a NEW row with no dialog", async () => {
    renderEditor(null);
    await userEvent.type(screen.getByLabelText("Name"), "Again");
    await userEvent.click(kindRadio("Watch it again"));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(kindRadio("Watch it again")).toBeChecked();
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalled());
    const body = createCollection.mock.calls[0]?.[0] as CollectionInput;
    expect(body.rewatch).toBe(true);
    expect(body.seed_window).toBe(1);
  });

  it("turning it on follows every season, a month ahead", async () => {
    // Moved from row-seasons-field.test.tsx: "Follow the calendar" is the Seasonal kind now.
    renderEditor(null);
    await userEvent.type(screen.getByLabelText("Name"), "{{season} picks");
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    await userEvent.click(kindRadio("Seasonal"));
    await save();

    await waitFor(() => expect(createCollection).toHaveBeenCalled());
    const body = createCollection.mock.calls[0]?.[0] as CollectionInput;
    expect(body.seasons).toEqual(["valentines", "halloween", "christmas"]);
    expect(body.season_lead_days).toBe(30);
  });

  it("turning it on leaves the owner's own seasons unticked: they are opt-in, row by row (#137)", async () => {
    catalogueData.current = CATALOGUE;
    renderEditor(null);
    await userEvent.type(screen.getByLabelText("Name"), "{{season} picks");
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    await userEvent.click(kindRadio("Seasonal"));
    await save();

    await waitFor(() => expect(createCollection).toHaveBeenCalled());
    const body = createCollection.mock.calls[0]?.[0] as CollectionInput;
    expect(body.seasons).toEqual(["valentines", "halloween", "christmas"]);
  });

  it("renames a new {top_seed} row as it leaves Because you watched, or it would read straight back", async () => {
    renderEditor(null);
    await userEvent.type(screen.getByLabelText("Name"), "Because you watched {{top_seed}");
    expect(kindRadio("Because you watched")).toBeChecked();

    await userEvent.click(kindRadio("Picked for You"));

    expect(kindRadio("Picked for You")).toBeChecked();
    expect(screen.getByLabelText("Name")).toHaveValue("✨ {library_name} Picks");
  });

  it("switches a seasonal row's fill under How it's filled", async () => {
    const collection = row({ ...named("{season} picks"), seasons: ["halloween"] });
    renderEditor(collection);
    const fills = screen.getByRole("radiogroup", { name: "How it's filled" });

    await userEvent.click(within(fills).getByRole("radio", { name: "Watch it again" }));
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));

    expect(within(fills).getByRole("radio", { name: "Watch it again" })).toBeChecked();
    expect(kindRadio("Seasonal")).toBeChecked();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(updateCollection.mock.calls[0]?.[1]).toEqual(
      applyRowKind(toInput(collection), { kind: "seasonal", fill: "again" }, CTX),
    );
  });
});

describe("the confirm dialog on a saved row", () => {
  const choice: RowKindChoice = { kind: "popular", fill: "popular" };

  it("says what the switch will do, in describeKindChange's words", async () => {
    const collection = row({ request_tag: "family" });
    renderEditor(collection);
    await userEvent.click(buildRadio("Shared"));

    const dialog = await screen.findByRole("dialog");
    const change = describeKindChange(toInput(collection), choice, CTX);
    expect(within(dialog).getByRole("heading", { name: change.title })).toBeInTheDocument();
    const lines = within(within(dialog).getByRole("list", { name: "What this changes" })).getAllByRole("listitem");
    expect(lines.map((line) => line.textContent)).toEqual(change.lines);
    expect(within(dialog).getByText(change.plexNote)).toBeInTheDocument();
  });

  it("changes nothing on Cancel", async () => {
    const collection = row();
    renderEditor(collection);
    await userEvent.click(buildRadio("Shared"));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(kindRadio("Picked for You")).toBeChecked();
    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(updateCollection.mock.calls[0]?.[1]).toEqual(toInput(collection));
  });

  it("applies exactly applyRowKind once confirmed", async () => {
    const collection = row({ request_tag: "family", seed_window: 1 });
    renderEditor(collection);
    await userEvent.click(buildRadio("Shared"));
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));

    expect(kindRadio("Popular on this server")).toBeChecked();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(updateCollection.mock.calls[0]?.[1]).toEqual(applyRowKind(toInput(collection), choice, CTX));
  });

  it("saves a {top_seed} row's new name with its switch, and leaves the Plex title to the row's next run", async () => {
    const collection = row({ ...named(BYW_NAME), max_seeds: 3 });
    const { onRename } = renderEditor(collection);
    await userEvent.click(kindRadio("Picked for You"));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("New name")).toHaveValue("✨ {library_name} Picks");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    // Read as it will be once renamed, not snapped back by the old name.
    expect(kindRadio("Picked for You")).toBeChecked();
    expect(onRename).not.toHaveBeenCalled();
    await save();

    // The rename screen renders a {top_seed} title as "" with no picks, so it would rename nothing
    // (`collection_reconcile._renamed_titles`); the row's next delivery retitles it instead.
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(onRename).not.toHaveBeenCalled();
    const body = updateCollection.mock.calls[0]?.[1] as CollectionInput;
    expect(body).toEqual({
      ...applyRowKind(toInput(collection), { kind: "picked", fill: "picked" }, CTX),
      name: "✨ {library_name} Picks",
      name_template: "✨ {library_name} Picks",
      defer_rename: true,
    });
  });

  it("won't take a new name that still follows a watch", async () => {
    // Popular, not Watch it again: the engine names a Watch it again row after a watch too, but a
    // shared row has none to fill {top_seed} with (`rows._shared_row`).
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    await userEvent.click(buildRadio("Shared"));
    const dialog = await screen.findByRole("dialog");
    const name = within(dialog).getByLabelText("New name");
    await userEvent.clear(name);
    await userEvent.type(name, "Again {{top_seed}");

    expect(within(dialog).getByRole("button", { name: "Change it" })).toBeDisabled();
  });

  it("points the default row to Settings for its name instead of the rename screen", async () => {
    // Its name lives in Settings. A default row whose Settings name follows a watch can't leave
    // Because you watched at all (see the picker test below), so this is the other direction.
    const { onRename } = renderEditor(row({ slug: "picked", name: "✨ {library_name} Picked for You" }));
    await userEvent.click(kindRadio("Because you watched"));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByLabelText("New name")).toBeNull();
    expect(within(dialog).queryByRole("switch", { name: /Name it after their latest watch/i })).toBeNull();
    expect(within(dialog).getByRole("link", { name: /change it in Settings/i })).toHaveAttribute(
      "href",
      "/settings#defaults",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(onRename).not.toHaveBeenCalled();
  });

  it("offers an optional rename when a row becomes Because you watched", async () => {
    const collection = row();
    const { onRename } = renderEditor(collection);
    await userEvent.click(kindRadio("Because you watched"));
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).queryByLabelText("New name")).toBeNull();
    await userEvent.click(within(dialog).getByRole("switch", { name: /Name it after their latest watch/i }));
    expect(within(dialog).getByLabelText("New name")).toHaveValue(BYW_NAME);
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    const body = await savedBody();
    expect(body.name_template).toBe(BYW_NAME);
    expect(body.defer_rename).toBe(true);
    // Its new name follows a watch, which only a run can fill in.
    expect(onRename).not.toHaveBeenCalled();
  });
});

describe("a setting the kind hides but the engine still reads", () => {
  it("shows Take turns with a note and Reset, and Reset puts it back to 1", async () => {
    renderEditor(row({ ...named("✨ {library_name} Picks"), seed_window: 3 }));

    const field = screen.getByLabelText(/Take turns between their last/i);
    expect(field).toBeDisabled();
    expect(screen.getByText(/Picked for You rows don't take turns/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reset" }));

    expect(screen.queryByLabelText(/Take turns between their last/i)).toBeNull();
    await save();
    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect((updateCollection.mock.calls[0]?.[1] as CollectionInput).seed_window).toBe(1);
  });

  it("disables Take turns on a blend, says why, and still offers Reset for a rotation left on", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 3, seed_window: 3 }));

    expect(screen.getByLabelText(/Take turns between their last/i)).toBeDisabled();
    expect(screen.getByText(/Doesn't work with a blend of 3 or more/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reset" })).toBeInTheDocument();
  });
});

describe("a spin button that changes a number without focusing it (#160)", () => {
  // Firefox does this: the box shows the new number, and no blur ever follows to commit it.
  it("saves the Take turns number it shows", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2, seed_window: 1 }));
    fireEvent.change(screen.getByLabelText(/Take turns between their last/i), { target: { value: "3" } });
    expect((await savedBody()).seed_window).toBe(3);
  });

  it("saves the blend it shows, and chooses the blend", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    fireEvent.change(screen.getByLabelText("How many watches to blend"), { target: { value: "4" } });
    expect(screen.getByRole("radio", { name: /A blend of their last/ })).toBeChecked();
    expect((await savedBody()).max_seeds).toBe(4);
  });
});

describe("Because you watched: Based on", () => {
  it("offers a film and a show, the last watch, or a blend on a movies-and-TV row", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 3 }));
    const basedOn = screen.getByRole("radiogroup", { name: "Based on" });

    expect(within(basedOn).getByRole("radio", { name: "Their latest film and their latest show" })).not.toBeChecked();
    expect(within(basedOn).getByRole("radio", { name: "Only the last thing they watched" })).not.toBeChecked();
    expect(within(basedOn).getByRole("radio", { name: /A blend of their last/ })).toBeChecked();
    expect(within(basedOn).getByLabelText("How many watches to blend")).toHaveValue(3);
  });

  it("offers their latest show or a blend of shows on a TV-only row", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 1, media: "show" }));
    const basedOn = screen.getByRole("radiogroup", { name: "Based on" });

    expect(within(basedOn).getAllByRole("radio")).toHaveLength(2);
    expect(within(basedOn).getByRole("radio", { name: "Their latest show" })).toBeChecked();
    expect(within(basedOn).getByLabelText("How many shows to blend")).toBeInTheDocument();
  });

  it("writes the typed blend and stops taking turns", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2, seed_window: 2 }));
    const blend = screen.getByLabelText("How many watches to blend");
    await userEvent.clear(blend);
    await userEvent.type(blend, "5");
    await userEvent.tab();
    await save();

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls[0]?.[1] as CollectionInput;
    expect(body.max_seeds).toBe(5);
    expect(body.seed_window).toBe(1);
  });

  it("changes nothing when you only tab past the blend box", async () => {
    const collection = row({ ...named(BYW_NAME), max_seeds: 2 });
    renderEditor(collection);
    screen.getByLabelText("How many watches to blend").focus();
    await userEvent.tab();
    await save();

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(updateCollection.mock.calls[0]?.[1]).toEqual(toInput(collection));
  });

  it("won't blend a row whose name doesn't follow a watch, which would make it Picked for You", () => {
    renderEditor(row({ max_seeds: 2 }));
    expect(screen.getByRole("radio", { name: /A blend of their last/ })).toBeDisabled();
    expect(screen.getByText(/To blend more, switch the kind to Picked for You/)).toBeInTheDocument();
  });

  it("says it picks new titles every night only when it follows a watch", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    expect(screen.getByText(/Picks new titles every night/)).toBeInTheDocument();
  });

  it("keeps the name for someone new with the row's own settings and the cold-start choice in the server defaults", () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    const coldStart = document.querySelector('[data-setting="cold_start"]');
    expect(coldStart?.closest("[data-override-row]")).toBe(coldStart);
    expect(screen.getByText("Server defaults").parentElement?.parentElement).toContainElement(coldStart as HTMLElement);
    expect(document.querySelector('[data-setting="fallback_name"]')).not.toBeNull();
  });
});

describe("wording", () => {
  it("counts someone as new by the live history threshold, and links to where it's set", async () => {
    settingsData.current = { "recommendations.min_history": 12 };
    // The wording sits under the control, which a row shows once it overrides the default.
    renderEditor(row({ cold_start: "skip" }));

    expect(await screen.findByText(/Someone counts as new until they’ve watched 12 titles/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "change it in Settings" })).toHaveAttribute("href", "/settings#min-history");
  });

  it("says Rated by is shared with every row and with requests", () => {
    renderEditor(row({ pick_order: "rating" }));
    expect(screen.getByText(/Global setting; saves immediately/)).toBeInTheDocument();
  });

  it("hides a kind's heading when every setting under it moved to the server-defaults list", () => {
    renderEditor(row());
    const section = screen.getByRole("region", { name: "How picks are chosen" });
    // Its inheritable settings render in the defaults list, so only the heading is left in place.
    expect(section.querySelector("[data-setting]")).toBeNull();
    expect(section.className).toContain("[&:not(:has(h3+*))]:hidden");
  });

  it("groups a Watch it again row's fill-up settings under their own heading", () => {
    renderEditor(row({ rewatch: true, watched_pct: 1 }));
    const fillUp = screen.getByRole("region", { name: "When their finished titles run out" });
    expect(fillUp.querySelector('[data-setting="candidate_sources"]')).not.toBeNull();
    // The two dials that can follow the server sit in its list, not in this group.
    for (const key of ["max_seeds", "recency"]) {
      expect(fillUp.querySelector(`[data-setting="${key}"]`)).toBeNull();
      expect(document.querySelector(`[data-setting="${key}"][data-override-row]`)).not.toBeNull();
    }
  });
});

describe("requests", () => {
  it("drops the request tag when Overseerr files the requests", async () => {
    settingsData.current = { "requests.target": "overseerr", "requests.enabled": true };
    renderEditor(row());
    await waitFor(() => expect(screen.queryByLabelText(/Request tag/)).toBeNull());
  });

  it("keeps the request tag for Radarr and Sonarr", async () => {
    settingsData.current = { "requests.target": "arr", "requests.enabled": true };
    renderEditor(row());
    expect(await screen.findByLabelText(/Request tag/)).toBeInTheDocument();
  });

  it("has no Requests section on a Your requests row, which has nothing there to set", async () => {
    // The folded group read "None — shared rows never ask for missing titles" under a row that is
    // not shared. With nothing to configure, an empty section is only a place to be wrong.
    renderEditor(row({ requests_row: true }));
    await screen.findByText("Which requests show up");
    expect(screen.queryByRole("region", { name: "Requests" })).toBeNull();
  });

  it("says a Popular row never asks for anything", () => {
    renderEditor(row({ build: "shared" }));
    const group = screen.getByRole("region", { name: "Requests" });
    expect(within(group).getByText(/A shared row never asks for missing titles/)).toBeInTheDocument();
    expect(group.querySelector('[data-setting="requests"]')).toBeNull();
  });
});

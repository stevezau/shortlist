import { renderEditor, switchTo, save, kindRadio, buildRadio, savedBody, updateCollection, createCollection, settingsData } from "@/test/row-editor-kinds-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { blankInput, toInput } from "@/lib/collections";
import { applyRowKind, FILL_META, KIND_META, NIGHTLY_LINE, rowKindOf, ROW_KINDS } from "@/lib/row-kinds";
import { findRowTemplate } from "@/lib/row-templates";
import type { CollectionInput } from "@/lib/types";
import { BYW_NAME, CTX, FIXTURES, named, row } from "@/test/row-kind-fixtures";

describe("switching kind is reversible, and only the last switch counts", () => {
  it("drops the rename an earlier switch queued when a later one takes the row back", async () => {
    const collection = row({ ...named(BYW_NAME), max_seeds: 2 });
    const { onRename } = renderEditor(collection);

    await switchTo("Picked for You");
    expect(screen.getByText(/to match its new kind/i)).toBeInTheDocument();

    await userEvent.click(kindRadio("Because you watched"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByLabelText("New name")).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    expect(kindRadio("Because you watched")).toBeChecked();
    expect(screen.queryByText(/to match its new kind/i)).toBeNull();
    // The Name box exists only while a switch's rename is pending; back to the saved name, it is gone.
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(await savedBody()).toEqual(toInput(collection));
    expect(onRename).not.toHaveBeenCalled();
  });

  it("puts a saved row back exactly as it was loaded when it goes to Watch it again and back", async () => {
    const collection = row({ ...named("✨ {library_name} Picks"), max_seeds: 10, unstarted_only: true, watched_pct: 0 });
    renderEditor(collection);

    await switchTo("Watch it again");
    await switchTo("Picked for You");

    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    expect(await savedBody()).toEqual(toInput(collection));
  });

  it("counts only the last kind when arrowing through the picker on a new row", async () => {
    const template = findRowTemplate("more-tv");
    if (!template) throw new Error("the More TV to watch template is gone");
    renderEditor(null, template);
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());

    kindRadio("Picked for You").focus();
    // Down through the personal kinds to Seasonal.
    await userEvent.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}");
    expect(kindRadio("Seasonal")).toBeChecked();
    await save();

    await waitFor(() => expect(createCollection).toHaveBeenCalled());
    const body = createCollection.mock.calls[0]?.[0] as CollectionInput;
    expect(body.unstarted_only).toBe(true);
    expect(body.watched_pct).toBe(0);
    // Your requests cannot be seasonal, so Seasonal starts with Picked for You.
    expect(body).toEqual(
      applyRowKind({ ...blankInput(), ...template.values }, { kind: "seasonal", fill: "picked" }, CTX),
    );
  });

  it("keeps a new row's hand edit made in its own kind through a round trip", async () => {
    const template = findRowTemplate("more-tv");
    if (!template) throw new Error("the More TV to watch template is gone");
    renderEditor(null, template);
    await userEvent.click(screen.getByRole("switch", { name: "Only series they have not started" }));

    await userEvent.click(kindRadio("Watch it again"));
    await userEvent.click(kindRadio("Picked for You"));
    await save();

    await waitFor(() => expect(createCollection).toHaveBeenCalled());
    expect((createCollection.mock.calls[0]?.[0] as CollectionInput).unstarted_only).toBe(false);
  });

  it("puts back what a hand edit changed only in the kind switched to, and says so", async () => {
    // Picked for You has no Take turns, so turning it up on Because you watched is part of that
    // switch, not of the row: switching back undoes it.
    const collection = row(named("✨ {library_name} Picks"));
    renderEditor(collection);
    await switchTo("Because you watched");
    const turns = screen.getByLabelText(/Take turns between their last/i);
    await userEvent.clear(turns);
    await userEvent.type(turns, "5");
    await userEvent.tab();

    await userEvent.click(kindRadio("Picked for You"));
    const dialog = await screen.findByRole("dialog");
    const lines = within(within(dialog).getByRole("list", { name: "What this changes" }))
      .getAllByRole("listitem")
      .map((line) => line.textContent);
    expect(lines).toContain("Stops taking turns between their last 5 watches.");
    expect(lines).not.toContain("No other changes.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    expect(await savedBody()).toEqual(toInput(collection));
  });

  it("keeps seasons narrowed on screen when only the Seasonal fill changes", async () => {
    renderEditor(row(named("✨ {library_name} Picks")));
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    await switchTo("Seasonal");
    await userEvent.click(screen.getByRole("checkbox", { name: /Valentine/ }));

    const fills = screen.getByRole("radiogroup", { name: "How it's filled" });
    await userEvent.click(within(fills).getByRole("radio", { name: "Watch it again" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));

    const body = await savedBody();
    expect(body.seasons).toEqual(["halloween", "christmas"]);
    expect(body.rewatch).toBe(true);
  });

  it("enters Seasonal with the kind on screen as its fill", async () => {
    renderEditor(row(named("✨ {library_name} Picks")));
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    await switchTo("Watch it again");
    await userEvent.click(kindRadio("Seasonal"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Change this row to Seasonal (Watch it again)?" })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    const fills = screen.getByRole("radiogroup", { name: "How it's filled" });
    expect(within(fills).getByRole("radio", { name: "Watch it again" })).toBeChecked();
  });

  it("keeps the name typed on a new row, and gives it back when the switch that replaced it is undone", async () => {
    renderEditor(null);
    await userEvent.type(screen.getByLabelText("Name"), "{{season_emoji} {{season} picks");
    await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    await userEvent.click(kindRadio("Seasonal"));

    await userEvent.click(kindRadio("Picked for You"));
    // The API refuses {season} on a row that follows no season.
    expect(screen.getByLabelText("Name")).toHaveValue("✨ {library_name} Picks");

    await userEvent.click(kindRadio("Seasonal"));
    expect(screen.getByLabelText("Name")).toHaveValue("{season_emoji} {season} picks");
  });

  it.each(FIXTURES)("%s: every other kind and back saves the row exactly as loaded", async (_, collection, ctx) => {
    const { onRename } = renderEditor(collection);
    await screen.findByRole("radiogroup", { name: "What kind of row is this?" });
    if (!ctx.isDefault) await waitFor(() => expect(kindRadio("Seasonal")).toBeEnabled());
    const ownKind = rowKindOf(toInput(collection), ctx);
    const own = KIND_META[ownKind.kind].title;
    const ownFill = FILL_META[ownKind.fill].title;

    for (const kind of ROW_KINDS.map((k) => KIND_META[k].title)) {
      const available = within(screen.getByRole("radiogroup", { name: "What kind of row is this?" })).queryByRole("radio", { name: kind });
      if (kind === own || available?.hasAttribute("disabled") || (kind === "Popular on this server" && buildRadio("Shared").hasAttribute("disabled"))) continue;
      await switchTo(kind);
      await switchTo(own);
      expect(kindRadio(own), `back from ${kind}`).toBeChecked();
      // Seasonal keeps the kind on screen as its fill; the row's own fill is then picked under it.
      if (ownKind.kind === "seasonal") {
        const mode = buildRadio(ownKind.fill === "popular" ? "Shared" : "Per person");
        if (!(mode as HTMLInputElement).checked) {
          await userEvent.click(mode);
          await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
          await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        }
        if (ownKind.fill === "popular") continue;
        const fill = within(screen.getByRole("radiogroup", { name: "How it's filled" })).getByRole("radio", {
          name: ownFill,
        });
        if (!(fill as HTMLInputElement).checked) {
          await userEvent.click(fill);
          await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
          await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        }
      }
    }

    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    expect(await savedBody()).toEqual(toInput(collection));
    expect(onRename).not.toHaveBeenCalled();
  }, 30_000);
});

describe("the default row named after a watch in Settings", () => {
  it("disables every kind it can't become from here, and links to its name in Settings", async () => {
    settingsData.current = { "row.name_template": BYW_NAME };
    renderEditor(row({ slug: "picked", name: BYW_NAME }));
    await waitFor(() => expect(kindRadio("Picked for You")).toBeDisabled());

    // Your requests and From your watchlist have no watch to fill a {top_seed} name with either.
    for (const kind of ["Picked for You", "Your requests", "From your watchlist"]) {
      expect(kindRadio(kind), kind).toBeDisabled();
      expect(kindRadio(kind), kind).toHaveAccessibleDescription(
        /This row's name \(set in Settings\) follows one watch\. Change it in Settings first\./,
      );
    }
    expect(kindRadio("Watch it again")).toBeEnabled();
    expect(kindRadio("Because you watched")).toBeChecked();
    const links = within(screen.getByRole("radiogroup", { name: "What kind of row is this?" })).getAllByRole("link");
    expect(links).toHaveLength(3);
    for (const link of links) expect(link).toHaveAttribute("href", "/settings#defaults");
  });

  it("can become Watch it again, which the engine names after a watch too, keeping its Settings name", async () => {
    settingsData.current = { "row.name_template": BYW_NAME };
    const { onRename } = renderEditor(row({ slug: "picked", name: BYW_NAME }));
    await waitFor(() => expect(kindRadio("Picked for You")).toBeDisabled());
    await userEvent.click(kindRadio("Watch it again"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("link", { name: /change it in Settings/i })).toBeNull();
    expect(within(dialog).getByText(NIGHTLY_LINE)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    expect(kindRadio("Watch it again")).toBeChecked();
    const body = await savedBody();
    expect(body.rewatch).toBe(true);
    expect(body.name_template).toBe("");
    expect(onRename).not.toHaveBeenCalled();
  });
});

describe("a seasonal row whose name uses the season", () => {
  it("won't leave Seasonal without a new name, and hands that name to the rename screen", async () => {
    const collection = row({ ...named("{season_emoji} {season} picks"), seasons: ["halloween"] });
    const { onRename } = renderEditor(collection);
    await userEvent.click(kindRadio("Picked for You"));

    const dialog = await screen.findByRole("dialog");
    const name = within(dialog).getByLabelText("New name");
    expect(name).toHaveValue("✨ {library_name} Picks");
    expect(within(dialog).getByText(/only a seasonal row can fill/i)).toBeInTheDocument();

    await userEvent.clear(name);
    await userEvent.type(name, "{{season} picks");
    expect(within(dialog).getByRole("alert")).toHaveTextContent("only works on a seasonal row");
    expect(within(dialog).getByRole("button", { name: "Change it" })).toBeDisabled();

    await userEvent.clear(name);
    await userEvent.type(name, "Halloween all year");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    // One PATCH carries both: the API refuses the season name on a row with no seasons, so saving the
    // settings first under the old name could never succeed.
    const body = await savedBody();
    expect(body.seasons).toEqual([]);
    expect(body.name).toBe("Halloween all year");
    expect(body.name_template).toBe("Halloween all year");
    expect(body.defer_rename).toBe(true);
    await waitFor(() =>
      expect(onRename).toHaveBeenCalledWith("Halloween all year", { oldTemplate: "{season_emoji} {season} picks" }),
    );
  });

  it("lets a name with {top_seed} and the season keep {top_seed} on the way to Because you watched", async () => {
    const collection = row({
      ...named("🎯 {season}: because you watched {top_seed}"),
      seasons: ["christmas"],
      max_seeds: 2,
    });
    const { onRename } = renderEditor(collection);
    await userEvent.click(kindRadio("Because you watched"));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("New name")).toHaveValue(BYW_NAME);
    expect(within(dialog).getByRole("button", { name: "Change it" })).toBeEnabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    const body = await savedBody();
    expect(body.name_template).toBe(BYW_NAME);
    expect(body.seasons).toEqual([]);
    expect(body.defer_rename).toBe(true);
    // Both names follow a watch: the next run retitles it, the rename screen can't.
    expect(onRename).not.toHaveBeenCalled();
  });
});

describe("saving a kind switch that renames the row", () => {
  it("saves the name with the switch and applies it when the row is rebuilt, if the switch changes the build", async () => {
    // A build flip deletes the old build's collections at save (`plan_row_changes`), so there is
    // nothing left on Plex to rename: no rename screen, and no deferred rename.
    const collection = row({ ...named(BYW_NAME), max_seeds: 2 });
    const { onClose, onRename } = renderEditor(collection);
    await userEvent.click(buildRadio("Shared"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("The new name is used when the row is rebuilt.")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    const body = await savedBody();
    expect(body.build).toBe("shared");
    expect(body.name).toBe("👥 Popular {library_name} on this server");
    expect(body.name_template).toBe("👥 Popular {library_name} on this server");
    expect(body.defer_rename).toBe(false);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onRename).not.toHaveBeenCalled();
  });

  it("says the rename screen renames it on Plex when neither name follows a watch", async () => {
    renderEditor(row({ ...named("{season} picks"), seasons: ["christmas"] }));
    await userEvent.click(kindRadio("Picked for You"));
    expect(
      within(await screen.findByRole("dialog")).getByText(
        "Saving opens the rename screen with this name, which renames the row on Plex for everyone who has it.",
      ),
    ).toBeInTheDocument();
  });

  it("says a name that follows a watch reaches Plex at the next run, before and after saving", async () => {
    renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    await userEvent.click(kindRadio("Picked for You"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("The new name appears on Plex the next time the row runs.")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    expect(screen.getByText(/The new name appears on Plex the next time the row runs\./)).toBeInTheDocument();
  });

  it("says a switched-off row takes its new name when it's turned back on and runs", async () => {
    const { onRename } = renderEditor(row({ ...named(BYW_NAME), max_seeds: 2, enabled: false }));
    await userEvent.click(kindRadio("Picked for You"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("The new name appears on Plex when you turn it back on and it runs.")).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "This row is off, so it isn't on Plex. These settings apply when you turn it on.",
      ),
    ).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));

    expect((await savedBody()).defer_rename).toBe(true);
    expect(onRename).not.toHaveBeenCalled();
  });

  it("stays put with the rename still pending when the save is refused, and takes a fixed name from the Name box", async () => {
    const collection = row({ ...named("{season} picks"), seasons: ["christmas"] });
    const { onClose, onRename } = renderEditor(collection);
    await switchTo("Picked for You");
    updateCollection.mockRejectedValueOnce(new ApiError(422, "That name is already used by another row."));

    await save();
    expect(await screen.findByText("That name is already used by another row.")).toHaveAttribute("role", "alert");
    expect(onClose).not.toHaveBeenCalled();
    expect(onRename).not.toHaveBeenCalled();
    const name = screen.getByLabelText("Name");
    expect(name).toHaveValue("✨ {library_name} Picks");

    await userEvent.clear(name);
    await userEvent.type(name, "Christmas all year");
    await save();
    await waitFor(() =>
      expect(onRename).toHaveBeenCalledWith("Christmas all year", { oldTemplate: "{season} picks" }),
    );
    expect(updateCollection).toHaveBeenCalledTimes(2);
    expect((updateCollection.mock.calls[1]?.[1] as CollectionInput).name_template).toBe("Christmas all year");
  });

  it("checks a pending rename typed in the Name box the way the dialog does", async () => {
    renderEditor(row({ ...named("{season} picks"), seasons: ["christmas"] }));
    await switchTo("Picked for You");
    const name = screen.getByLabelText("Name");

    await userEvent.clear(name);
    await userEvent.type(name, "{{season} forever");
    expect(screen.getByText("A name with {season} only works on a seasonal row.")).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Rename on Plex…" })).toBeDisabled();
  });
});

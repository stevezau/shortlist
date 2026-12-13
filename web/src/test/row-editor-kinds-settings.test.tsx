import { renderEditor, switchTo, catalogueData, seasonCalls, renderedSettings, save, kindRadio, buildRadio, savedBody, updateCollection, createCollection, settingsData } from "@/test/row-editor-kinds-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { blankInput, toInput } from "@/lib/collections";
import { applyRowKind, hiddenButRead, visibleSettings } from "@/lib/row-kinds";
import { findRowTemplate, ROW_TEMPLATES } from "@/lib/row-templates";
import type { Collection } from "@/lib/types";
import { BYW_NAME, CTX, FIXTURES, named, row } from "@/test/row-kind-fixtures";
import { CATALOGUE, THANKSGIVING, THANKSGIVING_US } from "@/test/season-fixtures";

describe("pending ready-made season saves", () => {
  async function beginAdd(collection: Collection | null = null, beforeAdd?: () => Promise<void>) {
    let finish!: (season: typeof THANKSGIVING) => void;
    let fail!: (error: Error) => void;
    seasonCalls.presets = [THANKSGIVING_US];
    seasonCalls.create.mockReturnValue(new Promise<typeof THANKSGIVING>((resolve, reject) => {
      finish = resolve;
      fail = reject;
    }));
    const callbacks = renderEditor(collection, collection ? null : findRowTemplate("seasonal")!);
    await beforeAdd?.();
    await userEvent.click(await screen.findByRole("button", { name: "Add Thanksgiving (US)" }));
    expect(seasonCalls.create).toHaveBeenCalledWith({
      name: "Thanksgiving", emoji: "🦃", preset: "thanksgiving_us",
      rule: { kind: "nth", month: 11, day: 1, nth: 4, weekday: 3, offset: 0 },
      lead_days: 14, after_days: 0, tags: [{ id: 4543, name: "thanksgiving" }],
      genre: null, excluded_genres: [], collections: [], picks: [],
    });
    const completeCreate = () => {
      catalogueData.current = CATALOGUE;
      seasonCalls.presets = [];
      finish(THANKSGIVING);
    };
    return {
      ...callbacks, completeCreate,
      fail: async () => {
        fail(new ApiError(503, "Season service unavailable."));
        await screen.findByText(/Season service unavailable/);
      },
      finish: async () => {
        completeCreate();
        await waitFor(() => expect(document.querySelector('li[data-season="thanksgiving"] input')).toBeChecked());
      },
    };
  }

  it("waits for a pending preset Add before saving the row with its new season", async () => {
    const pending = await beginAdd();
    await save();
    const bodySentTooEarly = createCollection.mock.calls[0]?.[0];
    const closedTooEarly = pending.onClose.mock.calls.length;
    await pending.finish();

    expect(bodySentTooEarly).toBeUndefined();
    expect(closedTooEarly).toBe(0);
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalledWith(expect.objectContaining({
      seasons: ["valentines", "halloween", "thanksgiving", "christmas"],
    })));
  });

  it("waits for a pending preset Add before leaving a new row", async () => {
    const pending = await beginAdd();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    const closedTooEarly = pending.onClose.mock.calls.length;
    await pending.finish();

    expect(closedTooEarly).toBe(0);
    expect(createCollection).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(pending.onClose).toHaveBeenCalledOnce();
  });

  it("keeps a saved row's draft intact while a preset Add is pending", async () => {
    const pending = await beginAdd(
      row({ ...named("{season} picks"), build: "shared", seasons: ["christmas"] }),
      () => userEvent.type(screen.getByLabelText("Description"), "Unfinished draft"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    const descriptionAfterDiscard = (screen.getByLabelText("Description") as HTMLTextAreaElement).value;
    await pending.finish();

    expect(descriptionAfterDiscard).toBe("Unfinished draft");
    expect(updateCollection).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Description")).toHaveValue("");
  });

  it("keeps row saving blocked until the added season's catalogue refetch finishes", async () => {
    const pending = await beginAdd();
    let finishRefresh!: (seasons: unknown[]) => void;
    catalogueData.load = vi.fn(() => new Promise<unknown[]>((resolve) => { finishRefresh = resolve; }));
    pending.completeCreate();
    await waitFor(() => expect(catalogueData.load).toHaveBeenCalledWith());
    await save();
    const bodySentTooEarly = createCollection.mock.calls[0]?.[0];
    finishRefresh(CATALOGUE);
    await waitFor(() => expect(document.querySelector('li[data-season="thanksgiving"] input')).toBeChecked());

    expect(bodySentTooEarly).toBeUndefined();
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalledWith(expect.objectContaining({
      seasons: ["valentines", "halloween", "thanksgiving", "christmas"],
    })));
  });

  it("lets a failed preset Add unlock row editing and save without the failed season", async () => {
    const pending = await beginAdd();
    await pending.fail();
    expect(screen.getByRole("button", { name: "Add row" })).toBeEnabled();
    await userEvent.type(screen.getByLabelText("Description"), "Still editable");
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalledWith(expect.objectContaining({
      description: "Still editable", seasons: ["valentines", "halloween", "christmas"],
    })));
  });

  it("keeps the row's kind and sharing mode intact while a preset Add is pending", async () => {
    const pending = await beginAdd();
    await userEvent.click(kindRadio("Popular on this server"));
    const seasonalBeforeComplete = (kindRadio("Seasonal") as HTMLInputElement).checked;
    await userEvent.click(buildRadio("Per person"));
    const sharedBeforeComplete = (buildRadio("Shared") as HTMLInputElement).checked;
    await pending.finish();

    expect(seasonalBeforeComplete).toBe(true);
    expect(sharedBeforeComplete).toBe(true);
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalledWith(expect.objectContaining({
      build: "shared", seasons: ["valentines", "halloween", "thanksgiving", "christmas"],
    })));
  });
});

describe("explicit Per person / Shared choice", () => {
  it.each(ROW_TEMPLATES)("$title exposes its mode before any section is opened", (template) => {
    renderEditor(null, template);
    document.querySelectorAll<HTMLDetailsElement>("details").forEach((group) => { group.open = false; });

    expect(buildRadio("Per person")).toBeVisible();
    expect(buildRadio("Shared")).toBeVisible();
    expect(buildRadio(template.values.build === "shared" ? "Shared" : "Per person")).toBeChecked();
  });

  it("a new seasonal row switches to shared without losing its season or other choices", async () => {
    const template = findRowTemplate("seasonal")!;
    renderEditor(null, { ...template, values: {
      ...template.values, build: "per_person", seasons: ["halloween"], season_lead_days: 17,
      season_after_days: 4, library_keys: ["1"], audience: "subset", audience_user_ids: [7],
    } });
    await userEvent.click(buildRadio("Shared"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(kindRadio("Seasonal")).toBeChecked();
    expect(buildRadio("Shared")).toBeChecked();
    await save();
    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]?.[0]).toMatchObject({
      build: "shared", seasons: ["halloween"], season_lead_days: 17,
      season_after_days: 4, library_keys: ["1"], audience: "subset", audience_user_ids: [7],
    });
  });

  it.each(["because-you-watched", "seen-it-already", "your-requests"])(
    "%s returns to its personal settings after trying Shared", async (id) => {
      const template = findRowTemplate(id)!;
      renderEditor(null, template);
      await userEvent.click(buildRadio("Shared"));
      await userEvent.click(buildRadio("Per person"));
      await save();
      await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
      expect(createCollection.mock.calls[0]?.[0]).toMatchObject(template.values);
    },
  );

  it("a saved row stays unchanged when Shared is cancelled", async () => {
    const collection = row({ rewatch: true, request_tag: "family" });
    renderEditor(collection);
    await userEvent.click(buildRadio("Shared"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Saving removes each person's row/)).toBeInTheDocument();
    expect(updateCollection).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(buildRadio("Per person")).toBeChecked();
    expect(await savedBody()).toEqual(toInput(collection));
  });

  it("saved Shared confirms the name change and submits through the existing save", async () => {
    const { onRename } = renderEditor(row({ ...named(BYW_NAME), max_seeds: 2 }));
    await userEvent.click(buildRadio("Shared"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("New name")).toHaveValue("👥 Popular {library_name} on this server");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    expect(updateCollection).not.toHaveBeenCalled();
    expect(await savedBody()).toMatchObject({ build: "shared", defer_rename: false });
    expect(onRename).not.toHaveBeenCalled();
  });

  it("an existing shared seasonal row can become personal and keep its seasons", async () => {
    renderEditor(row({ ...named("{season} picks"), build: "shared", seasons: ["christmas"] }));
    await userEvent.click(buildRadio("Per person"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
    expect(await savedBody()).toMatchObject({ build: "per_person", seasons: ["christmas"] });
  });

  it("cannot bypass the default row's watch-based name restriction", async () => {
    settingsData.current = { "row.name_template": BYW_NAME };
    renderEditor(row({ slug: "picked", name: "" }));
    await waitFor(() => expect(buildRadio("Shared")).toBeDisabled());
    expect(buildRadio("Shared")).toHaveAccessibleDescription(/Change it in Settings first/);
    expect(screen.getAllByRole("link", { name: "Settings › Row defaults" }).length).toBeGreaterThan(0);
  });

  it("Discard forgets an unsaved personal fill when reopening the saved shared draft", async () => {
    renderEditor(row({ build: "shared" }));
    await switchTo("Watch it again");
    await switchTo("Popular on this server");
    await userEvent.type(screen.getByLabelText("Description"), "Draft description");
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(updateCollection).not.toHaveBeenCalled();
    await userEvent.click(buildRadio("Per person"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
    expect(await savedBody()).toMatchObject({ build: "per_person", rewatch: false, description: "" });
  });
});

describe("opening a row never changes it", () => {
  it.each(FIXTURES)("%s: no unsaved changes, and Save sends the row exactly as it was", async (_, collection) => {
    renderEditor(collection);
    await screen.findByRole("radiogroup", { name: "What kind of row is this?" });
    if (collection.seasons.length > 0) await screen.findAllByRole("checkbox");

    expect(screen.queryByText(/unsaved changes/i)).toBeNull();
    await save();

    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    const [id, body] = updateCollection.mock.calls[0] ?? [];
    expect(id).toBe(collection.id);
    expect(body).toEqual(toInput(collection));
  });
});

describe("each kind shows exactly its settings", () => {
  it.each(FIXTURES)("%s", async (_, collection, ctx) => {
    renderEditor(collection);
    await screen.findByRole("radiogroup", { name: "What kind of row is this?" });

    const input = toInput(collection);
    const expected = new Set([...visibleSettings(input, ctx), ...hiddenButRead(input, ctx)]);
    expect(renderedSettings()).toEqual([...expected].sort());
  });

  it("keeps matching after a switch, with the settings of the new kind", async () => {
    renderEditor(null);
    await userEvent.click(buildRadio("Shared"));

    const after = applyRowKind(blankInput(), { kind: "popular", fill: "popular" }, CTX);
    expect(renderedSettings()).toEqual([...visibleSettings(after, CTX)].filter((key) => key !== "enabled").sort());
  });
});

import { user, renderEditor, row, updateCollection, settingsData, settingsPending, startRun, scheduleData, privacyData, effectivenessData } from "@/test/row-editor-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { overrideName } from "@/test/override-name";
import { toInput } from "@/lib/collections";
import type { Collection } from "@/lib/types";

describe("RowEditor — acting on the row you're editing", () => {
  beforeEach(() => {
    settingsData.current = {};
    startRun.mockClear();
  });

  it("rebuilds this row and shows its run history, without a trip to another page", async () => {
    // Both actions existed already — Run behind a dialog on the Runs page that made you re-pick the
    // row you were editing, Runs only on the Rows CARD, which this page replaced. Neither was
    // reachable from the editor at all.
    renderEditor(row());

    expect(await screen.findByRole("link", { name: /Runs/ })).toHaveAttribute(
      "href",
      "/runs?row=hidden-gems",
    );

    await userEvent.click(
      screen.getByRole("button", { name: /Run Hidden Gems now/i }),
    );
    expect(startRun).toHaveBeenCalledWith({ collection_ids: [1] });
  });

  it("turns the row off from here, instead of sending you to the Rows page for it", async () => {
    // The editor's own copy used to say "use the toggle on the Rows page" — a page change to do the
    // one reversible thing to the row you already have open.
    renderEditor(row());

    const toggle = await screen.findByRole("switch", {
      name: /Enable Hidden Gems/i,
    });
    await userEvent.click(toggle);

    // Turning OFF confirms first: the consequence is invisible and deferred until the next run.
    expect(
      await screen.findByRole("heading", { name: /Turn off/i }),
    ).toBeInTheDocument();
  });

  it("points at removing and deleting rather than leaving them below the fold", async () => {
    // They stay fenced off at the bottom — they reach into other people's Plex and Discard does not
    // undo them — but fenced off had become invisible: nothing on the first screen said they exist.
    // The jump list, on the first screen, names the Danger zone.
    renderEditor(row());

    const nav = screen.getByRole("navigation", { name: "Row settings sections" });
    expect(within(nav).getByRole("link", { name: "Danger zone" })).toHaveAttribute("href", "#danger-zone");
  });

  it("warns that Run rebuilds the SAVED row once the form has been edited", async () => {
    // Run is scoped to the stored row, so pressing it mid-edit silently rebuilds without your
    // changes — and nothing on the button says so.
    renderEditor(row());

    await screen.findByRole("button", { name: /Run Hidden Gems now/i });
    expect(screen.queryByText(/Run now uses the saved row/i)).toBeNull();

    // The "watch it again" switch this used to flip is now a kind; switching to it is the same edit.
    await userEvent.click(screen.getByRole("radio", { name: "Watch it again" }));
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));

    expect(await screen.findByText(/Run now uses the saved row/i)).toBeInTheDocument();
  });
});

describe("RowEditor — Live on Plex and the save bar", () => {
  beforeEach(() => {
    settingsData.current = {};
    updateCollection.mockClear();
  });

  it("puts the on/off switch in Live on Plex, and it still writes straight away", async () => {
    renderEditor(row());
    const live = screen.getByRole("region", { name: "Live on Plex" });
    expect(within(live).getByText("Applies immediately")).toBeInTheDocument();

    await userEvent.click(within(live).getByRole("switch", { name: /Enable Hidden Gems/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Turn it off" }));

    // No Save pressed: the switch PATCHes the whole saved row with only `enabled` flipped.
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(updateCollection).toHaveBeenCalledWith(1, { ...toInput(row()), enabled: false });
  });

  it("holds a draft edit in the save bar, naming the change, until Save sends it", async () => {
    renderEditor(row());
    const bar = screen.getByRole("region", { name: "Unsaved changes" });
    expect(within(bar).queryByText(/unsaved change/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Shuffled" }));

    expect(within(bar).getByText("1 unsaved change")).toBeInTheDocument();
    expect(bar).toHaveTextContent("Order: Best match → Shuffled");
    expect(updateCollection).not.toHaveBeenCalled();

    await userEvent.click(within(bar).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(updateCollection).toHaveBeenCalledWith(1, { ...toInput(row()), pick_order: "shuffle" });
  });

  it("names an AI instructions change in the save bar and sends it on Save", async () => {
    renderEditor(row({ candidate_sources: ["llm_web"] }));
    const bar = screen.getByRole("region", { name: "Unsaved changes" });

    await userEvent.click(screen.getByRole("button", { name: "Add to the default" }));
    expect(bar).toHaveTextContent("AI instructions: Use the default → Add to the default");
    await userEvent.type(screen.getByRole("textbox", { name: "Also tell the AI" }), "No sequels.");

    await userEvent.click(within(bar).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
    expect(updateCollection).toHaveBeenCalledWith(1, {
      ...toInput(row({ candidate_sources: ["llm_web"] })),
      ai_instructions: { mode: "add", text: "No sequels." },
    });
  });

  it("counts no change after adding instructions and switching back to the default, and keeps the text", async () => {
    renderEditor(row({ candidate_sources: ["llm_web"] }));
    const bar = screen.getByRole("region", { name: "Unsaved changes" });

    await userEvent.click(screen.getByRole("button", { name: "Add to the default" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Also tell the AI" }), "x");
    expect(within(bar).getByText("1 unsaved change")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Use the default" }));
    expect(within(bar).queryByText(/unsaved change/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Add to the default" }));
    expect(screen.getByRole("textbox", { name: "Also tell the AI" })).toHaveValue("x");
  });

  it("counts no change after switching a row's instructions to Write your own and back", async () => {
    renderEditor(row({ candidate_sources: ["llm_web"], ai_instructions: { mode: "add", text: "No sequels." } }));
    const bar = screen.getByRole("region", { name: "Unsaved changes" });

    await userEvent.click(screen.getByRole("button", { name: "Write your own" }));
    expect(within(bar).getByText("1 unsaved change")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add to the default" }));
    expect(within(bar).queryByText(/unsaved change/)).toBeNull();
  });

  it("throws the draft away on Discard without saving anything", async () => {
    renderEditor(row());
    const bar = screen.getByRole("region", { name: "Unsaved changes" });
    await userEvent.type(screen.getByLabelText("Description"), "Picked nightly");
    expect(within(bar).getByText("1 unsaved change")).toBeInTheDocument();

    await userEvent.click(within(bar).getByRole("button", { name: "Discard" }));

    expect(screen.getByLabelText("Description")).toHaveValue("");
    expect(within(bar).queryByText(/unsaved change/)).toBeNull();
    expect(updateCollection).not.toHaveBeenCalled();
  });

  it("keeps the name read-only, changed only through Rename on Plex", async () => {
    renderEditor(row());
    const looks = screen.getByRole("region", { name: "Name & look" });
    expect(within(looks).queryByRole("textbox", { name: "Name" })).toBeNull();
    expect(within(looks).getByText("Changed with Rename on Plex")).toBeInTheDocument();
    expect(
      within(screen.getByRole("region", { name: "Live on Plex" })).getByRole("button", { name: "Rename on Plex…" }),
    ).toBeEnabled();
  });

  it("sums up the row's record in one line, judging nothing before its picks have had their time", async () => {
    effectivenessData.current = {
      delivered: 60,
      watched: 0,
      finished: 0,
      first_delivered_at: "2026-09-20T02:30:00Z",
      last_delivered_at: "2026-09-28T02:30:00Z",
      matured: null,
      matured_days: 30,
      per_library: [],
      runs: 3,
    };
    try {
      renderEditor(row());
      const live = screen.getByRole("region", { name: "Live on Plex" });
      expect(await within(live).findByText("60")).toBeInTheDocument();
      expect(live).toHaveTextContent("60 picks");
      expect(live).toHaveTextContent(
        /Last built .+, 60 picks, 0 watched so far, too early to judge \(picks count after 30 days\)\./,
      );
      expect(within(live).getByRole("link", { name: "See runs →" })).toHaveAttribute("href", "/runs?row=hidden-gems");
    } finally {
      effectivenessData.current = null;
    }
  });

  it("says how many movies and shows a shared row's one copy holds", async () => {
    effectivenessData.current = {
      delivered: 0,
      watched: 4,
      finished: 1,
      first_delivered_at: "2026-09-20T02:30:00Z",
      last_delivered_at: "2026-09-28T02:30:00Z",
      matured: null,
      matured_days: 30,
      shared_titles: { movie: 40, show: 40 },
      per_library: [],
      runs: 3,
    };
    try {
      renderEditor(row({ build: "shared", placement: "both" }));
      const live = screen.getByRole("region", { name: "Live on Plex" });
      expect(await within(live).findByText(/40 movies · 40 shows, one shared row/)).toBeInTheDocument();
    } finally {
      effectivenessData.current = null;
    }
  });

  it("says how many titles a single-library shared row holds", async () => {
    effectivenessData.current = {
      delivered: 0,
      watched: 4,
      finished: 1,
      first_delivered_at: "2026-09-20T02:30:00Z",
      last_delivered_at: "2026-09-28T02:30:00Z",
      matured: null,
      matured_days: 30,
      shared_titles: { movie: 40 },
      per_library: [],
      runs: 3,
    };
    try {
      renderEditor(row({ build: "shared", placement: "both" }));
      const live = screen.getByRole("region", { name: "Live on Plex" });
      expect(await within(live).findByText(/40 titles, one shared row/)).toBeInTheDocument();
    } finally {
      effectivenessData.current = null;
    }
  });

  it("does not claim a shared row delivered zero titles", async () => {
    effectivenessData.current = {
      delivered: 0,
      watched: 4,
      finished: 1,
      first_delivered_at: "2026-09-20T02:30:00Z",
      last_delivered_at: "2026-09-28T02:30:00Z",
      matured: null,
      matured_days: 30,
      per_library: [],
      runs: 3,
    };
    try {
      renderEditor(row({ build: "shared", placement: "both" }));
      const live = screen.getByRole("region", { name: "Live on Plex" });
      expect(await within(live).findByText(/One shared row/)).toBeInTheDocument();
      expect(live).not.toHaveTextContent("0 picks");
    } finally {
      effectivenessData.current = null;
    }
  });

  it("says when it next runs, from the scheduler when the schedule on screen is the saved one", async () => {
    const next = new Date();
    next.setDate(next.getDate() + 1);
    next.setHours(2, 30, 0, 0);
    scheduleData.current = {
      jobs: [],
      rows: [{ cron: "30 2 * * *", next_run: next.toISOString(), rows: [{ id: 1, name: "Hidden Gems", slug: "hidden-gems" }], type: "cron" }],
    };
    try {
      renderEditor(row({ schedule: "30 2 * * *" }));
      const when = next.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
      expect(await within(screen.getByRole("region", { name: "Schedule" })).findByText(`It runs tomorrow at ${when}.`, { exact: false })).toBeInTheDocument();
    } finally {
      scheduleData.current = null;
    }
  });

  it("resolves an inheriting row's cadence against the real global in the Next line", async () => {
    settingsData.current = { "recommendations.refresh_days": 8 };
    renderEditor(row({ refresh_days: null, schedule: "30 3 * * *" }));
    const schedule = screen.getByRole("region", { name: "Schedule" });

    expect(
      await within(schedule).findByText(/Its titles change on a cycle of 8 days \(the global default\)\./),
    ).toHaveTextContent("Next: It runs every day at 3:30 AM (server time).");
  });

  it("says every night for a row that follows a watch, whatever cadence is stored", () => {
    settingsData.current = { "recommendations.refresh_days": 8 };
    renderEditor(row({ refresh_days: 0, name_template: "Because you watched {top_seed}" }));

    expect(
      within(screen.getByRole("region", { name: "Schedule" })).getByText(/Its titles change every night, because it follows their latest watch/),
    ).toBeInTheDocument();
  });

  it("names each person it reaches and whether their account hides other rows, leaving the owner to the caveat", async () => {
    privacyData.current = {
      accounts: [
        { account_id: 11, user_id: 2, state: "hiding", restriction_profile: "" },
        { account_id: 12, user_id: 3, state: "missing", restriction_profile: "" },
      ],
      enforcement: {},
      error: null,
      read_at: "2026-10-03T00:00:00Z",
      rows_error: null,
      rows_on_plex: [],
      summary: "attention",
    };
    try {
      renderEditor(row(), [
        user({ id: 1, username: "owner", user_type: "owner" }),
        user({ id: 2, username: "sarah" }),
        user({ id: 3, username: "mike" }),
        user({ id: 4, username: "paused", prefs: { paused: true } }),
      ]);
      const who = screen.getByRole("region", { name: "Who gets it" });
      const rows = within(who).getAllByRole("row").slice(1);

      expect(rows.map((line) => within(line).getAllByRole("cell")[0]!.textContent)).toEqual([
        expect.stringContaining("sarah"),
        expect.stringContaining("mike"),
      ]);
      expect(await within(rows[0]!).findByText("Yes")).toBeInTheDocument();
      expect(within(rows[1]!).getByRole("link", { name: /No: share filter missing/ })).toHaveAttribute("href", "/privacy");
      expect(within(who).getByText(/Plex can.t restrict the owner/)).toBeInTheDocument();
    } finally {
      privacyData.current = null;
    }
  });

  it("keeps delete out of the header: the Danger zone is the only way to it", () => {
    renderEditor(row());
    const danger = screen.getByRole("region", { name: "Danger zone" });
    expect(within(danger).getByRole("button", { name: "Delete Hidden Gems" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Delete/ })).toHaveLength(1);
  });
});

describe("RowEditor — a name that needs a watch", () => {
  it("asks what to call the row for people who have watched nothing", async () => {
    // Issue #84. `{top_seed}` needs a title the person has watched; someone new to the server has
    // none, so the row has no name for them. Shortlist used to invent one — a hardcoded English
    // "✨ Picked for You" that ignored the operator's own settings and claimed a watch that never
    // happened. It no longer does, which makes this a decision the operator has to be ABLE to make,
    // beside the name that creates the question rather than discovered from Plex days later.
    renderEditor(row({ name: "Car vous avez regardé {top_seed}" }));

    expect(
      await screen.findByLabelText(/Name for new people/i),
    ).toBeInTheDocument();
  });

  it("says plainly that leaving it empty means those people get no row", async () => {
    // The empty state is the DEFAULT and it is the consequential one — it decides whether ~19 of 22
    // people on a real server get this row at all. It has to read as a choice, not a blank field.
    renderEditor(row({ name: "Because you watched {top_seed}" }));

    await screen.findByLabelText(/Name for new people/i);
    expect(screen.getByText(/they don.t get this row/i)).toBeInTheDocument();
  });

  it("says what a new person gets once the row has a name for them", async () => {
    renderEditor(row({ name: "Because you watched {top_seed}", fallback_name: "Picked for you" }));

    await screen.findByLabelText(/Name for new people/i);
    expect(document.querySelector('[data-setting="fallback_name"]')).toHaveTextContent(
      "They get this row under the name above, filled with the highest-rated titles on your server.",
    );
  });

  it("stays out of the way for a row whose name never needs one", async () => {
    renderEditor(row({ name: "✨ {library_name} Picked for You" }));

    // The cold-start setting is rendered by the same field group as the new-person name, so once it
    // is on screen the absence below is a real answer, not a render that has not happened yet.
    await waitFor(() => expect(document.querySelector('[data-setting="cold_start"]')).not.toBeNull());
    expect(document.querySelector('[data-setting="fallback_name"]')).toBeNull();
    expect(
      screen.queryByLabelText(/Name for new people/i),
    ).not.toBeInTheDocument();
  });
});

describe("RowEditor — inherited globals", () => {
  beforeEach(() => {
    settingsData.current = {};
  });

  it("names the global each inheriting field is actually following", async () => {
    settingsData.current = {
      "recommendations.watched_pct": 0.4,
      "recommendations.refresh_days": 8,
      "recommendations.recent_count": 8,
      "candidates.sources": ["tmdb_similar", "llm_web"],
      "recommendations.max_seeds": 30,
    };
    renderEditor(
      row({
        watched_pct: null,
        refresh_days: null,
        recent_count: null,
        max_seeds: null,
      }),
    );

    // The whole point: "use the global default" now says WHAT the global is.
    expect(
      await screen.findByText(/40%: up to 40% already watched/),
    ).toBeInTheDocument();
    expect(screen.getByText(/every 8 days/)).toBeInTheDocument();
    expect(screen.getByText("8 recent watches")).toBeInTheDocument();
    expect(screen.getByText("30 watches")).toBeInTheDocument();
  });

  it("claims no global value while settings are still loading", () => {
    settingsPending.current = true;
    try {
      renderEditor(row({ watched_pct: null }));

      // The field that would carry the caption is on screen with its settings read still pending,
      // so the absence is a real answer.
      expect(document.querySelector('[data-setting="watched_pct"]')).not.toBeNull();
      expect(screen.queryByText(/^Currently/)).toBeNull();
    } finally {
      settingsPending.current = false;
    }
  });

  it("says nothing about the global on a field that overrides it", async () => {
    settingsData.current = { "recommendations.watched_pct": 0.4 };
    renderEditor(row({ watched_pct: 0.25 }));

    await waitFor(() =>
      expect(screen.queryByText(/40%: up to 40% already watched/)).toBeNull(),
    );
  });
});

describe("RowEditor — already-watched titles", () => {
  beforeEach(() => {
    updateCollection.mockClear();
    settingsData.current = {};
  });

  it("shows the watched slider when a row overrides the global cap", () => {
    renderEditor(row({ watched_pct: 0.25 }));
    const slider = screen.getByRole("slider", {
      name: /already-watched/i,
    });
    expect(slider).toHaveValue("25");
    // The "use the global default" switch is OFF when the row sets its own cap.
    expect(
      screen.getByRole("button", { name: overrideName(/already-watched/) }),
    ).toHaveTextContent("Reset");
  });

  it("hides the slider and checks the switch when the row inherits the global cap", () => {
    renderEditor(row({ watched_pct: null }));
    expect(
      screen.queryByRole("slider", { name: /already-watched/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: overrideName(/already-watched/) }),
    ).toHaveTextContent("Override");
  });

  it("round-trips a per-row watched cap into the PATCH body", async () => {
    renderEditor(row({ watched_pct: null }));

    // Turn off "use global default" to reveal the slider (starts at 0%).
    await userEvent.click(
      screen.getByRole("button", { name: overrideName(/already-watched/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const call = updateCollection.mock.calls.at(0);
    expect(call?.[0]).toBe(1);
    expect((call?.[1] as Collection).watched_pct).toBe(0);
  });
});

describe("RowEditor — the default row's name", () => {
  const openRename = () => userEvent.click(screen.getByRole("button", { name: "Rename on Plex…" }));
  const defaultRow = (patch: Partial<Collection> = {}) =>
    row({
      slug: "picked",
      name: "✨ {library_name} Picked for You",
      ...patch,
    });

  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("lets you type a new name, and says it is not applied until you press Rename", async () => {
    renderEditor(defaultRow());
    await openRename();
    const input = screen.getByDisplayValue("✨ {library_name} Picked for You");
    expect(input).toBeEnabled();

    await userEvent.type(input, "!");

    // The warning is the whole point of letting the box be editable: a name typed here has changed
    // nothing on Plex yet, and Save on this page will not apply it either.
    expect(await screen.findByText(/Not applied yet. Press/)).toHaveTextContent(
      /Not applied yet/i,
    );
    expect(screen.getByRole("button", { name: /Rename/ })).toBeEnabled();
  });

  it("lists the {} placeholders beside an existing row's name, before and after you type", async () => {
    // Only a NEW row's name box said {user}/{library_name}/{top_seed} could be used. An existing row's
    // said "Renaming rewrites this row on Plex…" and nothing else, so the placeholders were invisible
    // exactly where a rename is typed.
    renderEditor(defaultRow());
    await openRename();
    // The hint is one sentence built from several spans, so match the paragraph as a whole.
    const hint = () =>
      screen.getByText(
        (_, el) => el?.tagName === "P" && /for the Plex library the row lands in/.test(el.textContent ?? ""),
      );
    expect(hint()).toHaveTextContent("{user}");
    expect(hint()).toHaveTextContent("{top_seed}");
    expect(screen.getByText(/Renaming rewrites the row on Plex/)).toBeInTheDocument();

    await userEvent.type(screen.getByDisplayValue("✨ {library_name} Picked for You"), "!");

    expect(await screen.findByText(/Not applied yet. Press/)).toHaveTextContent(/Not applied yet/i);
    expect(hint()).toHaveTextContent("{library_name}");
  });

  it("keeps Rename disabled until the name actually changes", async () => {
    // Enabled on an unchanged name it offered to rewrite every collection on Plex, for every
    // person, to the name they already had — minutes of writes for no change at all.
    renderEditor(defaultRow());
    await openRename();
    const input = screen.getByDisplayValue("✨ {library_name} Picked for You");

    expect(screen.getByRole("button", { name: /Rename/ })).toBeDisabled();

    await userEvent.type(input, "!");
    expect(screen.getByRole("button", { name: /Rename/ })).toBeEnabled();

    // Typed back to what it was: nothing to apply, so nothing to press.
    await userEvent.type(input, "{backspace}");
    expect(screen.getByRole("button", { name: /Rename/ })).toBeDisabled();
  });

  it("does NOT send the typed name when the page is saved", async () => {
    // The draft is held apart from the form on purpose. Saving a new name here without renaming on
    // Plex would leave the database and the server disagreeing, with nothing on screen saying so.
    renderEditor(defaultRow());
    await openRename();
    await userEvent.type(
      screen.getByDisplayValue("✨ {library_name} Picked for You"),
      " CHANGED",
    );
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls[0]?.[1] as {
      name?: string;
      name_template?: string;
    };
    expect(body.name ?? "").not.toMatch(/CHANGED/);
    expect(body.name_template ?? "").not.toMatch(/CHANGED/);
  });
});

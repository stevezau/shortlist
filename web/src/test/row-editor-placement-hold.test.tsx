import { user, renderEditor, row, updateCollection, settingsData } from "@/test/row-editor-support";
import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { overrideName } from "@/test/override-name";
import type { Collection } from "@/lib/types";

describe("RowEditor — placement", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("keeps the same grid on a SHARED row, dimming the cell Plex cannot express", () => {
    // The grid does not change shape between row types. A shared row is ONE Plex collection with a
    // single `promotedToRecommended` flag, so "on for me, off for them" is not expressible — that
    // cell is shown at its true value but disabled, with the reason on hover, rather than the row
    // quietly becoming a different control.
    renderEditor(row({ build: "shared", placement: "both" }));

    const owner = screen.getByRole("switch", {
      name: /Owner Library Recommended/i,
    });
    const friends = screen.getByRole("switch", {
      name: /Friends Library Recommended/i,
    });

    // Marked unavailable via aria-disabled, NOT the native `disabled` attribute — a truly disabled
    // switch drops out of the tab order, so its explanation could never be reached by keyboard or
    // screen reader (issue: aria-describedby pointed at an id that never existed either).
    expect(owner).toHaveAttribute("aria-disabled", "true");
    expect(owner).not.toBeDisabled();
    expect(friends).not.toHaveAttribute("aria-disabled");
    // Disabled, but still showing the TRUE state — the row really is on their Recommended shelf.
    expect(owner).toBeChecked();
    expect(owner).toHaveAttribute(
      "title",
      expect.stringMatching(/single collection/i),
    );
    // The explanation is announced: aria-describedby resolves to a real, matching id.
    const describedBy = owner.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toHaveTextContent(
      /single collection/i,
    );

    // Home stays split and fully editable, because Home visibility really is per-share.
    expect(screen.getByRole("switch", { name: /Owner Home/i })).toBeEnabled();
    expect(
      screen.getByRole("switch", { name: /Friends' Home/i }),
    ).toBeEnabled();
  });

  it("keeps a disabled cell reachable by keyboard, and its toggle a no-op", async () => {
    renderEditor(row({ build: "shared", placement: "both" }));
    const owner = screen.getByRole("switch", {
      name: /Owner Library Recommended/i,
    });

    // Reachable: a native `disabled` button is skipped entirely by Tab.
    owner.focus();
    expect(owner).toHaveFocus();

    // A click can't actually flip it — the handler is a no-op for an unavailable cell.
    await userEvent.click(owner);
    expect(owner).toBeChecked();
  });

  it("a per-person row leaves all four editable — the asymmetry is Plex's, not ours", () => {
    renderEditor(row({ build: "per_person" }));

    for (const name of [
      /Owner Library Recommended/i,
      /Friends Library Recommended/i,
      /Owner Home/i,
      /Friends' Home/i,
    ]) {
      expect(screen.getByRole("switch", { name })).toBeEnabled();
    }
  });

  it("reflects the saved placement as switch states", () => {
    renderEditor(row({ placement: "library", placement_friends: "library" }));
    expect(
      screen.getByRole("switch", { name: /Owner Library Recommended/i }),
    ).toBeChecked();
    expect(
      screen.getByRole("switch", { name: /Owner Home/i }),
    ).not.toBeChecked();
    expect(
      screen.getByRole("switch", { name: /Friends Library Recommended/i }),
    ).toBeChecked();
    expect(
      screen.getByRole("switch", { name: /Friends' Home/i }),
    ).not.toBeChecked();
  });

  it("round-trips a changed placement into the PATCH body", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));

    // Turn off Home (owner) — leaves owner library + friends unchanged
    await userEvent.click(screen.getByRole("switch", { name: /Owner Home/i }));
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.placement).toBe("library");
    expect(body.placement_friends).toBe("both");
  });

  // Regression (issue #6): encode() had no "neither" case and fell through to "library", so turning
  // the second switch of a pair off silently turned the first back on. A surface must stay off.
  it("keeps both switches off when the last one in a pair is turned off", async () => {
    renderEditor(row({ placement: "home", placement_friends: "both" }));

    await userEvent.click(screen.getByRole("switch", { name: /Owner Home/i }));

    expect(
      screen.getByRole("switch", { name: /Owner Home/i }),
    ).not.toBeChecked();
    expect(
      screen.getByRole("switch", { name: /Owner Library Recommended/i }),
    ).not.toBeChecked();
  });

  it("saves 'off' for an audience with every surface turned off", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));

    for (const name of [
      /Owner Library Recommended/i,
      /Owner Home/i,
      /Friends Library Recommended/i,
      /Friends' Home/i,
    ]) {
      await userEvent.click(screen.getByRole("switch", { name }));
    }
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.placement).toBe("off");
    expect(body.placement_friends).toBe("off");
  });

  it("sets each audience's Recommended flag independently", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));

    // The owner keeps their own row on the shelf; friends' rows come off it.
    await userEvent.click(
      screen.getByRole("switch", { name: /Friends Library Recommended/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.placement).toBe("both");
    expect(body.placement_friends).toBe("home");
  });

  it("warns only while friends' rows sit on the Recommended shelf", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));
    expect(
      screen.getByText(/the owner has none/i),
    ).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("switch", { name: /Friends Library Recommended/i }),
    );
    expect(
      screen.queryByText(
        /the owner has none/i,
      ),
    ).toBeNull();
  });

  it("explains where an all-off row can still be found", async () => {
    renderEditor(row({ placement: "off", placement_friends: "off" }));
    expect(
      screen.getByText(/won.t appear on any Home screen or Recommended shelf/i),
    ).toBeInTheDocument();
  });

  it("warns that the Collections tab shows every person's row, whatever the switches say", async () => {
    // The question this answers came in cold from a v1 user: "why do I see everyone else's lists
    // too?" The shelf note below it only appears while Everyone else → Recommended shelf is on, so
    // an owner who found the rows in Plex's Collections tab had nothing on this page explaining it.
    renderEditor(row({ placement: "off", placement_friends: "off" }));
    expect(screen.getByText(/one row per person/i)).toBeInTheDocument();

    // Still there with every switch on — it is not a consequence of any of them.
    cleanup();
    renderEditor(row({ placement: "both", placement_friends: "both" }));
    expect(screen.getByText(/one row per person/i)).toBeInTheDocument();
  });

  it("does not claim a per-person Collections tab for a shared row", () => {
    // A shared row is ONE collection everybody gets, so "one row per person" would be a lie.
    renderEditor(row({ build: "shared", placement: "both" }));
    expect(screen.queryByText(/one row per person/i)).toBeNull();
  });

  it("names the owner account behind 'Just me', and counts everyone else", () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }), [
      user({ id: 1, user_type: "owner", display_name: "admin" }),
      user({ id: 2, slug: "sarah" }),
      user({ id: 3, slug: "mike" }),
    ]);

    expect(screen.getAllByText("Just me").length).toBeGreaterThan(0);
    // The whole point of the rename: "me" is a specific Plex account, so name it.
    expect(screen.getByText("admin")).toBeInTheDocument();
    expect(screen.getByText("2 other people")).toBeInTheDocument();
  });

  it("says 'Just me' with no name rather than a wrong one while the roster loads", () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }), []);

    expect(screen.getAllByText("Just me").length).toBeGreaterThan(0);
    expect(screen.queryByText(/^\d+ other (person|people)$/)).toBeNull();
  });

  it("offers an explanation of who sees what", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));
    expect(screen.getByText(/How does this work/i)).toBeInTheDocument();
    // The bit people actually come here for: why they still see everyone's rows.
    expect(
      screen.getByText(/who see only their own row/i),
    ).toBeInTheDocument();
  });

  it("restates the current toggles as the outcome they produce", () => {
    renderEditor(row({ placement: "both", placement_friends: "home" }));
    expect(
      screen.getByText(
        /Your row shows on your Home screen and your Recommended shelf\. Everyone else.s row shows on their Home screen\./i,
      ),
    ).toBeInTheDocument();
  });

  it("updates the outcome line as a surface is turned off", async () => {
    renderEditor(row({ placement: "both", placement_friends: "both" }));

    await userEvent.click(screen.getByRole("switch", { name: /Owner Home/i }));

    expect(
      screen.getByText(/Your row shows on your Recommended shelf\./i),
    ).toBeInTheDocument();
  });

  it("names the switch to turn off, and says so even when the owner's own is already off", () => {
    // placement "home" = the owner's row is OFF the Recommended shelf, friends' are on it. The
    // surprising state: your shelf is still full of their rows, which reads as a broken toggle.
    renderEditor(row({ placement: "home", placement_friends: "both" }));

    expect(
      screen.getByText(/Your row is off this shelf, but everyone else.s rows/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Everyone else . Recommended shelf/i),
    ).toBeInTheDocument();
  });
});

describe("RowEditor — placement on a shared row", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  const sharedRow = (patch: Partial<Collection> = {}) =>
    row({ build: "shared", ...patch });

  it("shows both Recommended cells, with the un-expressible one disabled", () => {
    // One collection for everyone means one `promotedToRecommended`. Rather than the grid changing
    // shape between row types, the cell Plex cannot express is shown at its true value but disabled —
    // a control that stays put and explains itself is easier to learn than one that moves or vanishes.
    renderEditor(sharedRow({ placement: "both", placement_friends: "both" }));

    const owner = screen.getByRole("switch", {
      name: /Owner Library Recommended/i,
    });
    expect(owner).toHaveAttribute("aria-disabled", "true");
    expect(owner).toBeChecked(); // disabled, but still telling the truth about the shelf
    expect(
      screen.getByRole("switch", { name: /Friends Library Recommended/i }),
    ).toBeEnabled();
    // Home still splits by audience — those are two real Plex flags on the one collection.
    expect(screen.getByRole("switch", { name: /Owner Home/i })).toBeChecked();
    expect(
      screen.getByRole("switch", { name: /Friends' Home/i }),
    ).toBeChecked();
  });

  it("writes the collapsed Recommended flag to both audiences", async () => {
    renderEditor(sharedRow({ placement: "both", placement_friends: "both" }));

    await userEvent.click(
      screen.getByRole("switch", { name: /Friends Library Recommended/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    const body = updateCollection.mock.calls.at(0)?.[1] as Collection;
    expect(body.placement).toBe("home");
    expect(body.placement_friends).toBe("home");
  });

  it("describes the one row everyone shares, not a row each", () => {
    renderEditor(sharedRow({ placement: "both", placement_friends: "both" }));

    expect(
      screen.getByText(
        /This row shows on everyone.s Home screen and the Recommended shelf\./i,
      ),
    ).toBeInTheDocument();
    // The owner-shelf warning is about OTHER people's rows — a shared row has none.
    expect(
      screen.queryByText(
        /the owner has none/i,
      ),
    ).toBeNull();
  });
});

describe("RowEditor — rebuild cadence", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("shows the cadence field only when the row overrides the global default", () => {
    renderEditor(row({ refresh_days: 11 }));
    expect(
      screen.getByRole("spinbutton", {
        name: /titles refresh every, in days/i,
      }),
    ).toHaveValue(11);
    expect(
      screen.getByRole("button", { name: overrideName(/refresh every/) }),
    ).toHaveTextContent("Reset");
  });

  it("stops inheriting at the global's own value, not at zero", async () => {
    // Turning "use the global" OFF should stop TRACKING the global, not change what the row does.
    // It used to snap to 0 — i.e. silently froze the row — which reads as a broken switch.
    renderEditor(row({ refresh_days: null }));

    await userEvent.click(
      screen.getByRole("button", { name: overrideName(/refresh every/) }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).refresh_days,
    ).toBe(8);
  });
});

describe("RowEditor — idle hold", () => {
  beforeEach(() => {
    updateCollection.mockClear();
  });

  it("shows the row's own ceiling when it overrides the global", () => {
    renderEditor(row({ idle_hold_days: 21 }));
    expect(
      screen.getByRole("spinbutton", {
        name: /hold a row for an inactive person/i,
      }),
    ).toHaveValue(21);
    expect(
      screen.getByRole("button", { name: overrideName(/hold for inactive people/) }),
    ).toHaveTextContent("Reset");
  });

  it("still offers the hold on a row that names its seed", async () => {
    // The engine DOES hold a `{top_seed}` row: its cadence is forced nightly so it keeps answering
    // to the watch it names, but the seed is drawn from history, so nobody who watched nothing can
    // have moved it. Hiding the control here would repeat, in mirror image, the exact bug the
    // cadence field shipped once — an editor promising one thing while the engine does another
    // (issue #57). It is also the row the wizard creates, so hiding it guts the feature.
    renderEditor(row({ name_template: "Because you watched {top_seed}" }));
    expect(
      screen.getByRole("button", { name: overrideName(/hold for inactive people/) }),
    ).toBeInTheDocument();
    // ...while the CADENCE control stays hidden for it, which is a different question.
    expect(
      screen.queryByRole("button", { name: overrideName(/refresh every/) }),
    ).not.toBeInTheDocument();
  });

  it("does not call the hold a no-op on a row the engine rebuilds nightly", async () => {
    // The row the hold exists for, and the cell the warning got wrong. `effective_refresh_days`
    // FORCES a `{top_seed}` row to nightly whatever its stored cadence says — which is exactly why
    // an 8-day hold on it is a real 7-night hold. Judging it against the stored 8 called it a no-op
    // and told the owner to raise a setting that was already working, quoting back a cadence the
    // engine documents as ignored (and whose control is hidden on this very row).
    settingsData.current = {
      "recommendations.refresh_days": 8,
      "recommendations.recency": 0.5,
    };
    renderEditor(
      row({
        name_template: "Because you watched {top_seed}",
        idle_hold_days: 8,
      }),
    );

    // Wait for something ONLY rendered once the settings query resolves — an inherited field's
    // "global is …" hint. Awaiting the spinbutton is not enough: it renders from `input` regardless,
    // so the absence assertion below would pass simply because no cadence had loaded yet, which is
    // exactly how this test first went green against unfixed code.
    expect(
      await screen.findByText(/leans towards recent releases/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("spinbutton", {
        name: /hold a row for an inactive person/i,
      }),
    ).toHaveValue(8);
    expect(screen.queryByText(/no effect/i)).not.toBeInTheDocument();
  });

  it("does call it a no-op on an ordinary row the cadence already beats", async () => {
    // The control cell: same numbers, but a row whose stored cadence is the one the engine uses.
    settingsData.current = { "recommendations.refresh_days": 8 };
    renderEditor(row({ idle_hold_days: 8 }));
    expect(await screen.findByText(/no effect/i)).toBeInTheDocument();
  });

  it("hides the hold on a row that cycles its seed", async () => {
    // That rotation advances one watch per rebuild by design, driven by the cadence and not by new
    // watches, so `effective_idle_hold_days` forces it off however it is set. A control the engine
    // overrides must not be on screen.
    renderEditor(row({ seed_window: 3 }));
    expect(
      screen.queryByRole("button", { name: overrideName(/hold for inactive people/) }),
    ).not.toBeInTheDocument();
  });

  it("stops inheriting at the global's own value, not at zero", async () => {
    // Same trap as the cadence switch beside it: snapping to 0 would silently turn the hold OFF for
    // this row, which reads as the switch doing something it did not say it would.
    settingsData.current = { "recommendations.idle_hold_days": 30 };
    renderEditor(row({ idle_hold_days: null }));

    // The toggle seeds from the global, so wait for the settings read its hint is drawn from.
    await screen.findByText(/held up to 30 days/i);
    await userEvent.click(screen.getByRole("button", { name: overrideName(/hold for inactive people/) }));
    await userEvent.click(
      screen.getByRole("button", { name: /Save changes/i }),
    );

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(
      (updateCollection.mock.calls.at(0)?.[1] as Collection).idle_hold_days,
    ).toBe(30);
  });
});

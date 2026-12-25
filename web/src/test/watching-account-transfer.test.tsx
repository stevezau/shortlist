/** `TransferSteps` — the copy-my-history-across step, mounted both on /watching-account and inside
 *  the setup wizard.
 *
 *  The case these cover is the one the wizard hits every time: nothing has ever read the owner's
 *  watch history, so there is nothing to copy. Reported as "Copied 0 titles" that reads as a
 *  working feature that found nothing, which is how the reporter in #88 concluded Shortlist was
 *  broken and wrote their own script. The wizard cannot send them elsewhere to fix it either —
 *  until setup finishes every route redirects back to /setup — so the fix has to be offered here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { TransferResult } from "@/lib/types";
import { makeUser } from "@/test/user-fixtures";
import { TransferSteps } from "@/pages/watching-account";

const {
  getUsers,
  listHomeUsers,
  transferWatchHistory,
  undoWatchTransfer,
  listWatchSnapshots,
  syncUsers,
} = vi.hoisted(() => ({
  getUsers: vi.fn(),
  listHomeUsers: vi.fn(),
  transferWatchHistory: vi.fn(),
  undoWatchTransfer: vi.fn(),
  listWatchSnapshots: vi.fn(),
  syncUsers: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      listHomeUsers: () => listHomeUsers(),
      syncUsers: () => syncUsers(),
      transferWatchHistory: (body: unknown) => transferWatchHistory(body),
      undoWatchTransfer: (body: unknown) => undoWatchTransfer(body),
      listWatchSnapshots: () => listWatchSnapshots(),
    },
  };
});

function result(over: Partial<TransferResult>): TransferResult {
  return {
    planned: 0,
    applied: 0,
    unreachable: 0,
    failed: 0,
    marks: 0,
    unmarks: 0,
    offsets_set: 0,
    offsets_cleared: 0,
    removals_preview: [],
    verify_mismatched: 0,
    verify_checked: 0,
    shows_cleared: 0,
    target_unreadable: [],
    events_copied: 0,
    titles_cached: 0,
    snapshot_id: null,
    dry_run: false,
    source_empty: false,
    errors: [],
    ...over,
  };
}

function renderSteps() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  // The client comes back so a test can force the user list to refetch — `refetchOnWindowFocus`
  // is driven by a document `visibilitychange` listener that jsdom does not exercise on its own.
  return {
    ...render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TransferSteps />
        </MemoryRouter>
      </QueryClientProvider>,
    ),
    client,
  };
}

/** Pick the candidate account and run the preview, waiting until its result is on screen. */
async function previewOnto(name: RegExp, shown = /nothing has been changed yet/i) {
  await userEvent.click(await screen.findByRole("radio", { name }));
  await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
  await screen.findByText(shown);
}

/** What the server answers a preview of the copy `real` will make. */
const asPreview = (real: TransferResult): TransferResult => ({ ...real, dry_run: true, snapshot_id: null });

/** Preview the copy onto the one candidate account, then press the real button. */
async function transferOnto(name: RegExp, real: TransferResult) {
  // Preview first, because the UI REQUIRES it: pressing the real button with no preview used to
  // un-tick a Home user's watch history with nothing shown beforehand.
  transferWatchHistory.mockResolvedValue(asPreview(real));
  await previewOnto(name);
  transferWatchHistory.mockResolvedValue(real);
  await userEvent.click(
    screen.getByRole("button", { name: /copy my history across/i }),
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  getUsers.mockResolvedValue([
    makeUser({
      id: 7,
      username: "steve-tv",
      slug: "steve-tv",
      plex_account_id: 300,
      user_type: "managed",
      enabled: false,
      prefs: {},
    }),
  ]);
  listHomeUsers.mockResolvedValue([
    {
      plex_account_id: 300,
      title: "Steve TV",
      protected: false,
      already_a_shortlist_user: false,
    },
  ]);
  undoWatchTransfer.mockResolvedValue(result({}));
  listWatchSnapshots.mockResolvedValue([]);
});

describe("TransferSteps with nothing to copy", () => {
  const nothing = () => result({ dry_run: true, planned: 0, source_empty: true });

  it("says that account has watched nothing rather than reporting a copy of nothing", async () => {
    transferWatchHistory.mockResolvedValue(nothing());

    renderSteps();
    await previewOnto(/steve tv/i, /has nothing watched on this server/i);

    expect(screen.getByText(/your account has nothing watched on this server/i)).toBeInTheDocument();
    expect(screen.queryByText(/copied/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /read watch history/i })).not.toBeInTheDocument();
  });

  it("will not let an empty account un-tick what the target has watched", async () => {
    transferWatchHistory.mockResolvedValue({ ...nothing(), unmarks: 40, removals_preview: ["Jaws"] });

    renderSteps();
    await previewOnto(/steve tv/i, /has nothing watched on this server/i);

    expect(screen.getByRole("button", { name: /copy my history across/i })).toBeDisabled();
    expect(screen.getByText("There is nothing to copy from that account.")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/tick the box/i)).not.toBeInTheDocument();
  });

  it("says why the copy failed", async () => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 3 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockRejectedValue(new ApiError(502, "Plex did not answer."));
    await userEvent.click(screen.getByRole("button", { name: /copy my history across/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn.t copy the watch history.*plex did not answer\./i);
  });

  it("still reports a real copy normally", async () => {

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 12, marks: 12, source_empty: false }));

    expect(await screen.findByText(/12/)).toBeInTheDocument();
    expect(screen.queryByText(/has nothing watched on this server/i)).not.toBeInTheDocument();
  });
});

/** The destructive half. Copying is additive and needs no ceremony; un-ticking someone's watches
 *  does, and the preview is the only place it is visible before it happens. */
describe("TransferSteps when the copy would remove things", () => {
  async function preview(over: Partial<TransferResult>) {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, ...over }));
    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
  }

  it("names what it would un-tick rather than only counting it", async () => {
    // A count is not something anyone can check against their own account.
    await preview({ unmarks: 2, removals_preview: ["Jaws", "Alien"] });

    expect(await screen.findByText("Jaws")).toBeInTheDocument();
    expect(screen.getByText("Alien")).toBeInTheDocument();
  });

  it.each([
    [1, "This also un-ticks 1 title"],
    [3, "This also un-ticks 3 titles"],
  ])("counts %i removal in titles", async (unmarks, sentence) => {
    await preview({ unmarks, removals_preview: ["Jaws"] });

    expect(await screen.findByText(sentence)).toBeInTheDocument();
  });

  it("blocks the real run until the removals are acknowledged", async () => {
    await preview({ unmarks: 3, removals_preview: ["Jaws"] });

    expect(
      await screen.findByRole("button", { name: /copy my history across/i }),
    ).toBeDisabled();
  });

  it("unblocks once the box is ticked", async () => {
    await preview({ unmarks: 3, removals_preview: ["Jaws"] });
    await userEvent.click(
      await screen.findByRole("checkbox", { name: /will be un-ticked/i }),
    );

    expect(
      screen.getByRole("button", { name: /copy my history across/i }),
    ).toBeEnabled();
  });

  it("needs no acknowledgement when nothing would be removed", async () => {
    // The common path — a fresh account — stays two clicks.
    await preview({ marks: 40, unmarks: 0 });

    expect(
      await screen.findByRole("button", { name: /copy my history across/i }),
    ).toBeEnabled();
  });

  it("says how many more it would remove than it listed", async () => {
    await preview({ unmarks: 60, removals_preview: ["Jaws"] });

    expect(await screen.findByText(/59 more/)).toBeInTheDocument();
  });
});

describe("TransferSteps after a real copy", () => {
  it("offers an undo that restores from the snapshot", async () => {

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 12, marks: 12, snapshot_id: 55 }));
    await userEvent.click(
      await screen.findByRole("button", { name: /undo this/i }),
    );

    expect(undoWatchTransfer).toHaveBeenCalledWith({
      snapshot_id: 55,
      dry_run: false,
    });
  });

  it("offers no undo when no snapshot was taken", async () => {
    // Nothing was written, so there is nothing to restore — an undo button here would do nothing
    // and imply something had changed.

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 0, snapshot_id: null }));

    expect(await screen.findByText(/switch to that account/i)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /undo this/i }),
    ).not.toBeInTheDocument();
  });

  it("says so when the check afterwards found writes that did not take", async () => {
    // Plex accepting a write is not the same as the write taking effect, and the old version
    // reported counts it had never checked.

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 10, marks: 10, verify_mismatched: 3, snapshot_id: 1 }));

    expect(
      await screen.findByText(/didn.t take effect when shortlist checked/i),
    ).toBeInTheDocument();
  });

  it("confirms a clean run was verified, not just attempted", async () => {

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 10, marks: 10, verify_mismatched: 0, snapshot_id: 1 }));

    expect(
      await screen.findByText(/now matches yours/i),
    ).toBeInTheDocument();
  });
});

/** The gate on the destructive path. Both halves were live bugs. */
describe("TransferSteps guards the real run", () => {
  it("will not run for real before a preview has been seen", async () => {
    // `blocked` keyed only on `removals > 0`, so NO preview read as "nothing to remove" — pressing
    // the real button first un-ticked a Home user's history with no listing, count or tick-box.
    transferWatchHistory.mockResolvedValue(result({ marks: 40 }));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));

    expect(
      screen.getByRole("button", { name: /copy my history across/i }),
    ).toBeDisabled();
    expect(screen.getByText(/press preview first/i)).toBeInTheDocument();
  });

  it("re-blocks when the account is changed after previewing", async () => {
    // An acknowledgement given for account A must not authorise a real run against account B.
    listHomeUsers.mockResolvedValue([
      {
        plex_account_id: 300,
        title: "Steve TV",
        protected: false,
        already_a_shortlist_user: false,
      },
      {
        plex_account_id: 301,
        title: "Spare TV",
        protected: false,
        already_a_shortlist_user: false,
      },
    ]);
    getUsers.mockResolvedValue([
      makeUser({ id: 7, plex_account_id: 300, username: "steve-tv" }),
      makeUser({ id: 8, plex_account_id: 301, username: "spare-tv" }),
    ]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    expect(
      screen.getByRole("button", { name: /copy my history across/i }),
    ).toBeEnabled();

    await userEvent.click(screen.getByRole("radio", { name: /spare tv/i }));

    expect(
      screen.getByRole("button", { name: /copy my history across/i }),
    ).toBeDisabled();
  });
});

/** The undo has to be reachable when the request that created it never came back — the one case the
 *  durable queue exists for — and it is itself destructive, so it gets the same gate the transfer
 *  got. It used to be a single unguarded click. */
describe("TransferSteps offers an undo from the server", () => {
  const PENDING = {
    id: 9,
    user_id: 7,
    username: "steve-tv",
    taken_at: null,
    entries: 412,
    complete: true,
  };

  it("shows a pending undo with no transfer in this session", async () => {
    listWatchSnapshots.mockResolvedValue([PENDING]);

    renderSteps();

    expect(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    ).toBeInTheDocument();
  });

  it("says how much it would put back", async () => {
    listWatchSnapshots.mockResolvedValue([PENDING]);

    renderSteps();

    expect(
      await screen.findByText(/would put back 412 titles/i),
    ).toBeInTheDocument();
  });

  it("previews before restoring, rather than restoring on one click", async () => {
    // Restoring is a mirror too: it un-ticks everything watched on that account since the copy.
    listWatchSnapshots.mockResolvedValue([PENDING]);
    undoWatchTransfer.mockResolvedValue(
      result({ dry_run: true, unmarks: 3, removals_preview: ["Jaws"] }),
    );

    renderSteps();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );

    expect(undoWatchTransfer).toHaveBeenCalledWith({
      snapshot_id: 9,
      dry_run: true,
    });
    expect(await screen.findByText("Jaws")).toBeInTheDocument();
    expect(screen.getByText(/un-ticks/i)).toBeInTheDocument();
  });

  it("restores only after the preview has been seen", async () => {
    listWatchSnapshots.mockResolvedValue([PENDING]);
    undoWatchTransfer.mockResolvedValue(
      result({ dry_run: true, unmarks: 3, removals_preview: ["Jaws"] }),
    );

    renderSteps();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /^restore it$/i }),
    );

    expect(undoWatchTransfer).toHaveBeenLastCalledWith({
      snapshot_id: 9,
      dry_run: false,
    });
  });

  it("refuses an incomplete snapshot and says why", async () => {
    // Restoring from a partial snapshot would un-mark every watch it never recorded.
    listWatchSnapshots.mockResolvedValue([{ ...PENDING, complete: false }]);

    renderSteps();

    expect(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    ).toBeDisabled();
    expect(screen.getByText(/wasn.t readable/i)).toBeInTheDocument();
  });
});

/** State that got stuck. All three were real: the list vanishing, a stale "already undone", and an
 *  error attributed to the wrong row. */
describe("TransferSteps keeps the undo reachable and correctly attributed", () => {
  const PENDING = {
    id: 9,
    user_id: 7,
    username: "steve-tv",
    taken_at: null,
    entries: 412,
    complete: true,
  };

  it("still shows pending undos after a PREVIEW", async () => {
    // A dry run sets `isSuccess` too, so gating the list on it removed the only route back to a
    // completed destructive run the moment Preview was pressed.
    listWatchSnapshots.mockResolvedValue([PENDING]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    renderSteps();
    await previewOnto(/steve tv/i);

    expect(
      screen.getByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    ).toBeInTheDocument();
  });

  it("does not mark a new copy's undo as already done", async () => {
    // `undo.isSuccess` is mutation-wide: restoring an OLDER snapshot marked the next copy's Undo as
    // done: disabled, and claiming a Plex write that never happened.
    //
    // The first version of this test asserted only that "Copy my history across" was enabled, which
    // is a property of the preview gate, not of `undoneThisOne` — reverting the fix left it green.
    // It asserts the Undo button and its caption now.
    listWatchSnapshots.mockResolvedValue([PENDING]);
    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 1 }));

    renderSteps();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );
    undoWatchTransfer.mockResolvedValue(result({}));
    await userEvent.click(await screen.findByRole("button", { name: /^restore it$/i }));

    // Now a REAL copy, whose snapshot (77) is a different one.
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 3 }));
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockResolvedValue(
      result({ applied: 3, marks: 3, snapshot_id: 77 }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    const undoButton = await screen.findByRole("button", { name: /undo this/i });
    expect(undoButton).toBeEnabled();
    expect(
      screen.getByText(/puts that account back as it was before/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/put back as it was/i),
    ).not.toBeInTheDocument();
  });

  it("does not offer an undo when the saved state is incomplete", async () => {
    // `undo_transfer` refuses an incomplete snapshot and answers 200 with the reason in `errors`, so
    // offering the button meant the refusal fired onSuccess and the panel claimed success.

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5, target_unreadable: ["12"] }));

    expect(await screen.findByText(/can.t be undone/i)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /undo this/i }),
    ).not.toBeInTheDocument();
  });

  it("treats a 200 carrying errors as a refusal and SAYS WHY", async () => {
    // Asserting only the absence of "put back as it was" was satisfied by showing nothing —
    // which is exactly the bug that followed. The reason has to reach the screen: it comes back as a
    // 200, so React Query has no error object and the generic fallback ("please try again") invited
    // a retry of something that can never succeed.
    undoWatchTransfer.mockResolvedValue(
      result({
        errors: ["that account is no longer one of your own Plex Home users"],
      }),
    );

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5 }));
    await userEvent.click(await screen.findByRole("button", { name: /undo this/i }));

    expect(
      await screen.findByText(/no longer one of your own plex home users/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/put back as it was/i),
    ).not.toBeInTheDocument();
  });

  it("does not claim a restore when safe mode forced a dry run", async () => {
    // Safe mode forces `dry_run` on server-side even when the real button was pressed, so the report
    // comes back clean-but-unwritten. The transfer half of this page already guarded on it.
    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, applied: 1 }));

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5 }));
    await userEvent.click(await screen.findByRole("button", { name: /undo this/i }));

    expect(await screen.findByText(/safe mode is on/i)).toBeInTheDocument();
    expect(
      screen.queryByText(/put back as it was/i),
    ).not.toBeInTheDocument();
  });

  it("attributes an undo failure to the snapshot it was for", async () => {
    listWatchSnapshots.mockResolvedValue([
      PENDING,
      { ...PENDING, id: 10, username: "spare-tv" },
    ]);
    undoWatchTransfer.mockRejectedValue(new Error("Plex is busy"));

    renderSteps();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );

    // One row failed, so exactly one message — not one under every snapshot.
    expect(await screen.findAllByText(/couldn.t undo it/i)).toHaveLength(1);
  });
});

describe("TransferSteps tells queued work from a failure", () => {
  const PENDING = {
    id: 9,
    user_id: 7,
    username: "steve-tv",
    taken_at: null,
    entries: 412,
    complete: true,
  };
  const BUSY = new ApiError(503, "Plex is busy. The change is queued and will finish on its own.", { queued: true });

  it("says a queued copy is queued, not that it failed", async () => {
    renderSteps();
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 3 }));
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockRejectedValue(BUSY);
    await userEvent.click(screen.getByRole("button", { name: /copy my history across/i }));

    expect(await screen.findByRole("status")).toHaveTextContent("Queued. Plex is busy, so the copy finishes on its own.");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says a failed preview could not preview, not that it could not copy", async () => {
    transferWatchHistory.mockRejectedValue(new ApiError(503, "Plex is busy. Try again in a few minutes."));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t preview the copy. Plex is busy. Try again in a few minutes.");
  });

  it("says a queued undo is queued", async () => {
    undoWatchTransfer.mockRejectedValue(BUSY);

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5 }));
    await userEvent.click(await screen.findByRole("button", { name: /undo this/i }));

    expect(await screen.findByText("Queued. Plex is busy, so the undo finishes on its own.")).toBeInTheDocument();
    expect(screen.queryByText(/couldn.t undo it/i)).not.toBeInTheDocument();
  });

  it("shows a failed read of the undo list, with a retry that fetches it again", async () => {
    listWatchSnapshots.mockRejectedValueOnce(new ApiError(500, "The database is locked."));
    listWatchSnapshots.mockResolvedValue([PENDING]);

    renderSteps();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t load the copies you can undo. The database is locked.");
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByText(/an earlier copy can still be undone/i)).toBeInTheDocument();
  });
});

/** The consent surface. It authorises deleting a Home user's watch history, so what it promises has
 *  to be true — the transfer itself was going to break this one. */
describe("TransferSteps is honest about whether the copy can be undone", () => {
  it("warns on the tick-box when the copy will NOT be undoable", async () => {
    // A target that can't see one of the libraries gets an incomplete snapshot, and `undo_transfer`
    // refuses to restore from one. The tick-box said "so this can be undone" regardless.
    transferWatchHistory.mockResolvedValue(
      result({
        dry_run: true,
        marks: 10,
        unmarks: 412,
        removals_preview: ["Jaws"],
        target_unreadable: ["12"],
      }),
    );

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(await screen.findByText(/this copy can.t be undone/i)).toBeInTheDocument();
    expect(
      screen.queryByText(/so you can undo this/i),
    ).not.toBeInTheDocument();
  });

  it("still promises the undo when every library is readable", async () => {
    transferWatchHistory.mockResolvedValue(
      result({
        dry_run: true,
        marks: 10,
        unmarks: 412,
        removals_preview: ["Jaws"],
        target_unreadable: [],
      }),
    );

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(await screen.findByText(/so you can undo this/i)).toBeInTheDocument();
    expect(screen.queryByText(/this copy can.t be undone/i)).not.toBeInTheDocument();
  });

  it("says which libraries that account cannot see", async () => {
    transferWatchHistory.mockResolvedValue(
      result({ dry_run: true, marks: 10, target_unreadable: ["12", "2"] }),
    );

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(
      await screen.findByText(/can.t see 2 of your libraries/i),
    ).toBeInTheDocument();
  });
});

/** Present-tense claims that stopped being true when the state around them changed. Each of these
 *  put two contradictory statements about one Plex account on screen at once. */
describe("TransferSteps does not contradict itself", () => {
  it("stops claiming the account matches yours once the undo has landed", async () => {
    // The verify line describes the account's CURRENT state, and an undo reverses exactly that.
    undoWatchTransfer.mockResolvedValue(result({ applied: 3 }));

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5, verify_mismatched: 0 }));
    expect(screen.getByText(/now matches yours/i)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /undo this/i }));

    expect(await screen.findByText(/back to how it was/i)).toBeInTheDocument();
    expect(screen.queryByText(/now matches yours/i)).not.toBeInTheDocument();
  });

  it("does not tell you to re-run a copy you have just undone", async () => {
    // The mismatch branch said "Run it again — it only writes what's still missing", which after an
    // undo is an instruction to redo the copy the owner just reversed.
    undoWatchTransfer.mockResolvedValue(result({ applied: 3 }));

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5, verify_mismatched: 2 }));
    await userEvent.click(screen.getByRole("button", { name: /undo this/i }));

    expect(screen.queryByText(/run it again/i)).not.toBeInTheDocument();
  });

  it("clears a previous undo failure when the retry succeeds", async () => {
    undoWatchTransfer.mockRejectedValueOnce(new Error("Plex is busy"));

    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3, snapshot_id: 5 }));
    await userEvent.click(screen.getByRole("button", { name: /undo this/i }));
    await screen.findByText(/couldn.t undo it/i);

    undoWatchTransfer.mockResolvedValue(result({ applied: 3 }));
    await userEvent.click(screen.getByRole("button", { name: /undo this/i }));

    expect(await screen.findByText(/put back as it was/i)).toBeInTheDocument();
    expect(screen.queryByText(/couldn.t undo it/i)).not.toBeInTheDocument();
  });

  it("says so when safe mode turned the real copy into a dry run", async () => {
    // The server forces `dry_run` on. The page used to reset itself and say nothing at all.
    transferWatchHistory.mockResolvedValueOnce(
      result({ dry_run: true, marks: 5 }),
    );

    renderSteps();
    await previewOnto(/steve tv/i);

    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    expect(await screen.findByText(/safe mode is on/i)).toBeInTheDocument();
    // Safe mode has no control in Settings, so the notice must name what does switch it off.
    expect(screen.getByText("SHORTLIST_DRY_RUN")).toBeInTheDocument();
    // The banner is only half the fix. Keying the reset on the LOCAL `dryRun` also wiped the
    // preview and re-disabled the button, so the page told you safe mode was on AND threw away the
    // preview you would need to try again once it was off. Asserting the sentence alone passed with
    // that half reverted.
    expect(
      screen.getByText(/nothing has been changed yet/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /copy my history across/i }),
    ).toBeEnabled();
  });
});

/** The run the page itself tells you to make. */
describe("TransferSteps keeps the undo reachable after a converged re-run", () => {
  it("still lists an earlier copy when the re-run wrote nothing", async () => {
    // "Run it again — it only writes what's still missing" produces `planned: 0`, which takes no
    // snapshot and returns `snapshot_id: null` — so the success panel renders no Undo. Hiding the
    // list on top of that left no route back to the earlier copy at all.
    listWatchSnapshots.mockResolvedValue([
      {
        id: 9,
        user_id: 7,
        username: "steve-tv",
        taken_at: null,
        entries: 412,
        complete: true,
      },
    ]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 0 }));

    renderSteps();
    await previewOnto(/steve tv/i);

    transferWatchHistory.mockResolvedValue(
      result({ planned: 0, applied: 0, snapshot_id: null }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    expect(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    ).toBeInTheDocument();
  });

  it("stops claiming a match once that earlier copy is restored", async () => {
    // `undoneThisOne` was keyed on THIS transfer's snapshot id — null for a converged re-run, which
    // is precisely the case the fix above makes the list reachable in. So restoring from the list
    // left the panel still asserting "that account now matches yours".
    listWatchSnapshots.mockResolvedValue([
      {
        id: 9,
        user_id: 7,
        username: "steve-tv",
        taken_at: null,
        entries: 412,
        complete: true,
      },
    ]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 0 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockResolvedValue(
      result({ planned: 0, applied: 0, snapshot_id: null, verify_mismatched: 0 }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 1 }));
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );
    undoWatchTransfer.mockResolvedValue(result({ applied: 5 }));
    await userEvent.click(await screen.findByRole("button", { name: /^restore it$/i }));

    expect(await screen.findByText(/back to how it was/i)).toBeInTheDocument();
    expect(screen.queryByText(/now matches yours/i)).not.toBeInTheDocument();
  });
});

/** The snapshot list offers EVERY account's snapshots, so "was this panel's copy reversed?" cannot
 *  be answered by "did any restore happen?" */
describe("TransferSteps attributes a restore to the right account", () => {
  const MINE = {
    id: 9,
    user_id: 7,
    username: "steve-tv",
    taken_at: null,
    entries: 412,
    complete: true,
  };
  const SOMEONE_ELSES = {
    id: 10,
    user_id: 99,
    username: "kids-tv",
    taken_at: null,
    entries: 8,
    complete: true,
  };

  it("does not claim this account was restored when a different one's snapshot was", async () => {
    // A converged re-run takes no snapshot, so there is no id to match on — and accepting any
    // restore in that case meant restoring kids-tv flipped steve-tv's panel to "back to how it was".
    listWatchSnapshots.mockResolvedValue([MINE, SOMEONE_ELSES]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 0 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockResolvedValue(
      result({ planned: 0, applied: 0, snapshot_id: null, verify_mismatched: 0 }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );
    expect(await screen.findByText(/now matches yours/i)).toBeInTheDocument();

    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 1 }));
    await userEvent.click(
      screen.getByRole("button", {
        name: /preview undoing the copy onto kids-tv/i,
      }),
    );
    undoWatchTransfer.mockResolvedValue(result({ applied: 8 }));
    await userEvent.click(await screen.findByRole("button", { name: /^restore it$/i }));

    // kids-tv was restored; this panel is about steve-tv and must not claim otherwise. "Restore it" going
    // away shows the restore has landed.
    await waitFor(() => expect(screen.queryByRole("button", { name: /^restore it$/i })).toBeNull());
    expect(screen.getByText(/now matches yours/i)).toBeInTheDocument();
    expect(screen.queryByText(/back to how it was/i)).not.toBeInTheDocument();
  });

  it("does still claim it when THIS account's snapshot is the one restored", async () => {
    listWatchSnapshots.mockResolvedValue([MINE, SOMEONE_ELSES]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 0 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockResolvedValue(
      result({ planned: 0, applied: 0, snapshot_id: null, verify_mismatched: 0 }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 1 }));
    await userEvent.click(
      screen.getByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );
    undoWatchTransfer.mockResolvedValue(result({ applied: 412 }));
    await userEvent.click(await screen.findByRole("button", { name: /^restore it$/i }));

    expect(await screen.findByText(/back to how it was/i)).toBeInTheDocument();
  });
});

/** The radio moves; the success panel does not. Anyone setting up a kids account next hits this. */
describe("TransferSteps does not re-claim a restored copy when the selection changes", () => {
  it("keeps saying restored after another Home account is selected", async () => {
    // `target` is the LIVE radio selection, not the account the copy ran against — so switching
    // users flipped the panel back to "that account now matches yours" about an account that had
    // just been reversed.
    listHomeUsers.mockResolvedValue([
      {
        plex_account_id: 300,
        title: "Steve TV",
        protected: false,
        already_a_shortlist_user: false,
      },
      {
        plex_account_id: 301,
        title: "Kids TV",
        protected: false,
        already_a_shortlist_user: false,
      },
    ]);
    getUsers.mockResolvedValue([
      makeUser({ id: 7, plex_account_id: 300, username: "steve-tv" }),
      makeUser({ id: 8, plex_account_id: 301, username: "kids-tv" }),
    ]);
    listWatchSnapshots.mockResolvedValue([
      {
        id: 9,
        user_id: 7,
        username: "steve-tv",
        taken_at: null,
        entries: 412,
        complete: true,
      },
    ]);
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 0 }));

    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockResolvedValue(
      result({ planned: 0, applied: 0, snapshot_id: null, verify_mismatched: 0 }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /copy my history across/i }),
    );

    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 1 }));
    await userEvent.click(
      await screen.findByRole("button", {
        name: /preview undoing the copy onto steve-tv/i,
      }),
    );
    undoWatchTransfer.mockResolvedValue(result({ applied: 412 }));
    await userEvent.click(await screen.findByRole("button", { name: /^restore it$/i }));
    expect(await screen.findByText(/back to how it was/i)).toBeInTheDocument();

    // Selecting a DIFFERENT Home user must not change what is true about the copy already made.
    await userEvent.click(screen.getByRole("radio", { name: /kids tv/i }));

    expect(screen.getByText(/back to how it was/i)).toBeInTheDocument();
    expect(screen.queryByText(/now matches yours/i)).not.toBeInTheDocument();
  });
});

/** The source picker. The capability existed over the API from the start; the page did not offer it,
 *  which made one real case — watching that lives on a shared account, not the admin one
 *  — unreachable from the UI. */
describe("TransferSteps can copy from an account other than the owner", () => {
  beforeEach(() => {
    getUsers.mockResolvedValue([
      makeUser({
        id: 7,
        plex_account_id: 300,
        username: "steve-tv",
        user_type: "managed",
        enabled: false,
      }),
      makeUser({
        id: 29,
        plex_account_id: 1000001,
        username: "guest",
        display_name: "Guest",
        user_type: "shared",
        enabled: true,
      }),
    ]);
  });

  it("defaults to the owner and sends no source", async () => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    // No `from_user_id` at all — the server defaults to the owner, and sending an explicit id would
    // make the UI a second place that has to know who the owner is.
    expect(transferWatchHistory).toHaveBeenCalledWith({
      to_user_id: 7,
      dry_run: true,
    });
  });

  it("sends the chosen account when one is picked", async () => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(transferWatchHistory).toHaveBeenCalledWith({
      to_user_id: 7,
      from_user_id: 29,
      dry_run: true,
    });
  });

  it.each([
    { from: "the owner", option: null, button: /copy my history across/i, body: { to_user_id: 7, dry_run: false } },
    {
      from: "another account",
      option: "29",
      button: /copy guest.s history across/i,
      body: { to_user_id: 7, from_user_id: 29, dry_run: false },
    },
  ])("the real button asks for a real copy from $from", async ({ option, button, body }) => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    if (option) {
      await userEvent.selectOptions(screen.getByRole("combobox", { name: /copy the history from/i }), option);
    }
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
    await screen.findByText(/nothing has been changed yet/i);
    await userEvent.click(screen.getByRole("button", { name: button }));

    expect(transferWatchHistory).toHaveBeenLastCalledWith(body);
  });

  it("invalidates the preview when the source changes", async () => {
    // A preview describes ONE pair of accounts. Carrying it across a change of source would let an
    // acknowledgement given for one pair authorise a real run against another.
    transferWatchHistory.mockResolvedValue(
      result({ dry_run: true, marks: 5, unmarks: 2, removals_preview: ["Jaws"] }),
    );

    renderSteps();
    await previewOnto(/steve tv/i);

    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );

    expect(
      screen.queryByText(/nothing has been changed yet/i),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /copy guest.s history across/i }),
    ).toBeDisabled();
  });

  /** The four tests above all assert on the REQUEST. Every one of them passed while the page told
   *  you, in three places, that it was copying your own account — including once as a checked fact
   *  printed after a real write. The request was right and the screen was wrong, which is the half
   *  a person can actually see. */
  it("names the chosen account instead of saying it is yours", async () => {
    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));

    expect(screen.getByText(/watched titles match yours/i)).toBeInTheDocument();

    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );

    expect(screen.getByText(/watched titles match guest/i)).toBeInTheDocument();
    expect(screen.queryByText(/watched titles match yours/i)).toBeNull();
    // "Your own account is never written to" is the one that would be a lie about safety.
    expect(
      screen.getByText(/guest.{0,3}s account is never written to/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /copy guest.s history across/i }),
    ).toBeInTheDocument();
  });

  /** The success panel is a report about a response that already came back, and the picker does not
   *  unmount it. Derived live, the sentence followed the selection — the TARGET axis already had
   *  `transferredTo` and a test for exactly this; the source axis had neither. */
  it("does not re-aim its verified claim when the picker moves afterwards", async () => {
    const real = result({ marks: 5, applied: 5, verify_checked: 5 });
    transferWatchHistory.mockResolvedValue(asPreview(real));

    renderSteps();
    // Copy FROM THE OWNER...
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
    await screen.findByText(/nothing has been changed yet/i);
    transferWatchHistory.mockResolvedValue(real);
    await userEvent.click(
      await screen.findByRole("button", { name: /copy my history across/i }),
    );
    expect(await screen.findByText(/now matches yours/i)).toBeInTheDocument();

    // ...then pick another account. The write that happened did not change.
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );

    expect(screen.getByText(/now matches yours/i)).toBeInTheDocument();
    expect(screen.queryByText(/now matches guest/i)).toBeNull();
  });

  it("says whose history is missing, not always yours", async () => {
    // `source_empty` is measured on the SOURCE. Sending the owner to check their own watch history
    // when it is another account's that is missing is a dead end that looks like a broken feature —
    // the #88 loop this panel exists to end.
    transferWatchHistory.mockResolvedValue(
      result({ dry_run: true, planned: 0, source_empty: true }),
    );

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(
      await screen.findByText(/guest has nothing watched on this server/i),
    ).toBeInTheDocument();
  });

  it("says which account it checked against after a real copy", async () => {
    // Printed after the write, as a verified claim — and `_verify` compares the target against the
    // SOURCE, so naming the owner here would attribute the check to an account it never read.
    const real = result({ marks: 5, applied: 5, verify_checked: 5 });
    transferWatchHistory.mockResolvedValue(asPreview(real));

    renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
    await screen.findByText(/nothing has been changed yet/i);
    transferWatchHistory.mockResolvedValue(real);
    await userEvent.click(
      await screen.findByRole("button", {
        name: /copy guest.s history across/i,
      }),
    );

    expect(await screen.findByText(/now matches guest/i)).toBeInTheDocument();
  });

  it("falls back to the owner when the chosen account disappears", async () => {
    // `users` refetches. An account that is disabled or leaves the share mid-session drops out of
    // the options while `source` still holds its id: the <select> renders blank and the request
    // still carries it, and if it was the only other candidate the picker unmounts while still
    // sending it — which reads as "copying from your own account" while doing the opposite.
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 5 }));

    const { client } = renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );
    expect(
      screen.getByRole("button", { name: /copy guest.s history across/i }),
    ).toBeInTheDocument();

    getUsers.mockResolvedValue([
      makeUser({
        id: 7,
        plex_account_id: 300,
        username: "steve-tv",
        user_type: "managed",
        enabled: false,
      }),
    ]);
    await act(async () => {
      await client.refetchQueries();
    });

    // Back to the owner: the label says so, and the request carries no `from_user_id`.
    await screen.findByRole("button", { name: /copy my history across/i });
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));

    expect(transferWatchHistory).toHaveBeenCalledWith({
      to_user_id: 7,
      dry_run: true,
    });
  });

  it("will not let a preview of one account authorise a run against another", async () => {
    // The pair, not the target. A preview taken FROM Guest that survives Guest leaving the
    // list would put Guest's numbers and Guest's acknowledgement in front of a real run that
    // silently reads the owner instead — a different account's history, under a checked-looking
    // count that was never measured for it.
    transferWatchHistory.mockResolvedValue(
      result({ dry_run: true, marks: 5, unmarks: 2, removals_preview: ["Jaws"] }),
    );

    const { client } = renderSteps();
    await userEvent.click(await screen.findByRole("radio", { name: /steve tv/i }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /copy the history from/i }),
      "29",
    );
    await userEvent.click(screen.getByRole("button", { name: /^preview$/i }));
    await screen.findByText(/nothing has been changed yet/i);
    await userEvent.click(
      await screen.findByRole("checkbox", { name: /will be un-ticked/i }),
    );
    expect(
      screen.getByRole("button", { name: /copy guest.s history across/i }),
    ).toBeEnabled();

    getUsers.mockResolvedValue([
      makeUser({
        id: 7,
        plex_account_id: 300,
        username: "steve-tv",
        user_type: "managed",
        enabled: false,
      }),
    ]);
    await act(async () => {
      await client.refetchQueries();
    });

    // Falls back to the owner AND the preview no longer counts for it.
    expect(
      await screen.findByRole("button", { name: /copy my history across/i }),
    ).toBeDisabled();
  });

  it("hides the picker when the owner is the only possible source", async () => {
    // A one-option control is noise on a fresh server.
    getUsers.mockResolvedValue([
      makeUser({
        id: 7,
        plex_account_id: 300,
        username: "steve-tv",
        user_type: "managed",
        enabled: false,
      }),
    ]);

    renderSteps();
    await screen.findByRole("radio", { name: /steve tv/i });

    expect(
      screen.queryByRole("combobox", { name: /copy the history from/i }),
    ).not.toBeInTheDocument();
  });
});

describe("TransferSteps account list", () => {
  const unsynced = { plex_account_id: 301, title: "Kids TV", protected: false, already_a_shortlist_user: false };
  const kids = makeUser({ id: 8, username: "kids-tv", slug: "kids-tv", plex_account_id: 301, user_type: "managed", prefs: {} });

  it("waits for the people before saying which accounts are missing", async () => {
    getUsers.mockReturnValue(new Promise(() => {}));
    renderSteps();
    await screen.findByRole("button", { name: /look again/i });
    await waitFor(() => expect(listHomeUsers).toHaveBeenCalled());

    expect(screen.queryByText(/hasn.t picked this account up/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });

  it("shows the error and a retry when the people cannot be read", async () => {
    getUsers.mockRejectedValue(new Error("boom"));
    renderSteps();

    expect(await screen.findByRole("button", { name: /try again/i })).toBeInTheDocument();
    expect(screen.queryByText(/hasn.t picked this account up/i)).not.toBeInTheDocument();
  });

  it("disables a PIN-protected account and says why", async () => {
    listHomeUsers.mockResolvedValue([
      { plex_account_id: 300, title: "Steve TV", protected: true, already_a_shortlist_user: false },
    ]);
    renderSteps();

    expect(await screen.findByRole("radio", { name: /steve tv/i })).toBeDisabled();
    expect(screen.getByText(/PIN-protected/)).toBeInTheDocument();
  });

  it("syncs people in place so a new account can be picked", async () => {
    listHomeUsers.mockResolvedValue([unsynced]);
    getUsers.mockResolvedValueOnce([]).mockResolvedValue([kids]);
    syncUsers.mockResolvedValue({ added: 1, updated: 0, total: 1, queued: false });
    renderSteps();
    expect(await screen.findByRole("radio", { name: /kids tv/i })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Sync people from Plex" }));

    await waitFor(() => expect(screen.getByRole("radio", { name: /kids tv/i })).toBeEnabled());
    expect(screen.queryByRole("button", { name: "Sync people from Plex" })).not.toBeInTheDocument();
  });

  it.each([
    [{ queued: true }, /people will sync when it finishes/i],
    [{ queued: false }, /still isn.t there/i],
  ])("says what happened when the sync did not bring the account in (%o)", async (answer, said) => {
    listHomeUsers.mockResolvedValue([unsynced]);
    getUsers.mockResolvedValue([]);
    syncUsers.mockResolvedValue({ added: 0, updated: 0, total: 0, ...answer });
    renderSteps();

    await userEvent.click(await screen.findByRole("button", { name: "Sync people from Plex" }));

    expect(await screen.findByText(said)).toBeInTheDocument();
  });

  it("says when the sync itself failed", async () => {
    listHomeUsers.mockResolvedValue([unsynced]);
    getUsers.mockResolvedValue([]);
    syncUsers.mockRejectedValue(new Error("boom"));
    renderSteps();

    await userEvent.click(await screen.findByRole("button", { name: "Sync people from Plex" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t sync people. Try again.");
  });
});

describe("TransferSteps target picker", () => {
  const candidate = (over: Record<string, unknown>) => ({
    plex_account_id: 300,
    title: "Steve TV",
    protected: false,
    already_a_shortlist_user: false,
    ...over,
  });

  it.each([
    ["already has a row", { already_a_shortlist_user: true }, /already has a row of its own/i],
    ["is not synced yet", { plex_account_id: 999 }, /hasn.t picked this account up yet/i],
    ["is PIN-protected", { protected: true }, /pin-protected/i],
  ])("refuses an account that %s and says why", async (_label, over, reason) => {
    listHomeUsers.mockResolvedValue([candidate(over)]);
    renderSteps();

    expect(await screen.findByRole("radio", { name: /steve tv/i })).toBeDisabled();
    expect(screen.getByText(reason)).toBeInTheDocument();
  });

  it("offers a synced account with no row and no PIN", async () => {
    listHomeUsers.mockResolvedValue([candidate({})]);
    renderSteps();

    await waitFor(() => expect(screen.getByRole("radio", { name: /steve tv/i })).toBeEnabled());
  });
});

describe("TransferSteps progress and follow-up", () => {
  it("spins the button that was pressed", async () => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, marks: 2 }));
    renderSteps();
    await previewOnto(/steve tv/i);
    transferWatchHistory.mockReturnValue(new Promise(() => {}));

    await userEvent.click(screen.getByRole("button", { name: /copy my history across/i }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /copy my history across/i }).querySelector(".animate-spin")).not.toBeNull(),
    );
    expect(screen.getByRole("button", { name: /^preview$/i }).querySelector(".animate-spin")).toBeNull();
  });

  it("says the account has to be turned on to get a row", async () => {
    renderSteps();
    await transferOnto(/steve tv/i, result({ applied: 3, marks: 3 }));

    expect(await screen.findByText(/turn it on under users to give it a row/i)).toBeInTheDocument();
    expect(screen.queryByText(/fills in on the next run/i)).not.toBeInTheDocument();
  });
});

describe("TransferSteps failure wording", () => {
  it("points the blocked copy at the tick-box below it", async () => {
    transferWatchHistory.mockResolvedValue(result({ dry_run: true, unmarks: 1, removals_preview: ["Fargo"] }));
    renderSteps();
    await previewOnto(/steve tv/i);

    expect(screen.getByText("Tick the box below to continue.")).toBeInTheDocument();
  });

  it("says how many more titles an undo would un-tick than it lists", async () => {
    listWatchSnapshots.mockResolvedValue([
      { id: 4, user_id: 7, username: "steve-tv", entries: 9, complete: true },
    ]);
    undoWatchTransfer.mockResolvedValue(result({ dry_run: true, unmarks: 3, removals_preview: ["Fargo"] }));
    renderSteps();

    await userEvent.click(await screen.findByRole("button", { name: /preview undoing/i }));

    expect(await screen.findByText(/and 2 more\./)).toBeInTheDocument();
  });

  it("says the server's sentence for failed writes and never prints an exception name", async () => {
    renderSteps();
    const sentence = "1 change could not be written. Run the copy again.";
    const errors = [sentence, "show 12: ReadTimeout"];
    await transferOnto(/steve tv/i, result({ applied: 2, failed: 1, verify_mismatched: 1, errors }));

    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(screen.queryByText(/didn.t take effect/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/ReadTimeout/)).not.toBeInTheDocument();
    expect(screen.queryByText(/now matches yours/i)).not.toBeInTheDocument();
  });
});

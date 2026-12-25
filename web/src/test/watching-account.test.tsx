import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { Collection, CollectionBody, User } from "@/lib/types";
import {
  WatchingAccountPage,
  rowsOnTheSharedShelf,
} from "@/pages/watching-account";
import { makeUser } from "@/test/user-fixtures";

const { getUsers, listCollections, updateCollection, dismissNotification } =
  vi.hoisted(() => ({
    getUsers: vi.fn(),
    listCollections: vi.fn(),
    updateCollection: vi.fn((_id: number, _body: CollectionBody) =>
      Promise.resolve({} as Collection),
    ),
    dismissNotification: vi.fn((_id: string) => Promise.resolve({ ok: true })),
  }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      listCollections: () => listCollections(),
      updateCollection: (id: number, body: CollectionBody) =>
        updateCollection(id, body),
      dismissNotification: (id: string) => dismissNotification(id),
    },
  };
});

function user(over: Partial<User> = {}): User {
  return makeUser({ username: "u", slug: "u", ...over });
}

function row(over: Partial<Collection>): Collection {
  return {
    id: 1,
    name: "Picked for You",
    build: "per_person",
    enabled: true,
    placement: "both",
    placement_friends: "both",
    ...over,
  } as Collection;
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <WatchingAccountPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  getUsers.mockResolvedValue([
    user({ id: 1, user_type: "owner", username: "owner" }),
    user({ id: 2, username: "sarah" }),
    user({ id: 3, username: "mike" }),
  ]);
  listCollections.mockResolvedValue([row({})]);
});

// The button is in the DOM, disabled, until the collections query answers; a click before that does nothing.
async function enabledShelfButton() {
  const button = await screen.findByRole("button", { name: /off the Recommended shelf/i });
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

describe("rowsOnTheSharedShelf", () => {
  it("counts only enabled per-person rows that claim the friends' Recommended shelf", () => {
    const rows = [
      row({ id: 1, placement_friends: "both" }),
      row({ id: 2, placement_friends: "library" }),
      row({ id: 3, placement_friends: "home" }), // Home is already split by audience
      row({ id: 4, placement_friends: "off" }),
      row({ id: 5, build: "shared" }), // one collection everyone sees on purpose
      row({ id: 6, enabled: false }),
    ];

    expect(rowsOnTheSharedShelf(rows).map((r) => r.id)).toEqual([1, 2]);
  });
});

describe("WatchingAccountPage", () => {
  it("names who else is on the server without over-claiming a row count", async () => {
    // NOT "all 3 rows". The true count is rows x their resolved audience, which neither `others`
    // nor `others + 1` gets right once a row is audience="subset" or muted per-user — and a
    // confident wrong number is worse than a qualitative one.
    renderPage();

    // The h1 also says "everyone's rows", so scope to the explanatory copy.
    expect(await screen.findByText(/2 other people/i)).toBeInTheDocument();
    expect(screen.queryByText(/all 3 rows/i)).not.toBeInTheDocument();
  });

  it("says the shelf only clears on each row's next run", async () => {
    // `placement_friends` is next-run-only — a green tick with no
    // timing reads as "your shelf is clear now", which it is not.
    renderPage();
    await userEvent.click(await enabledShelfButton());

    expect(
      await screen.findByText(/plex keeps showing the rows until each is rebuilt/i),
    ).toBeInTheDocument();
  });

  it("says how many rows were saved before a failure, not that nothing changed", async () => {
    // The PATCHes are sequential, so "it failed" and "nothing changed" are different claims.
    listCollections.mockResolvedValue([
      row({ id: 1, name: "A" }),
      row({ id: 2, name: "B" }),
    ]);
    updateCollection
      .mockResolvedValueOnce({} as Collection)
      .mockRejectedValueOnce(new Error("boom"));
    renderPage();

    await userEvent.click(await enabledShelfButton());

    expect(await screen.findByText(/Changed 1 of 2/i)).toBeInTheDocument();
  });

  it("says before the click that a row with no Home screen placement stops showing", async () => {
    listCollections.mockResolvedValue([
      row({ id: 1, placement_friends: "both" }),
      row({ id: 2, placement_friends: "library" }),
    ]);
    renderPage();
    await enabledShelfButton();

    expect(
      screen.getByText(/1 of them is not on their Home screen, so everyone else stops seeing it/i),
    ).toBeInTheDocument();
  });

  it("counts from the rows the click started with once the list has refreshed", async () => {
    listCollections
      .mockResolvedValueOnce([row({ id: 1, name: "A" }), row({ id: 2, name: "B" })])
      .mockResolvedValue([row({ id: 1, placement_friends: "home" }), row({ id: 2, name: "B" })]);
    updateCollection.mockResolvedValueOnce({} as Collection).mockRejectedValueOnce(new Error("boom"));
    renderPage();

    await userEvent.click(await enabledShelfButton());

    // The list is read again, so the button now offers only the row that is left.
    expect(await screen.findByRole("button", { name: "Take the row off the Recommended shelf" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Changed 1 of 2 before it failed.");

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(3));
    expect(updateCollection).toHaveBeenLastCalledWith(2, { name: "B", placement_friends: "home" });
  });

  it("takes rows off the friends' shelf while leaving Home placement alone", async () => {
    listCollections.mockResolvedValue([
      row({ id: 1, name: "Picked for You", placement_friends: "both" }),
      row({ id: 2, name: "Hidden Gems", placement_friends: "library" }),
    ]);
    renderPage();

    await userEvent.click(await enabledShelfButton());

    await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(2));
    // The contract this page is responsible for: only `placement_friends` moves, and it drops the
    // LIBRARY half while keeping whatever Home setting the row already had. "both" keeps Home;
    // "library" had none, so it goes fully off.
    expect(updateCollection).toHaveBeenCalledWith(1, {
      name: "Picked for You",
      placement_friends: "home",
    });
    expect(updateCollection).toHaveBeenCalledWith(2, {
      name: "Hidden Gems",
      placement_friends: "off",
    });
  });

  it("names what the button changes and has no lone step number", async () => {
    renderPage();

    const button = await screen.findByRole("button", { name: /off the Recommended shelf/i });
    expect(button).not.toHaveTextContent(/do this for me/i);
    expect(screen.queryByText(/^1$/)).not.toBeInTheDocument();
  });

  it("offers nothing to do when no row is on the friends' shelf", async () => {
    listCollections.mockResolvedValue([row({ placement_friends: "home" })]);
    renderPage();

    // Wait for the ANSWER, not just for the button to exist. This used to await the button and then
    // assert the copy synchronously — but the button is in the DOM (and disabled) from the first
    // render, so both assertions were satisfied while the query was still pending, by the very bug
    // this file now covers: "Already done" was rendered before anything had been checked. The test
    // passed BECAUSE of the defect, which is why it never caught it.
    expect(await screen.findByText(/already done/i)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /off the Recommended shelf/i }),
    ).toBeDisabled();
  });

  it("scrolls the transfer step into view when it appears", async () => {
    // It mounts below the fold, so without this "Set it up" reads as having done nothing.
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /set it up/i }),
    );

    expect(
      await screen.findByRole("heading", {
        name: /set up the watching account/i,
      }),
    ).toBeInTheDocument();
    expect(scrollIntoView).toHaveBeenCalled();
  });

  it("retires BOTH surfaces — this one is a decision about the fact, not about an alert", async () => {
    // The bell and the inline note dismiss independently by design. "Leave it — I don't mind seeing
    // them" is the one place that means "stop telling me at all", so it has to cover both.
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /^dismiss$/i }),
    );

    await waitFor(() =>
      expect(dismissNotification).toHaveBeenCalledWith("owner-sees-all-rows"),
    );
    await waitFor(() =>
      expect(dismissNotification).toHaveBeenCalledWith(
        "owner-sees-all-rows-note",
      ),
    );
  });
});

describe("WatchingAccountPage when dismissing fails", () => {
  it("says so instead of looking as if the button was never pressed", async () => {
    dismissNotification.mockResolvedValueOnce({ ok: true }).mockRejectedValueOnce(new Error("boom"));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: /^dismiss$/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t save that. Try again.");
    expect(screen.getByRole("button", { name: /^dismiss$/i })).toBeEnabled();
  });
});

describe("WatchingAccountPage when the collections query has not answered", () => {
  it("does not claim the shelf is already clear while it is still loading", async () => {
    // `data ?? []` made an unanswered query indistinguishable from a genuinely clean server, so the
    // page asserted "Already done" before it had checked anything. This is the same class as the
    // privacy claim the page exists to explain — the one screen that must never over-claim.
    listCollections.mockReturnValue(new Promise(() => {})); // never resolves

    renderPage();

    expect(await screen.findByText(/checking/i)).toBeInTheDocument();
    expect(screen.queryByText(/already done/i)).not.toBeInTheDocument();
  });

  it("says it could not check when the query fails, and does not claim done", async () => {
    listCollections.mockRejectedValue(new Error("network"));

    renderPage();

    expect(await screen.findByText(/couldn.t check/i)).toBeInTheDocument();
    expect(screen.queryByText(/already done/i)).not.toBeInTheDocument();
  });

  it("keeps the fix disabled until it knows there is something to fix", async () => {
    listCollections.mockRejectedValue(new Error("network"));

    renderPage();
    await screen.findByText(/couldn.t check/i);

    expect(
      screen.getByRole("button", { name: /off the Recommended shelf/i }),
    ).toBeDisabled();
  });

  it("reads the rows again from Try again", async () => {
    listCollections.mockRejectedValueOnce(new Error("network"));
    renderPage();
    await screen.findByText(/couldn.t check/i);

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await enabledShelfButton();
  });

  it("still says already done when the server really is clear", async () => {
    listCollections.mockResolvedValue([row({ placement_friends: "home" })]);

    renderPage();

    expect(await screen.findByText(/already done/i)).toBeInTheDocument();
  });
});

/** The deep link the Users page uses. The guide is what you read once; the tool is what you come
 *  back for, so pressing "Watching account" has to land on the tool rather than the explainer. */
describe("WatchingAccountPage opened with ?setup=1", () => {
  function renderAt(path: string) {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <WatchingAccountPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("opens straight on the transfer step", async () => {
    renderAt("/watching-account?setup=1");

    expect(
      await screen.findByRole("heading", {
        name: /set up the watching account/i,
      }),
    ).toBeInTheDocument();
  });

  it("still starts on the guide without it", async () => {
    renderAt("/watching-account");

    expect(
      await screen.findByRole("heading", { name: /you see everyone/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: /set up the watching account/i }),
    ).not.toBeInTheDocument();
  });
});

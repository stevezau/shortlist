import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DangerZoneSection } from "@/components/settings/danger-zone-section";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { describeChange } from "@/lib/describe-change";
import type { PlexServer } from "@/lib/types";
import { ReplaceServerPage } from "@/pages/replace-server";

const { getServers, replaceServer, getSession } = vi.hoisted(() => ({
  getServers: vi.fn(),
  replaceServer: vi.fn(),
  getSession: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getServers: () => getServers(),
      replaceServer: (body: unknown) => replaceServer(body),
      getSession: () => getSession(),
    },
  };
});

function server(name: string, over: Partial<PlexServer> = {}): PlexServer {
  return {
    name,
    machine_id: name,
    owned: true,
    linked: false,
    version: "1.43.3",
    connections: [
      { uri: `http://${name}-down:32400`, local: false, relay: false, ok: false },
      { uri: `http://${name}:32400`, local: true, relay: false, ok: true },
    ],
    ...over,
  };
}

const PLAN = {
  dry_run: true,
  libraries_missing: [] as string[],
  rows_switched_off: [] as string[],
  rows_off: 0,
  people_without_access: [] as string[],
};

function renderWith(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{element}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const connectButton = () => screen.getByRole("button", { name: "Connect this server" });

describe("ReplaceServerPage", () => {
  beforeEach(() => {
    getServers.mockReset();
    replaceServer.mockReset().mockResolvedValue(PLAN);
    getSession.mockReset().mockResolvedValue({ authenticated: true, account_id: 7 });
  });

  it("offers only owned servers that are not linked, and previews the first one's working address", async () => {
    getServers.mockResolvedValue([
      server("old", { linked: true }),
      server("friends", { owned: false }),
      server("new"),
    ]);
    renderWith(<ReplaceServerPage />);

    expect(await screen.findByText("Every library your rows use is on this server.")).toBeInTheDocument();
    expect(screen.getAllByRole("radio")).toHaveLength(1);
    expect(screen.getByRole("radio", { name: /new/ })).toBeChecked();
    expect(screen.getByLabelText("Server address")).toHaveValue("http://new:32400");
    expect(replaceServer).toHaveBeenCalledExactlyOnceWith({
      plex_url: "http://new:32400",
      machine_id: "new",
      owner_account_id: 7,
      dry_run: true,
    });
  });

  it("names the missing libraries, the rows, the people and the rows already off", async () => {
    getServers.mockResolvedValue([server("new")]);
    replaceServer.mockResolvedValue({
      ...PLAN,
      libraries_missing: ["4K Movies"],
      rows_switched_off: ["Weekend 4K"],
      rows_off: 4,
      people_without_access: ["ann", "bob", "cat"],
    });
    renderWith(<ReplaceServerPage />);

    expect(
      await screen.findByText("Not on this server: 4K Movies. These rows will be switched off: Weekend 4K."),
    ).toBeInTheDocument();
    expect(screen.getByText(/3 people can.t open this server yet: ann, bob, cat\./)).toBeInTheDocument();
    expect(screen.getByText("4 rows are already off. Turn them on under Rows afterwards.")).toBeInTheDocument();
  });

  it("previews again once an edited address is left, and locks the button until then", async () => {
    getServers.mockResolvedValue([server("new")]);
    renderWith(<ReplaceServerPage />);
    await screen.findByText("Every library your rows use is on this server.");

    const field = screen.getByLabelText("Server address");
    await userEvent.clear(field);
    await userEvent.type(field, "http://10.0.0.5:32400");
    expect(connectButton()).toBeDisabled();
    expect(replaceServer).toHaveBeenCalledTimes(1);

    await userEvent.tab();
    expect(replaceServer).toHaveBeenLastCalledWith(
      expect.objectContaining({ plex_url: "http://10.0.0.5:32400", dry_run: true }),
    );
  });

  it("connects the chosen server and says so", async () => {
    getServers.mockResolvedValue([server("new"), server("other")]);
    renderWith(<ReplaceServerPage />);
    await userEvent.click(await screen.findByRole("radio", { name: /other/ }));
    await screen.findByText("Every library your rows use is on this server.");
    await userEvent.click(connectButton());

    expect(await screen.findByText("Connected to other. Your rows are built on the next run.")).toBeInTheDocument();
    expect(replaceServer).toHaveBeenLastCalledWith({
      plex_url: "http://other:32400",
      machine_id: "other",
      owner_account_id: 7,
      dry_run: false,
    });
    expect(screen.getByRole("link", { name: "Go to Rows" })).toHaveAttribute("href", "/rows");
    expect(screen.getByRole("link", { name: "Go to dashboard" })).toHaveAttribute("href", "/");
  });

  it.each([
    ["were already off", { rows_off: 2 }],
    ["are switched off", { rows_switched_off: ["Weekend 4K"] }],
  ])("says to turn rows on when some %s", async (_case, lost) => {
    getServers.mockResolvedValue([server("new")]);
    replaceServer.mockResolvedValue({ ...PLAN, ...lost });
    renderWith(<ReplaceServerPage />);
    await screen.findByRole("button", { name: "Connect this server" });
    await vi.waitFor(() => expect(connectButton()).toBeEnabled());
    await userEvent.click(connectButton());

    expect(
      await screen.findByText("Connected to new. Your rows are built on the next run. Turn on any that are off under Rows."),
    ).toBeInTheDocument();
  });

  it("shows why the server refused", async () => {
    getServers.mockResolvedValue([server("new")]);
    replaceServer.mockImplementation((body: { dry_run: boolean }) =>
      body.dry_run ? Promise.resolve(PLAN) : Promise.reject(new ApiError(409, "Shortlist is busy.")),
    );
    renderWith(<ReplaceServerPage />);
    await screen.findByText("Every library your rows use is on this server.");
    await userEvent.click(connectButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("Shortlist is busy.");
    expect(connectButton()).toBeEnabled();
  });

  it("says what to do when there is no other server, and asks again", async () => {
    getServers.mockResolvedValue([server("old", { linked: true })]);
    renderWith(<ReplaceServerPage />);

    expect(await screen.findByText(/Plex lists no other server that you own/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(getServers).toHaveBeenCalledTimes(2);
    expect(replaceServer).not.toHaveBeenCalled();
  });

  it("offers Plex sign-in when the server list can't be read", async () => {
    getServers.mockRejectedValue(new ApiError(502, "plex.tv returned HTTP 401"));
    renderWith(<ReplaceServerPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent("plex.tv returned HTTP 401");
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
  });
});

describe("links to it", () => {
  it("is offered in the Danger zone", () => {
    renderWith(<DangerZoneSection />);
    expect(screen.getByRole("link", { name: "Connect a replacement…" })).toHaveAttribute(
      "href",
      "/settings/replace-server",
    );
  });

  it("is recorded in the event log in words", () => {
    const event = {
      id: 1,
      ts: "2026-12-27T00:00:00+00:00",
      level: "info",
      scope: "system.server_replaced",
      message: { rows_switched_off: ["Weekend 4K"], libraries_missing: ["4K Movies"] },
    };
    expect(describeChange(event)).toEqual({
      who: "Whole server",
      what: "Plex server replaced",
      change: "Switched off Weekend 4K; not on the new server: 4K Movies",
    });
  });
});

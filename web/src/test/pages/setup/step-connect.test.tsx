import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { PlexServer, ProbeResult } from "@/lib/types";
import { StepConnect } from "@/pages/setup/step-connect";

const UNREACHABLE = "https://192-168-1-10.hash.plex.direct:32400";

const { getSession, getServers, setupProbe, setupLink } = vi.hoisted(() => ({
  getSession: vi.fn(() =>
    Promise.resolve({ authenticated: true, login_required: true }),
  ),
  getServers: vi.fn(),
  // Never resolves by default: the mutation stays "pending", so a test that doesn't care about the
  // result can assert it fired without the component trying to render a full ProbeResult. Typed
  // Promise<ProbeResult> (not <never>) so a test that DOES care can `mockResolvedValue` a real one.
  setupProbe: vi.fn(
    (_body: { plex_url: string }) => new Promise<ProbeResult>(() => {}),
  ),
  setupLink: vi.fn((_body: unknown) => Promise.resolve()),
}));

vi.mock("@/components/plex-pin-button", () => ({
  PlexPinButton: ({ onLinked }: { onLinked: () => void }) => (
    <button type="button" onClick={onLinked}>
      Sign in again
    </button>
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getSession: () => getSession(),
      getServers: () => getServers(),
      setupProbe: (body: { plex_url: string }) => setupProbe(body),
      setupLink: (body: unknown) => setupLink(body),
    },
  };
});

function serverWith(connections: PlexServer["connections"]): PlexServer {
  return {
    name: "Home Server",
    machine_id: "m1",
    owned: true,
    linked: false,
    version: "1.43.3",
    connections,
  };
}

const RESULT: ProbeResult = {
  checks: {
    pms_version: { ok: true, message: "1.43.3", value: "1.43.3" },
    plex_pass: { ok: true, message: "Plex Pass is active" },
    libraries: { ok: true, message: "1 library found" },
  },
  machine_id: "m1",
  server_name: "Home Server",
  owner_account_id: 42,
  libraries: [{ key: 1, title: "Movies", type: "movie", count: 120 }],
};
function renderStep() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StepConnect
          data={{ linked: false }}
          update={vi.fn()}
          next={vi.fn()}
          complete={vi.fn()}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("StepConnect", () => {
  beforeEach(() => {
    getServers.mockReset();
    // Reset, not clear: a `mockResolvedValue` from one test must not answer the next one's probe.
    setupProbe.mockReset();
  });

  it("lets the owner select an unreachable address, which fills the URL and runs one check", async () => {
    getServers.mockResolvedValue([
      serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: false }]),
    ]);
    renderStep();

    const addressButton = await screen.findByRole("button", {
      name: /192-168-1-10/i,
    });
    await userEvent.click(addressButton);

    // Clicking populates the editable URL field even though discovery couldn't reach it...
    expect(screen.getByLabelText(/Plex server URL/i)).toHaveValue(UNREACHABLE);
    // ...and runs the real check for that address exactly once.
    await waitFor(() =>
      expect(setupProbe).toHaveBeenCalledWith({ plex_url: UNREACHABLE }),
    );
    expect(setupProbe).toHaveBeenCalledTimes(1);
  });

  it("does not auto-check a manually typed address (not in the discovered list)", async () => {
    // No reachable address, so nothing is preselected and nothing auto-probes on load.
    getServers.mockResolvedValue([
      serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: false }]),
    ]);
    renderStep();
    await screen.findByRole("button", { name: /192-168-1-10/i });

    await userEvent.type(
      screen.getByLabelText(/Plex server URL/i),
      "http://192.168.5.5:32400",
    );

    expect(setupProbe).not.toHaveBeenCalled(); // typed addresses wait for the Run checks button
  });

  it("renders a probe result's libraries (numeric keys) and links using its fields", async () => {
    // plexapi casts a Plex section's key to an int, and the probe passes it through unstringified —
    // `key: 1`, not `key: "1"`. Nothing rendered a resolved ProbeResult before this test; it's the
    // regression guard for that shape (a hand-written type used to claim `key: string`).
    getServers.mockResolvedValue([
      serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: true }]),
    ]);
    setupProbe.mockResolvedValue({
      ...RESULT,
      libraries: [...RESULT.libraries, { key: 2, title: "TV Shows", type: "show", count: 30 }],
    });
    renderStep();

    // The discovered address is reachable, so the deep check auto-runs.
    await waitFor(() => expect(setupProbe).toHaveBeenCalledTimes(1));
    expect(
      await screen.findByText(
        /2 libraries: Movies \(120 movies\), TV Shows \(30 shows\)/i,
      ),
    ).toBeInTheDocument();

    await userEvent.click(
      await screen.findByRole("button", { name: /Link this server/i }),
    );

    expect(setupLink).toHaveBeenCalledWith({
      plex_url: UNREACHABLE,
      machine_id: "m1",
      server_name: "Home Server",
      owner_account_id: 42,
    });
  });

  it("says a failed check in its own words and offers no Link", async () => {
    getServers.mockResolvedValue([serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: true }])]);
    setupProbe.mockResolvedValue({
      ...RESULT,
      checks: { ...RESULT.checks, libraries: { ok: false, message: "No movie/show libraries found" } },
      libraries: [],
    });
    renderStep();

    expect(await screen.findByText("No movie/show libraries found")).toHaveClass("text-destructive-text");
    expect(screen.queryByRole("button", { name: /Link this server/i })).not.toBeInTheDocument();
  });

  it("counts one library and one title in the singular", async () => {
    getServers.mockResolvedValue([serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: true }])]);
    setupProbe.mockResolvedValue({ ...RESULT, libraries: [{ key: 1, title: "Movies", type: "movie", count: 1 }] });
    renderStep();

    expect(await screen.findByText(/1 library: Movies \(1 movie\)$/)).toBeInTheDocument();
  });

  it("keeps the URL field and Run checks behind Server address, and Link as the only action", async () => {
    getServers.mockResolvedValue([
      serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: true }]),
    ]);
    setupProbe.mockResolvedValue(RESULT);
    renderStep();
    const link = await screen.findByRole("button", { name: /Link this server/i });

    const advanced = screen.getByText("Server address").closest("details");
    expect(advanced).not.toHaveAttribute("open");
    expect(advanced).toContainElement(screen.getByLabelText(/Plex server URL/i));
    // `hidden`: the section is closed, so what it holds is not in the accessible tree.
    expect(advanced).toContainElement(screen.getByRole("button", { name: "Run checks", hidden: true }));
    expect(advanced).not.toContainElement(link);
  });

  it("opens Server address by itself when no discovered address answered", async () => {
    getServers.mockResolvedValue([
      serverWith([{ uri: UNREACHABLE, local: true, relay: false, ok: false }]),
    ]);
    renderStep();
    await screen.findByRole("button", { name: /192-168-1-10/i });
    expect(screen.getByText("Server address").closest("details")).toHaveAttribute("open");
  });
});

const OWN = "http://10.0.0.2:32400";
const SHARED = "http://10.0.0.9:32400";
const TYPED = "http://10.0.0.7:32400";

function sharedServer(ok: boolean): PlexServer {
  return {
    ...serverWith([{ uri: SHARED, local: false, relay: false, ok }]),
    name: "Friend Server",
    machine_id: "m2",
    owned: false,
  };
}

function ownServer(ok: boolean): PlexServer {
  return serverWith([{ uri: OWN, local: true, relay: false, ok }]);
}

const urlField = () => screen.getByLabelText(/Plex server URL/i);
const linkButton = () => screen.queryByRole("button", { name: /Link this server/i });

async function typeAddress(address: string) {
  await userEvent.clear(urlField());
  await userEvent.type(urlField(), address);
}

describe("StepConnect with a server shared by someone else", () => {
  beforeEach(() => {
    getServers.mockReset();
    setupProbe.mockReset();
    setupProbe.mockReturnValue(new Promise(() => {}));
  });

  it("chooses and checks only the owner's own address", async () => {
    getServers.mockResolvedValue([sharedServer(true), ownServer(true)]);
    renderStep();

    await waitFor(() => expect(setupProbe).toHaveBeenCalledWith({ plex_url: OWN }));
    expect(setupProbe).toHaveBeenCalledTimes(1);
    expect(urlField()).toHaveValue(OWN);
    expect(screen.getByRole("button", { name: /10\.0\.0\.9/ })).toBeDisabled();
  });

  it("checks nothing and opens Server address when only the shared server answered", async () => {
    getServers.mockResolvedValue([sharedServer(true), ownServer(false)]);
    renderStep();
    await screen.findByRole("button", { name: /10\.0\.0\.9/ });

    expect(screen.getByText("Server address").closest("details")).toHaveAttribute("open");
    expect(urlField()).toHaveValue("");
    expect(setupProbe).not.toHaveBeenCalled();
  });
});

describe("StepConnect after the address changes", () => {
  beforeEach(() => {
    getServers.mockReset();
    getServers.mockResolvedValue([ownServer(true)]);
    setupProbe.mockReset();
    setupProbe.mockResolvedValue(RESULT);
    setupLink.mockClear();
  });

  it("offers no link until the new address is checked, then links that one", async () => {
    renderStep();
    await screen.findByRole("button", { name: /Link this server/i });

    await typeAddress(TYPED);
    expect(linkButton()).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Run checks" }));
    await userEvent.click(await screen.findByRole("button", { name: /Link this server/i }));

    expect(setupLink).toHaveBeenCalledWith(expect.objectContaining({ plex_url: TYPED }));
  });

  it("checks a discovered address again after a typed one was checked", async () => {
    renderStep();
    await screen.findByRole("button", { name: /Link this server/i });
    await typeAddress(TYPED);
    await userEvent.click(screen.getByRole("button", { name: "Run checks" }));
    await screen.findByRole("button", { name: /Link this server/i });

    await userEvent.click(screen.getByRole("button", { name: /10\.0\.0\.2/ }));

    await waitFor(() => expect(setupProbe).toHaveBeenCalledTimes(3));
    expect(setupProbe).toHaveBeenLastCalledWith({ plex_url: OWN });
  });
});

describe("StepConnect when a check fails", () => {
  beforeEach(() => {
    getServers.mockReset();
    getServers.mockResolvedValue([ownServer(true)]);
    setupProbe.mockReset();
  });

  it("offers Re-run checks beside a failed check, outside the closed section", async () => {
    setupProbe.mockResolvedValue({
      ...RESULT,
      checks: { ...RESULT.checks, plex_pass: { ok: false, message: "No Plex Pass" } },
    });
    renderStep();
    const rerun = await screen.findByRole("button", { name: "Re-run checks" });
    expect(screen.getByText("Server address").closest("details")).not.toContainElement(rerun);

    await userEvent.click(rerun);

    await waitFor(() => expect(setupProbe).toHaveBeenCalledTimes(2));
  });

  it("offers Re-run checks under a check that errored", async () => {
    setupProbe.mockRejectedValue(new ApiError(502, "That server didn’t answer."));
    renderStep();

    await userEvent.click(await screen.findByRole("button", { name: "Re-run checks" }));

    await waitFor(() => expect(setupProbe).toHaveBeenCalledTimes(2));
  });

  it("checks again by itself after signing in again", async () => {
    setupProbe.mockRejectedValueOnce(new ApiError(409, "Sign in again."));
    setupProbe.mockResolvedValue(RESULT);
    renderStep();

    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Sign in again" }));

    expect(await screen.findByRole("button", { name: /Link this server/i })).toBeInTheDocument();
  });
});

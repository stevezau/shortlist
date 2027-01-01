import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { AssistantGrant, AssistantStatus } from "@/lib/types";
import { AssistantAccessPage } from "@/pages/assistant-access";

const { getAssistantStatus, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant, saveAssistantAddress } = vi.hoisted(() => ({
  getAssistantStatus: vi.fn(), saveAssistantAddress: vi.fn(), getAssistantGrants: vi.fn(),
  createAssistantGrant: vi.fn(), updateAssistantGrant: vi.fn(),
  issueAssistantCredential: vi.fn(), revokeAssistantGrant: vi.fn(), removeAssistantGrant: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, getAssistantStatus, saveAssistantAddress, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant } };
});

const status: AssistantStatus = {
  enabled: true, address: "https://shortlist.example", resource: "https://shortlist.example/mcp", sign_in: true,
  set_by_container: false, configuration_error: null,
};
const off: AssistantStatus = { ...status, enabled: false, address: null, resource: null, sign_in: false };
const atHome: AssistantStatus = {
  ...status, address: "http://192.168.1.20:5959", resource: "http://192.168.1.20:5959/mcp", sign_in: false,
};
/** A year off, so a connection in these tests never runs out. */
const nextYear = () => new Date(Date.now() + 365 * 86_400_000).toISOString();
function grant(overrides: Partial<AssistantGrant> = {}): AssistantGrant {
  return {
    id: "old-grant", owner_account_id: 1, client_id: "old-client", name: "Earlier assistant",
    access_role: "view", capabilities: ["instance.read"],
    revision: 4, expires_at: nextYear(),
    full_management: false,
    created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", revoked_at: null, last_used_at: null,
    local_credential_count: 0,
    ...overrides,
  };
}
function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter><AssistantAccessPage /></MemoryRouter></QueryClientProvider>);
  return client;
}

describe("simple assistant owner access", () => {
  afterEach(() => { vi.useRealTimers(); });
  beforeEach(() => {
    for (const mock of [getAssistantStatus, saveAssistantAddress, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant]) mock.mockReset();
    issueAssistantCredential.mockResolvedValue({ credential: "shla_made-up", expires_at: nextYear() });
    getAssistantStatus.mockResolvedValue(status);
    getAssistantGrants.mockResolvedValue([grant()]);
    createAssistantGrant.mockResolvedValue(grant());
    updateAssistantGrant.mockResolvedValue(grant());
  });

  it("turns on at the address the browser has open, then offers the first app", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(off);
    getAssistantGrants.mockResolvedValue([]);
    saveAssistantAddress.mockResolvedValue(atHome);
    renderPage();
    expect(await screen.findByLabelText("Shortlist’s address")).toHaveValue(window.location.origin);
    expect(getAssistantGrants).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Turn on" }));
    expect(saveAssistantAddress).toHaveBeenCalledWith(window.location.origin, expect.anything());
    expect(await screen.findByRole("heading", { name: "Connect an app" })).toBeVisible();
    expect(screen.getByText("http://192.168.1.20:5959/mcp")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Close" })).not.toBeInTheDocument();
  });

  it("shows why an address was refused, and forgets it once the address is edited", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(off);
    saveAssistantAddress.mockRejectedValue(new ApiError(422, "Use an https:// address."));
    renderPage();
    const address = await screen.findByLabelText("Shortlist’s address");
    await user.clear(address);
    await user.type(address, "http://films.example.com");
    await user.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Use an https:// address.");
    await user.type(address, "/");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says who can connect at a plain http address, and nothing at an https one", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(off);
    renderPage();
    const address = await screen.findByLabelText("Shortlist’s address");
    expect(screen.getByText(/Only apps on this machine/)).toBeVisible();
    await user.clear(address);
    await user.type(address, "http://192.168.1.20:5959");
    expect(address).toHaveAccessibleDescription(/home network can connect with a key, which is sent without encryption/);
    await user.clear(address);
    await user.type(address, "https://films.example.com");
    expect(address).not.toHaveAccessibleDescription();
  });

  it("sends the owner to the container settings when those hold a wrong address", async () => {
    getAssistantStatus.mockResolvedValue({ ...off, set_by_container: true, configuration_error: "It must end with /mcp." });
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("It must end with /mcp.");
    expect(screen.getByText(/Correct SHORTLIST_MCP_URL/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
  });

  it("does not offer to change an address the container sets", async () => {
    getAssistantStatus.mockResolvedValue({ ...status, set_by_container: true });
    renderPage();
    expect(await screen.findByText(/Set by SHORTLIST_MCP_URL/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Change address" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn off" })).not.toBeInTheDocument();
  });

  it("moves the address and says what connected apps need", async () => {
    const user = userEvent.setup();
    saveAssistantAddress.mockResolvedValue(atHome);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Change address" }));
    const address = screen.getByLabelText("Shortlist’s address");
    expect(address).toHaveValue("https://shortlist.example");
    await user.clear(address);
    await user.type(address, "http://192.168.1.20:5959");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Give each connected app the new address.");
    expect(screen.getByText("http://192.168.1.20:5959/mcp")).toBeVisible();
  });

  it("turns off only once confirmed", async () => {
    const user = userEvent.setup();
    saveAssistantAddress.mockResolvedValue(off);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Turn off" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off AI assistants?" });
    expect(saveAssistantAddress).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Turn off" }));
    expect(saveAssistantAddress).toHaveBeenCalledWith("", expect.anything());
    expect(await screen.findByRole("button", { name: "Turn on" })).toBeVisible();
  });

  it("gives a command that signs in through the browser, and makes no connection itself", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect an app" }));
    expect(screen.getByText(/claude mcp add --transport http --scope user shortlist "https:\/\/shortlist\.example\/mcp"/)).toHaveTextContent("claude mcp login shortlist");
    await user.click(screen.getByRole("button", { name: "Codex" }));
    expect(screen.getByText('codex mcp add shortlist --url "https://shortlist.example/mcp"')).toBeVisible();
    expect(createAssistantGrant).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("heading", { name: "Connect an app" })).not.toBeInTheDocument();
  });

  it("makes a key on the home network and keeps it on screen when the first connection arrives", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    getAssistantGrants.mockResolvedValueOnce([]).mockResolvedValue([grant({ name: "Claude Code" })]);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Create key" }));
    expect(await screen.findByText(/--header "Authorization: Bearer shla_made-up"/)).toBeVisible();
    expect(createAssistantGrant).toHaveBeenCalledWith({
      client_id: expect.stringMatching(/^local-/), name: "Claude Code", access_role: "manage",
    });
    expect(await screen.findByRole("heading", { name: "Claude Code" })).toBeVisible();
    expect(screen.getByText(/shla_made-up/)).toBeVisible();
  });

  it("keeps a new key on screen when a refresh fails, and while another app is looked at", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    getAssistantGrants.mockResolvedValueOnce([]).mockRejectedValue(new Error("offline"));
    const client = renderPage();
    await user.click(await screen.findByRole("button", { name: "Create key" }));
    expect(await screen.findByText(/shla_made-up/)).toBeVisible();
    await waitFor(() => expect(client.getQueryState(queryKeys.assistantGrants)?.status).toBe("error"));
    getAssistantStatus.mockRejectedValue(new Error("offline"));
    await client.invalidateQueries({ queryKey: queryKeys.assistantStatus });
    await waitFor(() => expect(client.getQueryState(queryKeys.assistantStatus)?.status).toBe("error"));
    expect(screen.getByText(/shla_made-up/)).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Codex" }));
    expect(screen.getByText(/shla_made-up/)).not.toBeVisible();
    await user.click(screen.getByRole("button", { name: "Claude Code" }));
    expect(screen.getByText(/shla_made-up/)).toBeVisible();
    expect(createAssistantGrant).toHaveBeenCalledOnce();
  });

  it("shows an app that signed in from another tab, without a reload", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    getAssistantGrants.mockResolvedValueOnce([]).mockResolvedValue([grant({ name: "Codex on the desk" })]);
    renderPage();
    expect(await screen.findByRole("heading", { name: "Connect an app" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Codex on the desk" })).not.toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(await screen.findByRole("heading", { name: "Codex on the desk" })).toBeVisible();
  });

  it("gives Codex its settings, with only the access that was chosen", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect an app" }));
    await user.click(screen.getByRole("button", { name: "Codex" }));
    await user.click(screen.getByRole("radio", { name: /View only/ }));
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByText(/http_headers = \{ Authorization = "Bearer shla_made-up" \}/)).toHaveTextContent('url = "http://192.168.1.20:5959/mcp"');
    expect(createAssistantGrant).toHaveBeenCalledWith(expect.objectContaining({ name: "Codex", access_role: "view" }));
  });

  it("names another app and gives it the address and the key apart", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect an app" }));
    await user.click(screen.getByRole("button", { name: "Another app" }));
    expect(screen.getByRole("button", { name: "Create key" })).toBeDisabled();
    await user.type(screen.getByLabelText("App name"), "Desk assistant");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByRole("button", { name: "Copy address" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Copy key" })).toBeVisible();
    expect(createAssistantGrant).toHaveBeenCalledWith(expect.objectContaining({ name: "Desk assistant" }));
  });

  it("makes one connection when its key fails and is asked for again", async () => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    issueAssistantCredential.mockRejectedValueOnce(new ApiError(500, "The server said no."));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect an app" }));
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The server said no.");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/shla_made-up/)).toBeVisible();
    expect(createAssistantGrant).toHaveBeenCalledOnce();
  });

  it.each(["Claude", "ChatGPT"])("says %s needs an https address, and gives it one that is", async (app) => {
    const user = userEvent.setup();
    getAssistantStatus.mockResolvedValue(atHome);
    getAssistantGrants.mockResolvedValue([]);
    saveAssistantAddress.mockResolvedValue(status);
    renderPage();
    await user.click(await screen.findByRole("button", { name: app }));
    expect(screen.getByText(new RegExp(`${app} connects over the internet`))).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create key" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change address" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("button", { name: "Copy address" })).toBeVisible();
  });

  it("leaves a connection unchanged until its new role is saved against the revision", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText(/^View only\./)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Change access" }));
    expect(screen.getByRole("radio", { name: /View only/ })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(updateAssistantGrant).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Change access" }));
    await user.click(screen.getByRole("radio", { name: /Manage Shortlist/ }));
    await user.click(screen.getByRole("button", { name: "Save access" }));
    await waitFor(() => expect(updateAssistantGrant).toHaveBeenCalledWith("old-grant", { expected_revision: 4, access_role: "manage" }));
  });

  it("truthfully labels OAuth-limited Manage and allows deliberate same-role restoration", async () => {
    const user = userEvent.setup();
    getAssistantGrants.mockResolvedValue([grant({ access_role: "manage", capabilities: ["instance.read"], full_management: false })]);
    renderPage();
    expect(await screen.findByText(/Manage Shortlist, limited to what the app asked for/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Change access" }));
    expect(screen.getByRole("button", { name: "Save access" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Save access" }));
    await waitFor(() => expect(updateAssistantGrant).toHaveBeenCalledWith("old-grant", { expected_revision: 4, access_role: "manage" }));
  });

  it("says so when the one-time key cannot be copied", async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    getAssistantGrants.mockResolvedValue([grant({ access_role: "manage" })]);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New key" }));
    await user.click(await screen.findByRole("button", { name: "Copy key" }));
    expect(await screen.findByRole("button", { name: "Couldn’t copy" })).toBeVisible();
  });

  it.each([
    [1, "1 key"],
    [2, "2 keys"],
  ])("counts %d keys in words that agree", async (count, shown) => {
    getAssistantGrants.mockResolvedValue([grant({ local_credential_count: count })]);
    renderPage();
    expect(await screen.findByText(shown)).toBeVisible();
  });

  it("makes one key however fast the button is pressed again", async () => {
    const user = userEvent.setup();
    issueAssistantCredential.mockReturnValue(new Promise(() => {}));
    getAssistantGrants.mockResolvedValue([grant({ access_role: "manage" })]);
    renderPage();
    const button = await screen.findByRole("button", { name: "New key" });
    await user.click(button);
    await user.click(button);
    expect(button).toBeDisabled();
    expect(issueAssistantCredential).toHaveBeenCalledOnce();
  });

  it("creates a connection over plain HTTP, where browsers hide randomUUID", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    getAssistantStatus.mockResolvedValue(atHome);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect an app" }));
    await user.click(screen.getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(createAssistantGrant).toHaveBeenCalledWith(
      expect.objectContaining({ client_id: expect.stringMatching(/^local-[0-9a-f]{32}$/) }),
    ));
    vi.unstubAllGlobals();
  });

  it.each([
    ["Disconnect", "Disconnect", revokeAssistantGrant, {}],
    ["Remove", "Remove connection", removeAssistantGrant, { revoked_at: "2026-12-01T00:00:00Z" }],
  ])("shows a failed %s inside its dialog, and not the next time it opens", async (open, confirm, call, patch) => {
    const user = userEvent.setup();
    call.mockRejectedValue(new ApiError(500, "The server said no."));
    getAssistantGrants.mockResolvedValue([grant(patch)]);
    renderPage();
    await user.click(await screen.findByRole("button", { name: open }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: confirm }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The server said no.");

    await user.click(within(dialog).getByRole("button", { name: "Keep connection" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: open }));
    expect(within(await screen.findByRole("dialog")).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("disconnects the connection whose button was pressed, and only once confirmed", async () => {
    const user = userEvent.setup();
    revokeAssistantGrant.mockResolvedValue(undefined);
    getAssistantGrants.mockResolvedValue([grant(), grant({ id: "second-grant", name: "Second assistant" })]);
    renderPage();
    const card = (await screen.findByRole("heading", { name: "Second assistant" })).closest("article")!;
    await user.click(within(card).getByRole("button", { name: "Disconnect" }));
    const dialog = await screen.findByRole("dialog", { name: "Disconnect Second assistant?" });
    expect(revokeAssistantGrant).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "Disconnect" }));

    await waitFor(() => expect(revokeAssistantGrant).toHaveBeenCalledExactlyOnceWith("second-grant"));
  });

  it("disconnects an expired connection, saying it has no access left, so it can then be removed", async () => {
    const user = userEvent.setup();
    revokeAssistantGrant.mockResolvedValue(undefined);
    getAssistantGrants.mockResolvedValue([grant({ expires_at: "2026-01-01T00:00:00Z" })]);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Disconnect" }));
    const dialog = await screen.findByRole("dialog", { name: "Disconnect Earlier assistant?" });
    expect(dialog).toHaveTextContent("It has expired, so it has no access now.");
    getAssistantGrants.mockResolvedValue([grant({ expires_at: "2026-01-01T00:00:00Z", revoked_at: "2026-12-01T00:00:00Z" })]);

    await user.click(within(dialog).getByRole("button", { name: "Disconnect" }));

    expect(await screen.findByRole("button", { name: "Remove" })).toBeVisible();
    expect(revokeAssistantGrant).toHaveBeenCalledExactlyOnceWith("old-grant");
  });

  it("asks for a reload when the connection changed elsewhere, and reads it again", async () => {
    const user = userEvent.setup();
    updateAssistantGrant.mockRejectedValue(new ApiError(409, "revision conflict"));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Change access" }));
    await user.click(screen.getByRole("radio", { name: /Manage Shortlist/ }));
    await user.click(screen.getByRole("button", { name: "Save access" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This connection changed elsewhere.");
    getAssistantGrants.mockResolvedValue([grant({ name: "Renamed elsewhere", revision: 5 })]);

    await user.click(screen.getByRole("button", { name: "Reload connection" }));

    expect(await screen.findByRole("heading", { name: "Renamed elsewhere" })).toBeInTheDocument();
  });

  it("labels a connection Expired and offers only what still works", async () => {
    getAssistantGrants.mockResolvedValue([grant({ expires_at: "2026-01-01T00:00:00Z" })]);
    renderPage();

    const card = (await screen.findByText("Expired")).closest("article")!;

    expect(within(card).queryAllByRole("button").map((button) => button.textContent?.trim())).toEqual(["Disconnect"]);
  });
});

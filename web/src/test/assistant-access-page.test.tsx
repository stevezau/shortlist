import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AssistantGrant, AssistantStatus } from "@/lib/types";
import { AssistantAccessPage } from "@/pages/assistant-access";

const { getAssistantStatus, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant } = vi.hoisted(() => ({
  getAssistantStatus: vi.fn(), getAssistantGrants: vi.fn(),
  createAssistantGrant: vi.fn(), updateAssistantGrant: vi.fn(),
  issueAssistantCredential: vi.fn(), revokeAssistantGrant: vi.fn(), removeAssistantGrant: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, getAssistantStatus, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant } };
});

const status: AssistantStatus = {
  enabled: true, resource: "https://shortlist.example/mcp", issuer: "https://shortlist.example/assistant/oauth",
  configuration_error: null, configuration_hint: "", presets: { inspect: [], manage_selected_rows: [], owner_automation: [] }, setting_groups: [],
};
function grant(overrides: Partial<AssistantGrant> = {}): AssistantGrant {
  return {
    id: "old-grant", owner_account_id: 1, client_id: "old-client", name: "Earlier assistant", preset: "inspect",
    access_role: null, capabilities: ["instance.read", "ai.generate"],
    constraints: {
      owner_managed: false, row_ids: [17], library_keys: ["2"], setting_groups: ["schedule"],
      destination_ids: ["https://historical.example"], include_future_rows: false, include_future_libraries: false,
      max_batch_size: 25, max_work_per_operation: 100, max_provider_calls: 0,
    },
    revision: 4, requires_access_approval: false, expires_at: "2027-01-01T00:00:00Z",
    full_management: false, provider_call_quota: { lifetime_limit: 0, reserved: 1, remaining: 0 },
    created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", revoked_at: null, last_used_at: null,
    local_credential_count: 0,
    ...overrides,
  };
}
function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter><AssistantAccessPage /></MemoryRouter></QueryClientProvider>);
}

describe("simple assistant owner access", () => {
  beforeEach(() => {
    for (const mock of [getAssistantStatus, getAssistantGrants, createAssistantGrant, updateAssistantGrant, issueAssistantCredential, revokeAssistantGrant, removeAssistantGrant]) mock.mockReset();
    issueAssistantCredential.mockResolvedValue({ credential: "made-up-credential", expires_at: "2027-03-01T00:00:00Z" });
    getAssistantStatus.mockResolvedValue(status);
    getAssistantGrants.mockResolvedValue([grant()]);
    createAssistantGrant.mockResolvedValue(grant());
    updateAssistantGrant.mockResolvedValue(grant());
  });

  it("says plainly, in a neutral card, that assistants are not set up and links to the guide", async () => {
    getAssistantStatus.mockResolvedValue({ ...status, enabled: false, resource: null, issuer: null });
    renderPage();
    expect(await screen.findByRole("heading", { name: "AI assistants aren’t set up" })).toBeVisible();
    expect(screen.getAllByText("SHORTLIST_MCP_URL")).toHaveLength(1);
    expect(screen.getByRole("link", { name: /setup guide/i })).toHaveAttribute("href", "https://shortlistapp.dev/guides/assistant-access/");
    expect(document.querySelector(".text-warning")).toBeNull();
  });

  it("still warns when the server reports a configuration error", async () => {
    getAssistantStatus.mockResolvedValue({ ...status, enabled: false, configuration_error: "MCP URL must be HTTPS." });
    renderPage();
    expect(await screen.findByText("MCP URL must be HTTPS.")).toBeVisible();
    expect(document.querySelector(".text-warning")).not.toBeNull();
  });

  it("creates Manage by default with only a name and two roles even with nine services configured", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New connection" }));
    expect(screen.getByRole("radio", { name: /Manage Shortlist/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /View only/ })).not.toBeChecked();
    expect(screen.getByText(/Runs may incur provider charges/)).toBeVisible();
    expect(screen.queryByText("Service 0")).not.toBeInTheDocument();
    expect(screen.queryByText(/Advanced|Setting groups|Lifetime call allowance/)).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Connection name"), "Desk assistant");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(createAssistantGrant).toHaveBeenCalledWith({
      client_id: expect.stringMatching(/^local-/), name: "Desk assistant", preset: "owner_automation", access_role: "manage",
    }));
  });

  it("creates View only when deliberately selected and sends no paid or resource selections", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New connection" }));
    await user.type(screen.getByLabelText("Connection name"), "Reader");
    await user.click(screen.getByRole("radio", { name: /View only/ }));
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(createAssistantGrant).toHaveBeenCalledWith({
      client_id: expect.stringMatching(/^local-/), name: "Reader", preset: "owner_automation", access_role: "view",
    }));
  });

  it("keeps a restricted legacy connection unchanged until explicit revision-guarded role save", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText(/^Existing access/)).toBeVisible();
    expect(updateAssistantGrant).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Change access" }));
    expect(screen.getByRole("button", { name: "Save access" })).toBeDisabled();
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

  it("says so when the one-time credential cannot be copied", async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    getAssistantGrants.mockResolvedValue([grant({ access_role: "manage" })]);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New local credential" }));
    await user.click(await screen.findByRole("button", { name: "Copy credential" }));
    expect(await screen.findByRole("button", { name: "Couldn’t copy" })).toBeVisible();
  });

  it.each([
    [1, "1 local credential"],
    [2, "2 local credentials"],
  ])("counts %d local credentials in words that agree", async (count, shown) => {
    getAssistantGrants.mockResolvedValue([grant({ local_credential_count: count })]);
    renderPage();
    expect(await screen.findByText(shown)).toBeVisible();
  });

  it("issues one credential however fast the button is pressed again", async () => {
    const user = userEvent.setup();
    issueAssistantCredential.mockReturnValue(new Promise(() => {}));
    getAssistantGrants.mockResolvedValue([grant({ access_role: "manage" })]);
    renderPage();
    const button = await screen.findByRole("button", { name: "New local credential" });
    await user.click(button);
    await user.click(button);
    expect(button).toBeDisabled();
    expect(issueAssistantCredential).toHaveBeenCalledOnce();
  });

  it("creates a connection over plain HTTP, where browsers hide randomUUID", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New connection" }));
    await user.type(screen.getByLabelText("Connection name"), "Desk assistant");
    await user.click(screen.getByRole("button", { name: "Connect" }));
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

  it("forgets a failed create when the form is opened again", async () => {
    const user = userEvent.setup();
    createAssistantGrant.mockRejectedValue(new ApiError(500, "The server said no."));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New connection" }));
    await user.type(screen.getByLabelText("Connection name"), "Desk assistant");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The server said no.");

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "New connection" }));
    expect(screen.getByLabelText("Connection name")).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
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

  it.each([
    ["Expired", { expires_at: "2026-01-01T00:00:00Z" }, ["Disconnect"]],
    ["Approval required", { requires_access_approval: true }, ["Change access", "Disconnect"]],
  ])("labels a connection %s and offers only what still works", async (label, patch, buttons) => {
    getAssistantGrants.mockResolvedValue([grant(patch)]);
    renderPage();

    const card = (await screen.findByText(label)).closest("article")!;

    expect(within(card).queryAllByRole("button").map((button) => button.textContent?.trim())).toEqual(buttons);
  });
});

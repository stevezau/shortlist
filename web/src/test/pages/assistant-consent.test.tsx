import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type * as QueriesModule from "@/lib/queries";
import type { AssistantConsentFlow, AssistantGrant } from "@/lib/types";
import { AssistantConsentPage } from "@/pages/assistant-consent";

const { beginAssistantConsent, getAssistantGrants, createAssistantGrant, decideAssistantConsent } = vi.hoisted(() => ({
  beginAssistantConsent: vi.fn(), getAssistantGrants: vi.fn(),
  createAssistantGrant: vi.fn(), decideAssistantConsent: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, beginAssistantConsent, getAssistantGrants, createAssistantGrant, decideAssistantConsent } };
});
vi.mock("@/lib/queries", async (importOriginal) => {
  const actual = await importOriginal<typeof QueriesModule>();
  return { ...actual, useSession: () => ({ data: { authenticated: true }, isPending: false, isError: false }) };
});

const READ_ONLY: AssistantConsentFlow["read_only_scopes"] = [
  "instance.read", "config.read", "catalog.read", "people.read", "activity.read",
  "history.use", "history.export", "requests.read",
];
const MANAGE: AssistantConsentFlow["manage_scopes"] = ["instance.read", "rows.update", "history.export", "maintenance.execute"];
function flow(requested_scopes: AssistantConsentFlow["requested_scopes"]): AssistantConsentFlow {
  return { flow_id: "flow", csrf_token: "csrf", client: { id: "client", name: "Claude" }, requested_scopes, read_only_scopes: READ_ONLY, manage_scopes: MANAGE, basic_status_only: requested_scopes.every((scope) => scope === "instance.read"), redirect: { host: "localhost", loopback: true }, resource: "https://shortlist.example/mcp", expires_at: "2026-10-10T00:00:00Z" };
}
const savedGrant = {
  id: "existing", client_id: "client", name: "Restricted Claude", access_role: "view", capabilities: ["instance.read"],
  full_management: false, revoked_at: null, expires_at: null,
} as AssistantGrant;
function renderConsent() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><AssistantConsentPage /></QueryClientProvider>);
}

// The button stays disabled until the grants query lands; a click before that does nothing.
async function allowButton() {
  const button = await screen.findByRole("button", { name: "Allow connection" });
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

describe("two-role OAuth owner consent", () => {
  beforeEach(() => {
    for (const mock of [beginAssistantConsent, getAssistantGrants, createAssistantGrant, decideAssistantConsent]) mock.mockReset();
    getAssistantGrants.mockResolvedValue([]);
    decideAssistantConsent.mockReturnValue(new Promise(() => {}));
  });

  it("creates a Manage grant intersected with requested scopes and no paid or resource inputs", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read", "rows.update", "history.export", "ai.generate"]));
    renderConsent();
    expect(await screen.findByRole("radio", { name: /Manage Shortlist/ })).toBeChecked();
    expect(screen.getByText(/limited permissions/)).toBeVisible();
    expect(screen.queryByText(/Services this assistant can use|Lifetime call allowance|Advanced/)).not.toBeInTheDocument();
    await user.click(await allowButton());
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith({
      flow_id: "flow", csrf_token: "csrf", approved: true, grant_id: null,
      new_connection: { name: "Claude", access_role: "manage" },
    }));
    expect(createAssistantGrant).not.toHaveBeenCalled();
  });

  it("says an app given only basic status cannot read rows or people", async () => {
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    renderConsent();
    expect(await screen.findByText("This app asked for basic status only, so it cannot read your rows or people.")).toBeVisible();
    expect(screen.queryByText(/read-only access|can read viewing history/)).not.toBeInTheDocument();
  });

  it("defaults a read-only client to View and disables an unusable Manage choice", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read", "config.read"]));
    renderConsent();
    expect(await screen.findByRole("radio", { name: /View only/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Manage Shortlist/ })).toBeDisabled();
    expect(screen.getByText(/requested read-only access/)).toBeVisible();
    await user.click(await allowButton());
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith(expect.objectContaining({
      new_connection: { name: "Claude", access_role: "view" },
    })));
  });

  it("takes which scopes are read-only from the server, not from a list of its own", async () => {
    beginAssistantConsent.mockResolvedValue({ ...flow(["rows.update"]), read_only_scopes: ["rows.update"] });
    renderConsent();
    expect(await screen.findByRole("radio", { name: /View only/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Manage Shortlist/ })).toBeDisabled();
  });

  it("does not say limited permissions when the client asked for everything Manage allows", async () => {
    beginAssistantConsent.mockResolvedValue({ ...flow(["instance.read", "rows.update"]), manage_scopes: ["rows.update"] });
    renderConsent();
    await allowButton();
    expect(screen.queryByText(/limited permissions/)).not.toBeInTheDocument();
  });

  it("lets a wider client choose View without widening the approved scope", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read", "rows.update"]));
    renderConsent();
    await user.click(await screen.findByRole("radio", { name: /View only/ }));
    await user.click(await allowButton());
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith({
      flow_id: "flow", csrf_token: "csrf", approved: true, grant_id: null,
      new_connection: { name: "Claude", access_role: "view" },
    }));
  });

  it("reuses a limited existing grant without upgrading it", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    getAssistantGrants.mockResolvedValue([savedGrant]);
    renderConsent();
    expect(await screen.findByText(/This sign-in is read-only/)).toBeVisible();
    expect(screen.getByText(/saved connection keeps its existing access/)).toBeVisible();
    await user.click(await allowButton());
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith({ flow_id: "flow", csrf_token: "csrf", approved: true, grant_id: "existing" }));
    expect(createAssistantGrant).not.toHaveBeenCalled();
  });

  it.each([
    ["no saved connection", []],
    ["a saved connection it could reuse", [savedGrant]],
  ])("denies without creating or naming a grant, with %s", async (_case, grants) => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    getAssistantGrants.mockResolvedValue(grants);
    renderConsent();
    await allowButton();
    await user.click(screen.getByRole("button", { name: "Deny" }));
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith({ flow_id: "flow", csrf_token: "csrf", approved: false, grant_id: null }));
    expect(createAssistantGrant).not.toHaveBeenCalled();
  });

  it("offers no expired connection to reuse, and creates a new one instead", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    getAssistantGrants.mockResolvedValue([{ ...savedGrant, expires_at: "2026-01-01T00:00:00Z" }]);
    renderConsent();
    await user.click(await allowButton());

    expect(screen.queryByRole("radio", { name: /Restricted Claude/ })).not.toBeInTheDocument();
    await waitFor(() => expect(decideAssistantConsent).toHaveBeenCalledWith(expect.objectContaining({
      grant_id: null, new_connection: { name: "Claude", access_role: "view" },
    })));
  });

  it("says why a decision was refused and lets the owner choose again", async () => {
    const user = userEvent.setup();
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    decideAssistantConsent.mockRejectedValue(new ApiError(409, "This authorization request has expired."));
    renderConsent();
    await allowButton();
    await user.click(screen.getByRole("button", { name: "Deny" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This authorization request has expired.");
    expect(screen.getByRole("button", { name: "Deny" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Allow connection" })).toBeEnabled();
  });
});

describe("where an approval sends the access", () => {
  beforeEach(() => {
    getAssistantGrants.mockResolvedValue([]);
  });

  it("names an unfamiliar host, and that the app chose its own name, above the approve button", async () => {
    beginAssistantConsent.mockResolvedValue({
      ...flow(["instance.read"]), redirect: { host: "callbacks.example.net", loopback: false },
    });
    renderConsent();

    const allow = await screen.findByRole("button", { name: "Allow connection" });
    const host = screen.getByText("callbacks.example.net");
    expect(host.compareDocumentPosition(allow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText(/The app chose its own name/)).toBeVisible();
  });

  it("reads a loopback callback as this computer", async () => {
    beginAssistantConsent.mockResolvedValue(flow(["instance.read"]));
    renderConsent();

    expect(await screen.findByText("this computer")).toBeVisible();
    expect(screen.queryByText("localhost")).not.toBeInTheDocument();
  });
});

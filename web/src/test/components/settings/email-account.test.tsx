import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import type * as Api from "@/lib/api";
import { REDACTED } from "@/lib/constants";
import type { Settings } from "@/lib/types";

import { openTab } from "./email-preview-support";

const mocks = vi.hoisted(() => ({
  getEmailStatus: vi.fn(),
  getEmailPreview: vi.fn(),
  connectEmail: vi.fn(),
  lookupEmail: vi.fn(),
  startMicrosoftSignIn: vi.fn(),
  checkMicrosoftSignIn: vi.fn(),
  disconnectEmail: vi.fn(),
  sendEmailTest: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: mocks };
});

const PROVIDERS = [
  { id: "gmail", name: "Gmail", how: "app_password", password_url: "https://example.com/apppasswords" },
  { id: "outlook", name: "Outlook or Hotmail", how: "sign_in", password_url: null },
  { id: "icloud", name: "iCloud", how: "app_password", password_url: "https://example.com/apple" },
  { id: "other", name: "Other", how: "manual", password_url: null },
];

const status = (provider = "", connected_as: string | null = null) => ({
  watchlist_mode: "wait",
  safe_mode: false,
  default_sender_name: "Den",
  send_time: "06:00",
  addresses_read: true,
  people: [],
  provider,
  connected_as,
  providers: PROVIDERS,
});

function show(settings: Settings = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={settings} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const pick = async (name: string) => userEvent.click(await screen.findByRole("radio", { name }));

beforeEach(() => {
  Object.values(mocks).forEach((mock) => mock.mockReset());
  mocks.getEmailStatus.mockResolvedValue(status());
  mocks.connectEmail.mockResolvedValue({ ok: true, message: "Connected." });
  mocks.disconnectEmail.mockResolvedValue({});
});

afterEach(() => vi.useRealTimers());

describe("Settings, Email: connect an account", () => {
  it("offers one tile per provider", async () => {
    show();
    const tiles = within(await screen.findByRole("radiogroup", { name: "Send from" })).getAllByRole("radio");
    expect(tiles).toHaveLength(PROVIDERS.length);
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
  });

  it("walks a Gmail owner through an app password and connects", async () => {
    show();
    await pick("Gmail");
    const link = screen.getByRole("link", { name: "Open Gmail’s page" });
    expect(link).toHaveAttribute("href", "https://example.com/apppasswords");
    expect(link).toHaveAttribute("target", "_blank");
    expect(screen.getByText(/^Needs 2-Step Verification on your Google account\./)).toBeVisible();
    const connect = screen.getByRole("button", { name: "Connect" });
    expect(connect).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Address"), "sam@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "abcd efgh ijkl mnop");
    mocks.connectEmail.mockReturnValue(new Promise(() => {}));
    await userEvent.click(connect);
    expect(mocks.connectEmail.mock.calls[0]?.[0]).toEqual({
      provider: "gmail",
      address: "sam@example.com",
      password: "abcd efgh ijkl mnop",
    });
    expect(screen.getByRole("button", { name: "Connecting" })).toBeDisabled();
  });

  it("shows a refused sign-in as the server wrote it, and keeps the form", async () => {
    mocks.connectEmail.mockResolvedValue({ ok: false, message: "Gmail refused the app password." });
    show();
    await pick("Gmail");
    await userEvent.type(screen.getByLabelText("Address"), "sam@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByText("Gmail refused the app password.")).toBeVisible();
    expect(screen.getByLabelText("Address")).toHaveValue("sam@example.com");
  });

  it("fills in the server it finds and asks only for the password", async () => {
    mocks.lookupEmail.mockResolvedValue({
      server: "smtp.example.com",
      port: 465,
      security: "tls",
      username: "sam@example.com",
    });
    show();
    await pick("Other");
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Address"), "sam@example.com");
    await userEvent.tab();
    expect(await screen.findByText(/Found the settings for example\.com/)).toBeVisible();
    expect(screen.queryByLabelText("Mail server")).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(mocks.connectEmail.mock.calls[0]?.[0]).toEqual({
      provider: "other",
      address: "sam@example.com",
      password: "secret",
      server: "smtp.example.com",
      port: 465,
      security: "tls",
      username: "sam@example.com",
    });
  });

  it("opens the found settings on Change them", async () => {
    mocks.lookupEmail.mockResolvedValue({ server: "smtp.example.com", port: 465, security: "tls", username: "sam" });
    show();
    await pick("Other");
    await userEvent.type(screen.getByLabelText("Address"), "sam@example.com");
    await userEvent.tab();
    await userEvent.click(await screen.findByRole("button", { name: "Change them" }));
    expect(screen.getByLabelText("Mail server")).toHaveValue("smtp.example.com");
  });

  it("shows every field when nothing is found", async () => {
    mocks.lookupEmail.mockResolvedValue(null);
    show();
    await pick("Other");
    await userEvent.type(screen.getByLabelText("Address"), "sam@example.com");
    await userEvent.tab();
    expect(await screen.findByLabelText("Mail server")).toHaveValue("");
    expect(screen.getByLabelText("Port")).toHaveValue("587");
    expect(screen.getByLabelText("User name")).toBeVisible();
  });

  it("names the connected account, sends a test, and disconnects only once confirmed", async () => {
    mocks.getEmailStatus.mockResolvedValue(status("gmail", "sam@example.com"));
    mocks.sendEmailTest.mockResolvedValue({ ok: true, message: "Sent to you." });
    show({ "email.enabled": true });
    await openTab("Sending");
    expect(await screen.findByText("Sending from sam@example.com with Gmail")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Send a test to me" }));
    expect(await screen.findByText("Sent to you.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Change" }));
    expect(screen.getByRole("radio", { name: "Gmail" })).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("All emails are switched off. To send again, connect an account and switch them on.")).toBeVisible();
    expect(mocks.disconnectEmail).not.toHaveBeenCalled();
    mocks.getEmailStatus.mockResolvedValue(status());
    await userEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));
    expect(mocks.disconnectEmail).toHaveBeenCalled();
    await vi.waitFor(() => expect(screen.getByRole("switch", { name: "Send people the email" })).not.toBeChecked());
  });

  it("keeps the saved password when nothing new is typed", async () => {
    mocks.getEmailStatus.mockResolvedValue(status("gmail", "sam@example.com"));
    show();
    await openTab("Sending");
    await userEvent.click(await screen.findByRole("button", { name: "Change" }));
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(mocks.connectEmail.mock.calls[0]?.[0]).toEqual({
      provider: "gmail",
      address: "sam@example.com",
      password: "",
    });
  });

  it("reads an install with a typed-in server as connected", async () => {
    mocks.getEmailStatus.mockResolvedValue(status("other", "movies@example.com"));
    show({ "email.server": "smtp.example.com" });
    await openTab("Sending");
    expect(await screen.findByText("Sending from movies@example.com with smtp.example.com")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Change" }));
    expect(screen.getByRole("radio", { name: "Other" })).toBeChecked();
    expect(screen.getByLabelText("Mail server")).toHaveValue("smtp.example.com");
  });
});

describe("Settings, Email: sign in with Microsoft", () => {
  async function signIn() {
    mocks.startMicrosoftSignIn.mockResolvedValue({
      user_code: "ABCD1234",
      verification_uri: "https://example.com/link",
      expires_in: 12,
    });
    show();
    await pick("Outlook or Hotmail");
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    await screen.findByText("ABCD1234");
  }
  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("shows the code and checks every 5 s until it connects", async () => {
    mocks.checkMicrosoftSignIn.mockResolvedValue({ status: "waiting", message: "" });
    await signIn();
    expect(screen.getByRole("link", { name: "microsoft.com/link" })).toHaveAttribute("href", "https://example.com/link");
    expect(screen.getByRole("button", { name: "Copy" })).toBeVisible();
    await wait(100);
    const first = mocks.checkMicrosoftSignIn.mock.calls.length;
    mocks.checkMicrosoftSignIn.mockResolvedValue({ status: "connected", message: "Outlook is connected." });
    await wait(5000);
    expect(mocks.checkMicrosoftSignIn.mock.calls.length).toBeGreaterThan(first);
    expect(await screen.findByText("Outlook is connected.")).toBeVisible();
    expect(screen.queryByText("ABCD1234")).not.toBeInTheDocument();
  });

  it("stops checking once the code runs out", async () => {
    mocks.checkMicrosoftSignIn.mockResolvedValue({ status: "waiting", message: "" });
    await signIn();
    await wait(13_000);
    expect(screen.getByText("That code ran out. Sign in again.")).toBeVisible();
    const made = mocks.checkMicrosoftSignIn.mock.calls.length;
    await wait(20_000);
    expect(mocks.checkMicrosoftSignIn).toHaveBeenCalledTimes(made);
  });

  it("shows why a sign-in failed", async () => {
    mocks.checkMicrosoftSignIn.mockResolvedValue({ status: "failed", message: "The sign-in was declined." });
    await signIn();
    expect(await screen.findByText("The sign-in was declined.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Start again" })).toBeVisible();
  });

  it("stops checking when cancelled", async () => {
    mocks.checkMicrosoftSignIn.mockResolvedValue({ status: "waiting", message: "" });
    await signIn();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    const made = mocks.checkMicrosoftSignIn.mock.calls.length;
    await wait(20_000);
    expect(mocks.checkMicrosoftSignIn).toHaveBeenCalledTimes(made);
    expect(screen.getByRole("button", { name: "Sign in with Microsoft" })).toBeVisible();
  });
});

describe("Settings, Email: what the Other form says", () => {
  const typeAddress = async (address: string) => {
    show();
    await pick("Other");
    await userEvent.type(screen.getByLabelText("Address"), address);
    await userEvent.tab();
  };
  const found = (provider: string) => ({ server: "", port: 0, security: "", username: "", provider });

  it("says an Outlook address takes no password, in place of the fields", async () => {
    mocks.lookupEmail.mockResolvedValue(found("outlook"));

    await typeAddress("alex@outlook.com");

    expect(
      await screen.findByText("Outlook and Hotmail no longer accept a password here. Use another account, such as Gmail."),
    ).toBeVisible();
    expect(screen.queryByLabelText("Mail server")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
  });

  it("sends a Gmail address to the Gmail form, keeping the address", async () => {
    mocks.lookupEmail.mockResolvedValue(found("gmail"));

    await typeAddress("alex@gmail.com");
    expect(await screen.findByText("This is a Gmail address.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Use Gmail" }));

    expect(screen.getByRole("radio", { name: "Gmail" })).toBeChecked();
    expect(screen.getByLabelText("Address")).toHaveValue("alex@gmail.com");
    expect(screen.getByRole("link", { name: "Open Gmail’s page" })).toBeVisible();
  });
});

describe("Settings, Email: a saved password and a changed server", () => {
  const saved = {
    "email.server": "mail.example.com",
    "email.port": 587,
    "email.security": "starttls",
    "email.username": "alex@example.com",
    "email.password": "•••••",
  };

  it.each(["Mail server", "Port"])("clears the dots and asks again when the %s is edited", async (field) => {
    mocks.getEmailStatus.mockResolvedValue(status("other", "alex@example.com"));
    show(saved);
    await openTab("Sending");
    await userEvent.click(await screen.findByRole("button", { name: "Change" }));
    const password = screen.getByLabelText("Password");
    expect(password).toHaveValue(REDACTED);

    await userEvent.type(screen.getByLabelText(field), "2");

    expect(password).toHaveValue("");
    expect(password).toHaveAttribute("placeholder", "Enter the password again");
    expect(screen.getByRole("button", { name: "Connect" })).toBeDisabled();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import type * as Api from "@/lib/api";

const getEmailStatus = vi.fn();
const getEmailPreview = vi.fn();
const putSettings = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () => getEmailStatus(),
      getEmailPreview: (userId: number, count: number) => getEmailPreview(userId, count),
      putSettings: (values: unknown) => putSettings(values),
    },
  };
});

const status = (watchlist_mode: string) => ({
  watchlist_mode,
  safe_mode: false,
  addresses_read: true,
  people: [
    { user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com" },
    { user_id: 2, name: "Sam", chosen: null as boolean | null, restricted: false, address: null },
  ],
});

function show(tab = "email") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/settings/${tab}`]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ "email.audience": "chosen" }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getEmailStatus.mockReset().mockResolvedValue(status("wait"));
  getEmailPreview.mockReset().mockResolvedValue({
    subject: "1 film you might want",
    heading: "Alex, want any of these?",
    intro: "They aren't on the server yet.",
    button: "Add to Watchlist",
    footer: "Reply to stop.",
    titles: [{ title: "Aftersun", year: 2022, media: "movie", reason: "A quiet story.", poster_url: "" }],
  });
  putSettings.mockReset().mockResolvedValue({});
});

describe("Settings, Email", () => {
  it("shows what the chosen person gets and names who has no address", async () => {
    show();
    expect(await screen.findByRole("heading", { name: "What Alex gets" })).toBeVisible();
    expect(await screen.findByText("Aftersun (2022)")).toBeVisible();
    expect(screen.getByText("No email address on their Plex account: Sam.")).toBeVisible();
    expect(screen.getByText(/1 person chosen/)).toBeVisible();
    expect(screen.queryByText(/Switched off/)).not.toBeInTheDocument();
  });

  it("lists who is switched off, only when someone is", async () => {
    const off = status("wait");
    off.people[1]!.chosen = false;
    getEmailStatus.mockResolvedValue(off);
    show();
    expect(await screen.findByText("Switched off: Sam.")).toBeVisible();
  });

  it("cannot be switched on while Send Watchlist titles is off", async () => {
    getEmailStatus.mockResolvedValue(status("off"));
    show();
    const link = await screen.findByRole("link", { name: "Turn on Send Watchlist titles first" });
    expect(link).toHaveAttribute("href", "/settings/requests#requests");
    expect(screen.getByRole("switch", { name: "Send the email" })).toBeDisabled();
  });

  it("saves only what changed, and offers a test once saved", async () => {
    show();
    const test = screen.getByRole("button", { name: "Send a test to me" });
    await userEvent.type(screen.getByLabelText("Mail server"), "smtp.example.com");
    expect(test).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.server": "smtp.example.com" });
    expect(test).toBeEnabled();
  });

  it("asks plex.tv nothing while another tab is showing", () => {
    show("defaults");
    expect(getEmailStatus).not.toHaveBeenCalled();
  });
});

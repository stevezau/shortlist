import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { EmailDraft } from "@/lib/types";

const getEmailStatus = vi.fn();
const getEmailPreview = vi.fn();
const putSettings = vi.fn();
const patchUser = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () => getEmailStatus(),
      getEmailPreview: (...args: unknown[]) => getEmailPreview(...args),
      putSettings: (values: unknown) => putSettings(values),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
    },
  };
});

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ "email.audience": "chosen" }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const openWording = async () => userEvent.click(await screen.findByText("Change the wording"));

beforeEach(() => {
  getEmailStatus.mockReset().mockResolvedValue({
    watchlist_mode: "wait",
    safe_mode: false,
    default_sender_name: "Den",
    send_time: "06:00",
    addresses_read: true,
    provider: "other",
    connected_as: "movies@example.com",
    providers: [{ id: "other", name: "Other", how: "manual", password_url: null }],
    people: [
      { user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com", stopped: false },
      { user_id: 2, name: "Sam", chosen: null, restricted: false, address: null, stopped: false },
      { user_id: 3, name: "Kim", chosen: false, restricted: false, address: "k***@example.com", stopped: true },
    ],
  });
  getEmailPreview.mockReset().mockImplementation((_id: number, words: EmailDraft) =>
    Promise.resolve({
      subject: words.subject || "1 film you might want",
      heading: "Alex, want this one?",
      note: words.note,
      intro: words.intro || "Not on Den yet.",
      standard_intro: "Not on Den yet.",
      button: "Open in Plex",
      more: "More on IMDb",
      footer: "Stop these emails",
      titles: [{ title: "Aftersun", year: 2022, media: "movie", reason: "A quiet story.", poster_url: "" }],
      ready: [],
    }),
  );
  putSettings.mockReset().mockResolvedValue({});
  patchUser.mockReset().mockResolvedValue({});
});

describe("Settings, Email: the owner's own words and schedule", () => {
  it("previews the subject and message as typed, and saves them", async () => {
    show();
    await openWording();
    const subject = await screen.findByRole("textbox", { name: "Subject" });
    await waitFor(() => expect(subject).toHaveAttribute("placeholder", "1 film you might want"));

    await userEvent.type(subject, "New films");
    await userEvent.type(screen.getByRole("textbox", { name: "Your message" }), "Hello");

    const draft = { count: 3, ready_count: 0, request_in: "plex", subject: "New films", note: "Hello", intro: "" };
    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, draft));
    expect(await screen.findByText("New films")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.subject": "New films", "email.note": "Hello" });
  });

  it("starts an edit of how to ask from the standard words, and saves it", async () => {
    show();
    await openWording();
    await userEvent.click(await screen.findByRole("button", { name: "Edit these words" }));
    const words = screen.getByRole("textbox", { name: "How to ask" });
    expect(words).toHaveValue("Not on Den yet.");
    expect(screen.queryByRole("button", { name: "Edit these words" })).not.toBeInTheDocument();

    await userEvent.type(words, " Ask away.");

    expect(await screen.findByText("Not on Den yet. Ask away.", { selector: "p" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.intro": "Not on Den yet. Ask away." });
  });

  it("offers every 2 weeks, which still has a day, and saves this Shortlist's address", async () => {
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Every 2 weeks" }));
    expect(screen.getByRole("combobox", { name: "Day" })).toBeVisible();

    await userEvent.type(screen.getByLabelText("Web address of Shortlist (optional)"), "https://shortlist.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(putSettings).toHaveBeenCalledWith({
      "email.when": "fortnightly",
      "email.public_url": "https://shortlist.example.com",
    });
  });

  it("never shows the last person's email under the next one's name while theirs loads", async () => {
    show();
    expect(await screen.findByText("Alex, want this one?")).toBeVisible();
    getEmailPreview.mockReturnValue(new Promise(() => {}));

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Preview for" }), "Kim");

    expect(await screen.findByRole("heading", { name: "What Kim gets" })).toBeVisible();
    expect(screen.queryByText("Alex, want this one?")).not.toBeInTheDocument();
  });

  it("calls a refused address by its name on the page", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "email.public_url: must be an http or https address"));
    show();
    await userEvent.type(await screen.findByLabelText("Web address of Shortlist (optional)"), "shortlist.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(await screen.findByText("Web address of Shortlist must be an http or https address")).toBeVisible();
  });

  it("says who stopped the email themselves, until the owner ticks them again", async () => {
    show();
    const kim = await screen.findByRole("checkbox", { name: /Kim/ });
    expect(screen.getByText("Stopped it themselves")).toBeVisible();

    await userEvent.click(kim);

    await waitFor(() => expect(screen.queryByText("Stopped it themselves")).not.toBeInTheDocument());
  });

  it("shows which address each person's email goes to", async () => {
    show();

    const alex = (await screen.findByRole("checkbox", { name: /Alex/ })).closest("li")!;
    expect(alex).toHaveTextContent("a***@example.com");
  });

  it("links someone with no address to their page", async () => {
    show();

    expect(await screen.findByRole("link", { name: "No email address" })).toHaveAttribute("href", "/users/2");
  });

  it("shows the address as the server kept it after a save", async () => {
    putSettings.mockResolvedValue({ "email.public_url": "https://shortlist.example.com" });
    show();
    const field = await screen.findByLabelText("Web address of Shortlist (optional)");
    await userEvent.type(field, "https://shortlist.example.com/settings/email");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    await waitFor(() => expect(field).toHaveValue("https://shortlist.example.com"));
    expect(screen.getByRole("button", { name: "Save email" })).toBeDisabled();
  });

  it("shows an age limit before a missing address", async () => {
    const status = await getEmailStatus();
    getEmailStatus.mockResolvedValue({
      ...status,
      people: [{ user_id: 2, name: "Sam", chosen: null, restricted: true, address: null, stopped: false }],
    });
    show();

    expect(await screen.findByText("Age limit on Plex")).toBeVisible();
    expect(screen.queryByRole("link", { name: "No email address" })).not.toBeInTheDocument();
  });
});

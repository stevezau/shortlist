import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { EmailDraft, Settings } from "@/lib/types";

const getEmailPreview = vi.fn();
const putSettings = vi.fn();
const getRuns = vi.fn();
const getSchedule = vi.fn();
const startRun = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () =>
        Promise.resolve({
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
          ],
        }),
      getEmailPreview: (...args: unknown[]) => getEmailPreview(...args),
      putSettings: (values: unknown) => putSettings(values),
      getRuns: () => getRuns(),
      getSchedule: () => getSchedule(),
      startRun: (body: unknown) => startRun(body),
    },
  };
});

const title = (name: string, rating_key: number) => ({
  title: name,
  year: 2022,
  media: "movie",
  reason: `Why ${name}.`,
  poster_url: "",
  genres: "Drama",
  rating_key,
});

/** What the server answers for a person with one title of each kind. */
function built(draft: EmailDraft, has = { ready: 1, ask: 1 }) {
  const ready = draft.ready_count && has.ready ? [title("Held", 77)] : [];
  const titles = draft.count && has.ask ? [title("Lacking", 0)] : [];
  const both = ready.length > 0 && titles.length > 0;
  return {
    subject: "Films you might like",
    heading: "Alex, want any of these?",
    note: "",
    intro: "Picked for you.",
    standard_intro: "Tap it.",
    button: draft.request_in === "overseerr" ? "Request it" : "Open in Plex",
    watch_button: "Watch on Plex",
    ready_heading: both ? "Ready to watch" : "",
    ready_text: both ? "Press play any time." : "",
    ask_heading: both ? "Request this one" : "",
    ask_text: both ? "Tap it." : "",
    more: "More on IMDb",
    footer: "Reply to stop.",
    titles,
    ready,
  };
}

const READY: Settings = { "requests.enabled": true, "requests.watchlist_mode": "wait", "email.audience": "chosen" };

function show(settings: Settings = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ ...READY, ...settings }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const pick = async (group: string, option: string) =>
  userEvent.click(within(await screen.findByRole("group", { name: group })).getByRole("button", { name: option }));
const theSwitch = () => screen.findByRole("switch", { name: "Send people the email" });

beforeEach(() => {
  getEmailPreview.mockReset().mockImplementation((_id: number, draft: EmailDraft) => Promise.resolve(built(draft)));
  putSettings.mockReset().mockImplementation((values: Settings) => Promise.resolve({ ...READY, ...values }));
  getRuns.mockReset().mockResolvedValue([]);
  getSchedule.mockReset().mockResolvedValue({ rows: [], jobs: [] });
  startRun.mockReset().mockResolvedValue({ run_id: 5 });
});

describe("Settings, Email: what each email holds", () => {
  it("starts with only titles to request, and previews both kinds once chosen", async () => {
    show();
    expect(await screen.findByText("Lacking (2022)")).toBeVisible();
    expect(screen.queryByText("Held (2022)")).not.toBeInTheDocument();

    await pick("Titles ready to watch", "3");

    expect(await screen.findByText("Held (2022)")).toBeVisible();
    expect(screen.getByText("Watch on Plex")).toBeVisible();
    expect(screen.getByText("Request this one")).toBeVisible();
    await pick("Titles to request", "2");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.ready_count": 3, "email.count": 2 });
  });

  it("shows a held title's poster from Plex", async () => {
    show({ "email.ready_count": 1, "email.count": 0 });
    const held = (await screen.findByText("Held (2022)")).closest("li")!;
    expect(held.querySelector("img")).toHaveAttribute("src", expect.stringContaining("/api/picks/77/poster"));
  });

  it("needs nothing about requests when every title is ready to watch", async () => {
    show({ "requests.enabled": false, "email.ready_count": 3 });
    expect(await theSwitch()).toBeDisabled();
    expect(screen.getByText(/or set Titles to request to None/)).toBeVisible();
    // The preview is what would go now: without the titles nobody could ask for.
    expect(await screen.findByText("Held (2022)")).toBeVisible();
    expect(screen.queryByText("Lacking (2022)")).not.toBeInTheDocument();
    expect(screen.getByText(/The titles to request are left out for now/)).toBeVisible();

    await pick("Titles to request", "None");

    expect(await theSwitch()).toBeEnabled();
    expect(screen.queryByRole("group", { name: "How they request one" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByText("Change the wording"));
    expect(screen.queryByLabelText("How to ask")).not.toBeInTheDocument();
  });

  it("cannot be switched on with no titles at all", async () => {
    show();
    await pick("Titles to request", "None");
    expect(await theSwitch()).toBeDisabled();
    expect(screen.getByText("Choose at least one title below.")).toBeVisible();
    expect(screen.queryByText(/nothing to suggest/)).not.toBeInTheDocument();
  });

  it("asks for Overseerr's address once it is chosen, and keeps what the server saved", async () => {
    putSettings.mockResolvedValue({ ...READY, "email.request_in": "overseerr", "email.overseerr_url": "https://requests.example.com" });
    show({ "requests.watchlist_mode": "off" });
    await pick("How they request one", "Overseerr");
    expect(screen.getByText("Enter the web address of Overseerr below.")).toBeVisible();
    expect(await screen.findByText("Request it")).toBeVisible();

    const address = screen.getByLabelText("Web address of Overseerr");
    await userEvent.type(address, "https://requests.example.com/login");
    expect(await theSwitch()).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(putSettings).toHaveBeenCalledWith({
      "email.request_in": "overseerr",
      "email.overseerr_url": "https://requests.example.com/login",
    });
    await waitFor(() => expect(address).toHaveValue("https://requests.example.com"));
  });

  it("calls a refused Overseerr address by its name on the page", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "email.overseerr_url: must be an http or https address"));
    show({ "email.request_in": "overseerr" });
    await userEvent.type(await screen.findByLabelText("Web address of Overseerr"), "requests");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(await screen.findByText("Web address of Overseerr must be an http or https address")).toBeVisible();
  });
});

describe("Settings, Email: a preview with nothing in it", () => {
  const nothing = (has: { ready: number; ask: number }) =>
    getEmailPreview.mockImplementation((_id: number, draft: EmailDraft) => Promise.resolve(built(draft, has)));

  it("says when the next run is, runs the rows, and shows the titles once they have run", async () => {
    nothing({ ready: 0, ask: 0 });
    const soon = new Date(Date.now() + 86_400_000);
    soon.setHours(4, 0, 0, 0);
    getSchedule.mockResolvedValue({ rows: [{ cron: "0 4 * * *", next_run: soon.toISOString() }], jobs: [] });
    show();
    expect(await screen.findByText("There is nothing to suggest to Alex yet, so they would get no email.")).toBeVisible();
    expect(await screen.findByText(/The next run is tomorrow/)).toBeVisible();

    getRuns.mockResolvedValue([{ id: 5, status: "running", finished_at: null }]);
    await userEvent.click(screen.getByRole("button", { name: "Run rows now" }));

    expect(startRun).toHaveBeenCalledWith({});
    expect(await screen.findByRole("link", { name: "See the run" })).toHaveAttribute("href", "/runs/5");
    expect(screen.queryByRole("button", { name: "Run rows now" })).not.toBeInTheDocument();

    nothing({ ready: 1, ask: 1 });
    getRuns.mockResolvedValue([{ id: 5, status: "ok", finished_at: new Date().toISOString() }]);
    expect(await screen.findByText("Lacking (2022)", undefined, { timeout: 15_000 })).toBeVisible();
  });

  it("says no row has a schedule", async () => {
    nothing({ ready: 0, ask: 0 });
    show();
    expect(await screen.findByText(/No row has a schedule yet\./)).toBeVisible();
  });

  it.each([
    [{ ready: 1, ask: 0 }, "There is nothing for Alex to request yet, so the email leaves that part out."],
    [{ ready: 0, ask: 1 }, "Nothing in Alex’s rows is ready for the email yet, so it leaves that part out."],
  ])("names the part that is empty beside the one that is not", async (has, words) => {
    nothing(has);
    show({ "email.ready_count": 3 });
    expect(await screen.findByText(words)).toBeVisible();
    expect(screen.getByText("Films you might like")).toBeVisible();
  });

  it("offers no run while Find missing titles is off, since it would find nothing", async () => {
    nothing({ ready: 0, ask: 0 });
    show({ "requests.enabled": false });
    expect(await screen.findByRole("link", { name: "Turn on Find missing titles first" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Run rows now" })).not.toBeInTheDocument();
  });

  it("says so when the run cannot be started", async () => {
    nothing({ ready: 0, ask: 0 });
    startRun.mockRejectedValue(new ApiError(409, "Shortlist is paused."));
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Run rows now" }));
    expect(await screen.findByText("Shortlist is paused.")).toBeVisible();
  });
});

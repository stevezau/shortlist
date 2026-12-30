import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { UnsavedContext } from "@/components/settings/unsaved";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { EmailDraft, Settings } from "@/lib/types";

import { emailShows, openTab, withHtml } from "./email-preview-support";

const getEmailPreview = vi.fn();
const getEmailTemplate = vi.fn();
const askEmailTemplate = vi.fn();
const sendEmailDraft = vi.fn();
const putSettings = vi.fn();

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
          people: [{ user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com" }],
          image_version: null,
        }),
      getEmailPreview: (userId: number, draft: EmailDraft) => getEmailPreview(userId, draft),
      getEmailTemplate: () => getEmailTemplate(),
      askEmailTemplate: (body: unknown) => askEmailTemplate(body),
      sendEmailDraft: (userId: number, draft: EmailDraft) => sendEmailDraft(userId, draft),
      putSettings: (values: unknown) => putSettings(values),
      getPlans: () => Promise.resolve({ choices: [], plan: null, sign_in: null }),
    },
  };
});

const STARTER = "<p>{{ headline }}</p>";
const READY = { "requests.enabled": true, "requests.watchlist_mode": "wait" };
const AI = { ...READY, "curator.provider": "openai" };
const OWN = { ...AI, "email.template_mode": "own", "email.template": STARTER };

/** As the server: a template holding "BROKEN" has a mistake on line 2, and draws nothing. */
function built(draft: EmailDraft) {
  const broken = draft.template_mode === "own" && draft.template.includes("BROKEN");
  const email = withHtml({
    subject: "1 film you might want",
    heading: draft.template_mode === "own" ? `Own ${draft.template.replace(/[<>]/g, "")}` : "Standard email",
    titles: [{ title: "Aftersun", year: 2022 }],
    ready: [],
  });
  return {
    ...email,
    html: broken ? "" : email.html,
    template_problem: broken ? { line: 2, message: "There is no “BROKEN”." } : null,
  };
}

function show(settings: Settings = AI, report: (id: string, unsaved: boolean) => void = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <UnsavedContext.Provider value={report}>
          <Routes>
            <Route path="/settings/:tab" element={<EmailSection settings={settings} />} />
          </Routes>
        </UnsavedContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const editor = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "HTML" });
const press = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));
const save = () => screen.getByRole("button", { name: "Save email" });

async function openOwn(settings: Settings = OWN) {
  show(settings);
  await openTab("Look");
  await waitFor(() => expect(editor()).toHaveValue(STARTER));
  await waitFor(() => expect(screen.getByRole("button", { name: "Start from Standard" })).toBeEnabled());
}

async function askFor(words: string) {
  await userEvent.type(await screen.findByRole("textbox", { name: "Tell the AI what to change" }), words);
  await press("Change with AI");
}

const typeInto = async (text: string) => {
  await userEvent.click(editor());
  await userEvent.paste(text);
};

beforeEach(() => {
  getEmailPreview.mockReset().mockImplementation((_id: number, draft: EmailDraft) => Promise.resolve(built(draft)));
  getEmailTemplate.mockReset().mockResolvedValue({
    starter: STARTER,
    values: [
      { name: "headline", description: "The heading at the top of the email." },
      { name: "ready", description: "The titles ready to watch." },
    ],
    title_values: [{ name: "title", description: "The name of the film or show." }],
    versions: [{ saved_at: "2026-01-12T08:00:00+00:00", template: "<p>older</p>" }],
  });
  askEmailTemplate.mockReset().mockResolvedValue({ template: "<h1>blue</h1>", said: "Made the headings blue." });
  sendEmailDraft.mockReset().mockResolvedValue({ ok: true, message: "Sent to you." });
  putSettings.mockReset().mockResolvedValue({});
});

describe("Settings, Email, own template", () => {
  it("fills in the starter on the first switch, hides the colours, and keeps it on the way back", async () => {
    show();
    await openTab("Look");
    expect(screen.getByLabelText("Watch button")).toBeVisible();

    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));

    await waitFor(() => expect(editor()).toHaveValue(STARTER));
    expect(screen.queryByLabelText("Watch button")).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Style" })).not.toBeInTheDocument();
    await typeInto("x");

    await userEvent.click(screen.getByRole("radio", { name: "Standard" }));
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));

    expect(editor()).toHaveValue(`${STARTER}x`);
  });

  it("changes the template with AI, holds the box still meanwhile, and undoes it", async () => {
    let answer: (value: unknown) => void = () => {};
    askEmailTemplate.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await openOwn();

    await askFor("Blue headings");
    expect(screen.getByRole("button", { name: "Changing…" })).toBeDisabled();
    await userEvent.type(editor(), "typed over");
    expect(editor()).toHaveValue(STARTER);

    answer({ template: "<h1>blue</h1>", said: "Made the headings blue." });
    expect(await screen.findByText("Made the headings blue.")).toBeVisible();
    expect(editor()).toHaveValue("<h1>blue</h1>");

    await press("Undo");
    expect(editor()).toHaveValue(STARTER);
    expect(screen.queryByText("Made the headings blue.")).not.toBeInTheDocument();
  });

  it.each([
    [new ApiError(422, "The AI changed nothing. Say it another way."), /The AI changed nothing/],
    [new ApiError(504, "gateway"), /didn’t get back, so your template is unchanged/],
  ])("leaves the template alone when the AI's change fails", async (error, words) => {
    askEmailTemplate.mockRejectedValue(error);
    await openOwn();

    await askFor("Blue headings");

    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(editor()).toHaveValue(STARTER);
  });

  it("points to the AI settings without an AI", async () => {
    await openOwn({ ...OWN, "curator.provider": "none" });
    expect(screen.getByRole("link", { name: "Connect an AI" })).toHaveAttribute(
      "href",
      "/settings/connections#connections-ai",
    );
    expect(screen.queryByRole("button", { name: "Change with AI" })).not.toBeInTheDocument();
  });

  it("inserts a value at the cursor and a loop with the cursor inside", async () => {
    await openOwn();
    editor().setSelectionRange(3, 3);
    await press("Insert a value");
    expect(screen.queryByRole("button", { name: /^ready/ })).not.toBeInTheDocument();

    await press(/^t\.title/);

    expect(editor()).toHaveValue("<p>{{ t.title }}{{ headline }}</p>");
    expect(editor()).toHaveFocus();
    expect(editor().selectionStart).toBe("<p>{{ t.title }}".length);

    await press(/^each title to request/);
    expect(editor().value.slice(editor().selectionStart)).toMatch(/^\n\{% endfor %\}/);
  });

  it("lists this visit's versions before the saved ones and goes back to one", async () => {
    await openOwn();
    await typeInto("A");
    await typeInto("B");

    await press("Versions");
    const [mine, saved] = within(screen.getByRole("list", { name: "Versions" })).getAllByRole("listitem");
    expect(mine).toHaveTextContent("Before your edits");
    expect(saved).toHaveTextContent(/^Replaced .*12/);

    await userEvent.click(within(saved!).getByRole("button", { name: "Go back to this" }));
    expect(editor()).toHaveValue("<p>older</p>");

    await press("Versions");
    expect(screen.getByRole("list", { name: "Versions" })).toHaveTextContent("Before going back");
  });

  it("holds Save for a mistake, points at its line and keeps the last good email", async () => {
    await openOwn();
    await emailShows("Own p{{ headline }}/p");

    await typeInto("\nBROKEN");

    expect(await screen.findByText("This is from before the mistake in your template.")).toBeVisible();
    await emailShows("Own p{{ headline }}/p");
    expect(save()).toBeDisabled();
    expect(screen.getByText("Fix the template before you save.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Send this to me" })).toBeDisabled();

    editor().setSelectionRange(0, 0);
    await press("Line 2");
    expect(editor().selectionStart).toBe(STARTER.length + 1);
  });

  it("saves other changes in Standard with a broken template left in the form", async () => {
    await openOwn();
    await typeInto("BROKEN");
    await userEvent.click(screen.getByRole("radio", { name: "Standard" }));

    await waitFor(() => expect(save()).toBeEnabled());
    await userEvent.click(save());

    expect(putSettings).toHaveBeenCalledWith({ "email.template_mode": "standard" });
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    expect(editor()).toHaveValue(`${STARTER}BROKEN`);
  });

  it("warns before leaving with a template written behind Standard, but not for the untouched starter", async () => {
    let unsaved = false;
    show(AI, (_id, held) => (unsaved = held));
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: /Own template/ }));
    await waitFor(() => expect(editor()).toHaveValue(STARTER));
    expect(unsaved).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /Standard/ }));
    await waitFor(() => expect(unsaved).toBe(false));
    await userEvent.click(screen.getByRole("radio", { name: /Own template/ }));
    await typeInto("mine");
    await userEvent.click(screen.getByRole("radio", { name: /Standard/ }));
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
    expect(unsaved).toBe(true);
  });

  it("saves the template and reads the versions again", async () => {
    await openOwn();
    await typeInto("x");
    await waitFor(() => expect(save()).toBeEnabled());
    const reads = getEmailTemplate.mock.calls.length;

    await userEvent.click(save());

    expect(putSettings).toHaveBeenCalledWith({ "email.template": `${STARTER}x` });
    await waitFor(() => expect(getEmailTemplate.mock.calls.length).toBeGreaterThan(reads));
  });

  it("shows the sentence a refused save comes back with", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "Line 1: There is no “nope”."));
    await openOwn();
    await typeInto("x");
    await waitFor(() => expect(save()).toBeEnabled());

    await userEvent.click(save());

    expect(await screen.findByRole("alert")).toHaveTextContent("Line 1: There is no “nope”.");
  });

  it("sends the draft on screen for the chosen person", async () => {
    await openOwn();
    await typeInto("x");
    await emailShows("Own p{{ headline }}/px");

    await press("Send this to me");

    expect(await screen.findByText("Sent to you.")).toBeVisible();
    expect(sendEmailDraft).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ template_mode: "own", template: `${STARTER}x` }),
    );
  });

  it("puts the saved template back on Discard", async () => {
    await openOwn();
    await typeInto("x");

    await press("Discard");

    expect(editor()).toHaveValue(STARTER);
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
  });
});

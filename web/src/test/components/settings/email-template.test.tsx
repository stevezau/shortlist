import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { UnsavedContext } from "@/components/settings/unsaved";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { EmailDraft, EmailLook, Settings } from "@/lib/types";

import { emailShows, openTab, withHtml } from "./email-preview-support";

const getEmailPreview = vi.fn();
const getEmailTemplate = vi.fn();
const askEmailTemplate = vi.fn();
const sendEmailDraft = vi.fn();
const putSettings = vi.fn();
const ALEX = { user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com" };
let listed = [ALEX];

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
          people: listed,
          image_version: null,
        }),
      getEmailPreview: (userId: number, draft: EmailDraft) => getEmailPreview(userId, draft),
      getEmailTemplate: (look: EmailLook) => getEmailTemplate(look),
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

/**
 * As the server: a template holding "BROKEN" has a mistake on line 2, and draws nothing. One holding "UNFILLED" can't
 * be filled in for this person, who gets the Standard email.
 */
function built(draft: EmailDraft) {
  const broken = draft.template_mode === "own" && draft.template.includes("BROKEN");
  const unfilled = draft.template_mode === "own" && draft.template.includes("UNFILLED");
  const email = withHtml({
    subject: "1 film you might want",
    heading: draft.template_mode === "own" && !unfilled ? `Own ${draft.template.replace(/[<>]/g, "")}` : "Standard email",
    titles: [{ title: "Aftersun", year: 2022 }],
    ready: [],
  });
  return {
    ...email,
    html: broken ? "" : email.html,
    template_problem: broken
      ? { line: 2, message: "There is no “BROKEN”.", refused: true }
      : unfilled
        ? { line: 12, message: "This title has no year.", refused: false }
        : null,
    stop_line_added: draft.template_mode === "own" && !broken && !draft.template.includes("stop_link"),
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

const sendButton = () => screen.getByRole("button", { name: "Send this to me" });
const choose = (design: "Standard" | "Own template") =>
  userEvent.click(screen.getByRole("radio", { name: new RegExp(design) }));

beforeEach(() => {
  listed = [ALEX];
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

  it("starts from the look on the page, saved or not, until the starter has been edited", async () => {
    const looks: string[] = [];
    getEmailTemplate.mockImplementation((look: EmailLook) => {
      looks.push(look.style);
      return Promise.resolve({ starter: `<p>${look.style} ${look.button_color}</p>`, values: [], title_values: [], versions: [] });
    });
    show();
    await openTab("Look");
    await press("Dark");
    fireEvent.change(screen.getByLabelText("Watch button"), { target: { value: "#00aa66" } });

    await choose("Own template");
    await waitFor(() => expect(editor()).toHaveValue("<p>dark #00aa66</p>"));

    await choose("Standard");
    await press("Light");
    await choose("Own template");
    await waitFor(() => expect(editor()).toHaveValue("<p>light #00aa66</p>"));
    await typeInto("x");

    await choose("Standard");
    await press("Dark");
    await choose("Own template");
    await waitFor(() => expect(looks).toEqual(["dark", "light", "dark"]));
    expect(editor()).toHaveValue("<p>light #00aa66</p>x");
  });

  it("lays an unedited starter out again when the titles say what they are about, and leaves an emptied box alone", async () => {
    getEmailTemplate.mockImplementation((look: EmailLook) =>
      Promise.resolve({ starter: look.descriptions ? "<p>big</p>" : "<p>small</p>", values: [], title_values: [], versions: [] }),
    );
    show();
    await openTab("Look");
    await choose("Own template");
    await waitFor(() => expect(editor()).toHaveValue("<p>small</p>"));

    const about = async () => {
      await openTab("What’s in it");
      await userEvent.click(screen.getByRole("switch", { name: "What it’s about" }));
      await openTab("Look");
    };
    await about();
    await waitFor(() => expect(editor()).toHaveValue("<p>big</p>"));

    await userEvent.clear(editor());
    await about();
    await waitFor(() => expect(screen.getByRole("button", { name: "Start from Standard" })).toBeEnabled());
    expect(editor()).toHaveValue("");
  });

  it.each(["arrives late", "fails first"])("keeps what was typed before a starter that %s", async (how) => {
    let answer: (value: unknown) => void = () => {};
    const late = new Promise((resolve) => (answer = resolve));
    const starter = { starter: STARTER, values: [], title_values: [], versions: [] };
    if (how === "fails first") getEmailTemplate.mockRejectedValueOnce(new ApiError(500, "Not now."));
    else getEmailTemplate.mockReturnValue(late);
    show();
    await openTab("Look");
    await choose("Own template");
    if (how === "fails first") await screen.findByRole("button", { name: "Try again" });
    await typeInto("<p>typed</p>");

    if (how === "fails first") {
      getEmailTemplate.mockResolvedValue(starter);
      await press("Try again");
    } else await act(async () => answer(starter));

    await waitFor(() => expect(screen.getByRole("button", { name: "Start from Standard" })).toBeEnabled());
    expect(editor()).toHaveValue("<p>typed</p>");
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

  it.each([
    ["has a mistake", () => Promise.resolve(built({ template_mode: "own", template: "BROKEN" } as EmailDraft))],
    ["is still being checked", () => new Promise(() => {})],
  ])("saves a change that sends no template while the saved one %s", async (_why, answer) => {
    getEmailPreview.mockImplementation(answer);
    show({ ...OWN, "email.enabled": true });

    await userEvent.click(await screen.findByRole("switch", { name: "Send people the email" }));

    expect(save()).toBeEnabled();
    expect(screen.queryByText("Fix the template before you save.")).not.toBeInTheDocument();
    await userEvent.click(save());
    expect(putSettings).toHaveBeenCalledWith({ "email.enabled": false });
  });

  it("says who gets the Standard email when the template can't be filled in for them, and holds nothing back", async () => {
    await openOwn();

    await typeInto("UNFILLED");

    expect(
      await screen.findByText(
        "Alex gets the Standard email, because your template can’t be filled in for them: Line 12: This title has no year.",
      ),
    ).toBeVisible();
    await emailShows("Standard email");
    expect(save()).toBeEnabled();
    expect(sendButton()).toBeEnabled();
    expect(screen.queryByText("Fix the template before you save.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Line 12" })).not.toBeInTheDocument();
    expect(document.querySelector("pre b")).toBeNull();
  });

  it("does not offer the Standard email as the template's last good one", async () => {
    show({ ...AI, "email.template": "BROKEN" });
    await openTab("Look");
    await emailShows("Standard email");

    await choose("Own template");

    expect(await screen.findByText("Line 2: There is no “BROKEN”.", { selector: "p.text-sm" })).toBeVisible();
    expect(screen.queryByTitle(/^The email: /)).not.toBeInTheDocument();
  });

  it("forgets the last good email when the person changes", async () => {
    listed = [ALEX, { ...ALEX, user_id: 2, name: "Sam" }];
    await openOwn();
    await emailShows("Own p{{ headline }}/p");
    await typeInto("BROKEN");
    expect(await screen.findByText("This is from before the mistake in your template.")).toBeVisible();
    const person = screen.getByRole("combobox", { name: "Preview for" });

    await userEvent.selectOptions(person, "2");
    await waitFor(() => expect(screen.queryByTitle(/^The email: /)).not.toBeInTheDocument());
    await userEvent.selectOptions(person, "1");

    expect(screen.queryByTitle(/^The email: /)).not.toBeInTheDocument();
  });

  it("holds Save and the test email until the template has been checked", async () => {
    await openOwn();
    await waitFor(() => expect(sendButton()).toBeEnabled());
    let answer: () => void = () => {};
    getEmailPreview.mockImplementation(
      (_id: number, draft: EmailDraft) => new Promise((resolve) => (answer = () => resolve(built(draft)))),
    );
    const asked = getEmailPreview.mock.calls.length;

    await typeInto("x");

    expect(save()).toBeDisabled();
    expect(sendButton()).toBeDisabled();
    await waitFor(() => expect(getEmailPreview.mock.calls.length).toBeGreaterThan(asked));
    expect(save()).toBeDisabled();
    expect(sendButton()).toBeDisabled();
    answer();
    await waitFor(() => expect(save()).toBeEnabled());
    expect(sendButton()).toBeEnabled();
  });

  it("sends the words as they stand, before the preview has caught up", async () => {
    show();
    await openTab("Words");
    await waitFor(() => expect(sendButton()).toBeEnabled());

    await userEvent.type(screen.getByRole("textbox", { name: "Subject" }), "Friday");
    await userEvent.click(sendButton());

    expect(sendEmailDraft).toHaveBeenCalledWith(1, expect.objectContaining({ subject: "Friday" }));
  });

  it("asks the AI about the template as edited, with the words typed", async () => {
    await openOwn();
    await typeInto("x");

    await askFor("Blue headings");

    expect(askEmailTemplate).toHaveBeenCalledWith({ template: `${STARTER}x`, change: "Blue headings" });
  });

  it("drops the AI's answer when the changes were discarded while it worked", async () => {
    let answer: (value: unknown) => void = () => {};
    askEmailTemplate.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await openOwn();
    await typeInto("x");
    await askFor("Blue headings");

    await press("Discard");
    await act(async () => answer({ template: "<h1>blue</h1>", said: "Made the headings blue." }));

    expect(editor()).toHaveValue(STARTER);
    expect(screen.queryByText("Made the headings blue.")).not.toBeInTheDocument();
  });

  it("does not warn about an untouched starter after the server's starter has moved on", async () => {
    let unsaved = false;
    show(AI, (_id, held) => (unsaved = held));
    await openTab("Look");
    await choose("Own template");
    await waitFor(() => expect(editor()).toHaveValue(STARTER));
    await choose("Standard");
    getEmailTemplate.mockResolvedValue({ starter: "<p>new colours</p>", values: [], title_values: [], versions: [] });
    await press("Dark");
    await userEvent.click(save());
    const reads = getEmailTemplate.mock.calls.length;
    await choose("Own template");
    await waitFor(() => expect(getEmailTemplate.mock.calls.length).toBeGreaterThan(reads));

    await choose("Standard");

    await waitFor(() => expect(unsaved).toBe(false));
  });

  it("says Shortlist adds a stop link only when the server did", async () => {
    getEmailPreview.mockImplementation((_id: number, draft: EmailDraft) =>
      Promise.resolve({ ...built(draft), stop_line_added: draft.template.includes("x") }),
    );
    await openOwn();
    const words = "The template has no stop link, so Shortlist adds one at the end.";
    await emailShows("Own p{{ headline }}/p");
    expect(screen.queryByText(words)).not.toBeInTheDocument();

    await typeInto("x stop_link");

    expect(await screen.findByText(words)).toBeVisible();
  });
});

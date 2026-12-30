import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "@/components/layout/app-shell";
import type * as ApiModule from "@/lib/api";
import { ApiError, type AskEvent } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { AssistantChangeReview } from "@/lib/types";
import { IssuePage } from "@/pages/issue";

const { getAsk, streamAsk, getChange, applyChange, supportStatus } = vi.hoisted(() => ({
  supportStatus: vi.fn(),
  getAsk: vi.fn(),
  streamAsk: vi.fn<typeof ApiModule.streamAsk>(),
  getChange: vi.fn(),
  applyChange: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  // Every other call the shell makes is left unanswered; none of them matters here.
  const unanswered = Object.fromEntries(Object.keys(actual.api).map((key) => [key, () => new Promise(() => {})]));
  return {
    ...actual,
    streamAsk,
    api: {
      ...unanswered,
      getAsk,
      getAssistantChange: getChange,
      applyAskChange: applyChange,
      supportStatus,
      supportReportZipUrl: () => "/api/support/report.zip",
    },
  };
});

const PRIVATELY = "https://github.com/stevezau/shortlist/security/policy";

const CHANGE: AssistantChangeReview = {
  change_id: "chg1",
  grant_id: "grt_ask_1",
  client_id: "shortlist:ask",
  kind: "row.create",
  summary: { description: "Add a Christmas row" },
  requirements: {},
  effects: [],
  lines: { change: ["Name: Christmas."], access: [], after: ["Builds it on the next run."] },
  first_delivery: false,
  content_hash: "hash1",
  expires_at: "2099-01-01T00:00:00Z",
  approved: false,
  operation_id: null,
};

function done(text: string, changeIds: string[] = []): AskEvent {
  return { type: "done", text, change_ids: changeIds, tokens: 10, error: null };
}

function answer(...events: AskEvent[]) {
  streamAsk.mockImplementation((_body, onEvent) => {
    events.forEach(onEvent);
    return Promise.resolve();
  });
}

function renderShell(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/rows"]}>
        <AppShell />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

function renderIssuePage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/issue"]}>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="issue" element={<IssuePage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The sidebar and the phone header each have a button; jsdom shows both. */
async function openPanel() {
  const [button] = await screen.findAllByRole("button", { name: "Ask Shortlist" });
  await userEvent.click(button!);
}

async function askQuestion(text = "What is new?") {
  renderShell();
  await openPanel();
  await userEvent.click(screen.getByRole("button", { name: "OK" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Your question" }), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

describe("Ask Shortlist", () => {
  beforeEach(() => {
    getAsk.mockReset().mockResolvedValue({ available: true, provider: "anthropic" });
    streamAsk.mockReset();
    getChange.mockReset().mockResolvedValue(CHANGE);
    applyChange.mockReset().mockResolvedValue({ operation_id: "op1", status: "completed" });
  });

  it("without an AI, says how to connect one and takes no question", async () => {
    // Accepted for this provider before it was removed.
    localStorage.setItem("shortlist:ask-notice", "none");
    getAsk.mockResolvedValue({ available: false, provider: "none" });
    renderShell();
    await openPanel();

    expect(screen.getByText(/Ask Shortlist needs an AI to answer you/)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Your question" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();

    const connect = screen.getByRole("link", { name: "Connect an AI" });
    expect(connect).toHaveAttribute("href", "/settings/connections#connections-ai");
    expect(within(screen.getByRole("dialog")).getByRole("link", { name: "Have an issue?" })).toHaveAttribute("href", "/issue");
    await userEvent.click(connect);
    expect(screen.queryByText(/Ask Shortlist needs an AI/)).not.toBeInTheDocument();
  });

  it.each([
    ["chatgpt", "OpenAI"],
    ["claude", "Anthropic"],
    ["copilot", "GitHub"],
    ["grok", "xAI"],
    ["google", "Google"],
  ])("names who gets the questions on a %s plan", async (plan, company) => {
    getAsk.mockResolvedValue({ available: true, provider: `plan:${plan}` });
    renderShell();
    await openPanel();

    expect(await screen.findByText(new RegExp(`their names and what they watched to ${company}\\.`))).toBeInTheDocument();
  });

  it("nothing sends before the notice is accepted", async () => {
    renderShell();
    await openPanel();

    expect(screen.getByText(/send their names and what they watched to Claude/)).toBeInTheDocument();
    expect(screen.getByText(/errors, failed jobs and the last runs, which can name people/)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Your question" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(streamAsk).not.toHaveBeenCalled();
  });

  it("a long answer is shown from its first line", async () => {
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    answer(done("The first line.\n\nThe last line."));
    await askQuestion();

    const first = await screen.findByText("The first line.");
    const shown = scrolled.mock.instances.at(-1) as unknown as Element;
    expect(shown).toContainElement(first);
    expect(shown).not.toContainElement(screen.getByText("What is new?"));
    expect(scrolled.mock.lastCall).toEqual([{ block: "start" }]);
  });

  it("status then answer", async () => {
    let emit: (event: AskEvent) => void = () => {};
    let finish: () => void = () => {};
    streamAsk.mockImplementation((_body, onEvent) => {
      emit = onEvent;
      return new Promise<void>((resolve) => (finish = resolve));
    });
    await askQuestion();

    emit({ type: "status", text: "Reading your rows" });
    expect(await screen.findByText("Reading your rows")).toBeInTheDocument();
    emit(done("You have **two** rows."));
    finish();

    expect(await screen.findByText("two")).toBeInTheDocument();
    await vi.waitFor(() => expect(screen.queryByText("Reading your rows")).not.toBeInTheDocument());
    expect(streamAsk.mock.calls[0]![0]).toEqual({
      messages: [{ role: "owner", text: "What is new?" }],
      page: "/rows",
      private_report: false,
    });
  });

  it("external links, protocol-relative links, images and raw HTML are not rendered", async () => {
    answer(
      done(
        "[out](https://evil.example/a) [slash](//evil.example/b) ![pic](https://evil.example/c.png)\n\n" +
          '<img src="https://evil.example/d.png"><a href="https://evil.example/e">raw</a>\n\n[Rows](/rows)',
      ),
    );
    await askQuestion();

    const link = await screen.findByRole("link", { name: "Rows" });
    const log = screen.getByRole("log");
    expect(log).toHaveTextContent("out slash");
    expect(log.querySelectorAll("a")).toHaveLength(1);
    expect(log.querySelector("img")).toBeNull();
    expect(link).toHaveAttribute("href", "/rows");
  });

  it("only Do it applies, and sends the content hash", async () => {
    answer(done("I prepared it.", ["chg1"]));
    await askQuestion("Set up a Christmas row");

    const doIt = await screen.findByRole("button", { name: "Do it" });
    expect(screen.getByText("Add a Christmas row")).toBeInTheDocument();
    expect(applyChange).not.toHaveBeenCalled();
    await userEvent.click(doIt);

    expect(await screen.findByText("Done.")).toBeInTheDocument();
    expect(applyChange).toHaveBeenCalledWith("chg1", "hash1");
  });

  it("a new row that is done says when it reaches Plex, with a link to it", async () => {
    getChange.mockResolvedValue({ ...CHANGE, first_delivery: true });
    answer(done("I prepared it.", ["chg1"]));
    await askQuestion("Set up a Christmas row");
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));

    const status = (await screen.findByText(/The row goes on Plex the next time it runs/)).closest("p")!;
    expect(status).toHaveTextContent("Done. The row goes on Plex the next time it runs. See it on Rows.");
    expect(status.querySelector("a")).toHaveAttribute("href", "/rows");
  });

  it("a change to a row already on Plex is only done", async () => {
    getChange.mockResolvedValue({ ...CHANGE, summary: { description: "Change the row “Weekend picks”." } });
    answer(done("I prepared it.", ["chg1"]));
    await askQuestion("Make Weekend picks 20 titles");
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));

    expect(await screen.findByText("Done.")).toBeInTheDocument();
    expect(screen.queryByText(/goes on Plex/)).not.toBeInTheDocument();
  });

  it("what a change can touch is folded away, and opens", async () => {
    getChange.mockResolvedValue({ ...CHANGE, lines: { ...CHANGE.lines, access: ["Rows: Christmas."] } });
    answer(done("I prepared it.", ["chg1"]));
    await askQuestion("Set up a Christmas row");

    const access = await screen.findByText("Rows: Christmas.");
    expect(access).not.toBeVisible();
    await userEvent.click(screen.getByText("What it can touch"));

    expect(access).toBeVisible();
  });

  it("a stale change shows the server's message", async () => {
    answer(done("I prepared it.", ["chg1"]));
    applyChange.mockRejectedValue(new ApiError(409, "Rows changed since this was prepared. Ask again."));
    await askQuestion();

    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));

    expect(await screen.findByText("Rows changed since this was prepared. Ask again.")).toBeInTheDocument();
    expect(screen.queryByText("Done.")).not.toBeInTheDocument();
  });

  it("Stop aborts", async () => {
    streamAsk.mockImplementation(() => new Promise<void>(() => {}));
    await askQuestion();

    await userEvent.click(screen.getByRole("button", { name: "Stop" }));

    expect(streamAsk.mock.calls[0]![2].aborted).toBe(true);
    expect(screen.getByText("Stopped.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Your question" })).toHaveFocus();
  });

  it("Clear returns focus to the question box", async () => {
    answer(done("Two rows."));
    await askQuestion();

    await userEvent.click(await screen.findByRole("button", { name: "Clear" }));

    expect(screen.getByRole("textbox", { name: "Your question" })).toHaveFocus();
  });

  it("keeps one status region and only changes its text", async () => {
    let emit: (event: AskEvent) => void = () => {};
    streamAsk.mockImplementation((_body, onEvent) => {
      emit = onEvent;
      return new Promise<void>(() => {});
    });
    renderShell();
    await openPanel();
    const region = within(screen.getByRole("dialog")).getByRole("status");
    expect(region).toHaveTextContent("");

    await userEvent.click(screen.getByRole("button", { name: "OK" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your question" }), "What is new?{Enter}");
    act(() => emit({ type: "status", text: "Reading your rows" }));

    expect(within(screen.getByRole("dialog")).getByRole("status")).toBe(region);
    expect(region).toHaveTextContent("Reading your rows");
  });

  it("a change still applying can't be applied again after reopening", async () => {
    answer(done("I prepared it.", ["chg1"]));
    applyChange.mockReturnValue(new Promise(() => {}));
    await askQuestion();
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));

    await userEvent.keyboard("{Escape}");
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await openPanel();

    expect(await screen.findByRole("button", { name: "Do it" })).toBeDisabled();
    expect(applyChange).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a change that can't be loaded", () => getChange.mockRejectedValue(new Error("boom")), "Couldn’t load this change."],
    [
      "an expired change",
      () => getChange.mockResolvedValue({ ...CHANGE, expires_at: "2000-01-01T00:00:00Z" }),
      "This change has expired. Ask again.",
    ],
  ])("words %s", async (_what, arrange, words) => {
    arrange();
    answer(done("I prepared it.", ["chg1"]));
    await askQuestion();

    expect(await screen.findByText(words, { exact: false })).toBeInTheDocument();
  });

  it("a bug report can be read, changed, looked for and opened on GitHub, and sends nothing itself", async () => {
    const report = { title: "Seasonal row fails", what_happened: "It fails.", expected: "It works.", error: "KeyError" };
    answer({ ...done("This looks like a bug."), bug_report: report } as AskEvent);
    await askQuestion("Why does it fail?");

    expect(await screen.findByText("Bug report, ready to check")).toBeInTheDocument();
    expect(screen.getByText("Nothing is posted until you press Submit on GitHub.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Read and edit" }));
    await userEvent.type(screen.getByRole("textbox", { name: "What happened" }), " Every night.");

    const onGitHub = new URL(screen.getByRole<HTMLAnchorElement>("link", { name: "Open on GitHub" }).href);
    expect(onGitHub.pathname).toBe("/stevezau/shortlist/issues/new");
    expect(onGitHub.searchParams.get("title")).toBe("Seasonal row fails");
    expect(onGitHub.searchParams.get("body")).toContain("It fails. Every night.");
    const looked = new URL(screen.getByRole<HTMLAnchorElement>("link", { name: "See if it’s already reported" }).href);
    expect(looked.searchParams.get("q")).toBe("is:issue (Seasonal OR fails)");
    expect(screen.getByRole("link", { name: "Report it privately" })).toHaveAttribute("href", PRIVATELY);
  });

  it("a privacy problem gets the private way to report it, and no bug report", async () => {
    answer({ ...done("That is a privacy problem."), private_report: true } as AskEvent);
    await askQuestion("Someone sees another person's row");

    expect(await screen.findByRole("link", { name: "Report it privately" })).toHaveAttribute("href", PRIVATELY);
    expect(screen.queryByRole("link", { name: "Open on GitHub" })).not.toBeInTheDocument();
    expect(streamAsk.mock.calls[0]![0].private_report).toBe(false);

    // Every later question says so, or a follow-up could still get a public report about it.
    await userEvent.type(screen.getByRole("textbox", { name: "Your question" }), "Write me a bug report");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(streamAsk).toHaveBeenCalledTimes(2));
    expect(streamAsk.mock.calls[1]![0].private_report).toBe(true);
  });

  describe("from Have an issue?", () => {
    const ASKED = "The rows are late";

    async function askOnThePage(question = ASKED) {
      const box = await screen.findByRole("textbox", { name: "What's going wrong?" });
      if (question) await userEvent.type(box, question);
      await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    }

    beforeEach(() => {
      localStorage.setItem("shortlist:ask-notice", "anthropic");
      supportStatus.mockReset().mockResolvedValue({ enabled: false, expires_at: null, seconds_remaining: 0 });
    });

    it("a question asked on the page is answered in the panel", async () => {
      answer(done("Last night's run failed."));
      renderIssuePage();
      await askOnThePage();

      const panel = await screen.findByRole("dialog", { name: "Ask Shortlist" });
      expect(await within(panel).findByText("Last night's run failed.")).toBeInTheDocument();
      expect(within(panel).getByText(ASKED)).toBeInTheDocument();
      expect(within(panel).getByRole("textbox", { name: "Your question" })).toHaveValue("");
      expect(streamAsk).toHaveBeenCalledOnce();
      expect(streamAsk.mock.calls[0]![0]).toEqual({
        messages: [{ role: "owner", text: ASKED }],
        page: "/issue",
        private_report: false,
      });
    });

    it("the question waits for the notice, and is sent when it is accepted", async () => {
      localStorage.clear();
      answer(done("Last night's run failed."));
      renderIssuePage();
      await askOnThePage();

      expect(await screen.findByRole("textbox", { name: "Your question" })).toHaveValue(ASKED);
      expect(streamAsk).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: "OK" }));
      expect(await screen.findByText("Last night's run failed.")).toBeInTheDocument();
      expect(streamAsk).toHaveBeenCalledOnce();
    });

    it("a browser that keeps no storage asks once, then sends each question", async () => {
      localStorage.clear();
      const refuse = () => {
        throw new Error("storage is off");
      };
      const stored = [
        vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse),
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse),
      ];
      try {
        answer(done("Last night's run failed."));
        renderIssuePage();
        await askOnThePage("The first one");
        await userEvent.click(await screen.findByRole("button", { name: "OK" }));
        await userEvent.click(screen.getByRole("button", { name: "Close" }));
        await askOnThePage();

        await waitFor(() => expect(streamAsk).toHaveBeenCalledTimes(2));
        expect(streamAsk.mock.calls[1]![0].messages.at(-1)).toEqual({ role: "owner", text: ASKED });
      } finally {
        stored.forEach((spy) => spy.mockRestore());
      }
    });

    it("OK sends only what a page asked, never something half typed", async () => {
      const client = renderShell();
      await openPanel();
      await userEvent.type(screen.getByRole("textbox", { name: "Your question" }), "Half a");
      getAsk.mockResolvedValue({ available: true, provider: "openai" });
      await act(() => client.invalidateQueries({ queryKey: queryKeys.ask }));
      await userEvent.click(await screen.findByRole("button", { name: "OK" }));

      expect(screen.getByRole("textbox", { name: "Your question" })).toHaveValue("Half a");
      expect(streamAsk).not.toHaveBeenCalled();
    });

    it("a question asked while another is being answered stays in the box", async () => {
      streamAsk.mockReturnValue(new Promise(() => {}));
      renderIssuePage();
      await askOnThePage("The first one");
      await userEvent.click(await screen.findByRole("button", { name: "Close" }));
      await askOnThePage();

      expect(await screen.findByRole("textbox", { name: "Your question" })).toHaveValue(ASKED);
      expect(streamAsk).toHaveBeenCalledOnce();
    });

    it("an empty box only opens the panel", async () => {
      renderIssuePage();
      await askOnThePage("");

      expect(await screen.findByRole("dialog", { name: "Ask Shortlist" })).toBeInTheDocument();
      expect(streamAsk).not.toHaveBeenCalled();
    });

    it("without an AI there is no box, and a line under the problems says how to connect one", async () => {
      getAsk.mockResolvedValue({ available: false, provider: "none" });
      renderIssuePage();

      expect(await screen.findByRole("heading", { name: "What's the problem?" })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Connect an AI" })).toHaveAttribute(
        "href",
        "/settings/connections#connections-ai",
      );
      expect(screen.queryByRole("textbox", { name: "What's going wrong?" })).not.toBeInTheDocument();
    });
  });
});

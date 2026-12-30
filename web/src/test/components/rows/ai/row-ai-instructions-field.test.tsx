import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowAiInstructionsField, type RowHistory } from "@/components/rows/ai/row-ai-instructions-field";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AiInstructionsInert } from "@/lib/rows/sources";
import type { AiInstructions, Settings } from "@/lib/types";

const { getSettings, previewWebPrompt } = vi.hoisted(() => ({
  getSettings: vi.fn(),
  previewWebPrompt: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { getSettings: () => getSettings(), previewWebPrompt: (body: unknown) => previewWebPrompt(body) },
}));

type Props = {
  value: AiInstructions;
  onChange?: (next: AiInstructions) => void;
  otherSources?: string[];
  backend?: string;
  inert?: AiInstructionsInert;
  recency?: number | null;
  history?: RowHistory;
};

const INHERITS_HISTORY: RowHistory = { favourite_count: null, older_count: null, max_seeds: null };

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function renderField({
  value,
  onChange = vi.fn(),
  otherSources = [],
  backend = "native",
  inert = null,
  recency = null,
  history = INHERITS_HISTORY,
}: Props) {
  render(
    wrap(
      <RowAiInstructionsField
        value={value}
        onChange={onChange}
        otherSources={otherSources}
        backend={backend}
        inert={inert}
        recency={recency}
        history={history}
      />,
    ),
  );
}

/** A parent that holds the value, as the row editor's draft does. */
function renderLive(initial: AiInstructions, onChange: (next: AiInstructions) => void) {
  function Harness() {
    const [value, setValue] = useState(initial);
    return (
      <RowAiInstructionsField
        value={value}
        onChange={(next) => {
          onChange(next);
          setValue(next);
        }}
        otherSources={[]}
        backend="native"
        inert={null}
        recency={null}
        history={INHERITS_HISTORY}
      />
    );
  }
  render(wrap(<Harness />));
}

describe("RowAiInstructionsField", () => {
  beforeEach(() => {
    getSettings.mockReset();
    getSettings.mockResolvedValue({} as Settings);
    previewWebPrompt.mockReset();
    previewWebPrompt.mockResolvedValue({ backend: "native", system: "", builtin_guidance: "BUILT IN", inert: false });
  });

  it("shows the default text and no textarea when the row uses the default", async () => {
    renderField({ value: { mode: "default", text: "" } });
    expect(screen.getByRole("button", { name: "Use the default" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(await screen.findByText("BUILT IN")).toBeInTheDocument();
    expect(previewWebPrompt).toHaveBeenCalledWith({});
  });

  it("shows the server-wide instructions as the default when the owner has written some", async () => {
    getSettings.mockResolvedValue({ "llm_web.instructions": "Favour classics." } as Settings);
    renderField({ value: { mode: "default", text: "" } });
    expect(await screen.findByText("Favour classics.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings → Defaults → Where picks come from" })).toHaveAttribute(
      "href",
      "/settings/defaults#sources",
    );
    expect(previewWebPrompt).not.toHaveBeenCalled();
  });

  it("asks for the default text that goes with the row's own Recent releases", async () => {
    renderField({ value: { mode: "default", text: "" }, recency: -0.5 });

    expect(await screen.findByText("BUILT IN")).toBeInTheDocument();
    expect(previewWebPrompt).toHaveBeenCalledWith({ recency: -0.5 });
  });

  it("switching to Add to the default reveals a 2000-character textarea and reports the change", async () => {
    const onChange = vi.fn();
    renderLive({ mode: "default", text: "" }, onChange);
    await userEvent.click(screen.getByRole("button", { name: "Add to the default" }));
    expect(onChange).toHaveBeenCalledWith({ mode: "add", text: "" });
    expect(screen.getByRole("textbox", { name: "Also tell the AI" })).toHaveAttribute("maxlength", "2000");
    expect(screen.getByText("Added after the default instructions, for this row only.")).toBeInTheDocument();
    expect(screen.getByText("You can use {count}, {year} and {last_year}.")).toBeInTheDocument();
  });

  it("writing your own offers the placeholders, a reset, and what Shortlist always adds", async () => {
    const onChange = vi.fn();
    renderField({ value: { mode: "own", text: "Any decade." }, onChange });
    expect(screen.getByRole("textbox", { name: "Your instructions" })).toHaveAttribute("maxlength", "2000");
    expect(screen.getByText("You can use {count}, {year} and {last_year}.")).toBeInTheDocument();
    expect(screen.getByText("Shortlist always adds these")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reset to the default" }));
    expect(onChange).toHaveBeenCalledWith({ mode: "default", text: "Any decade." });
  });

  it("warns that a row with its own instructions may make its own AI call", () => {
    renderField({ value: { mode: "add", text: "x" } });
    expect(screen.getByText(/can't share one AI web search/)).toBeInTheDocument();
  });

  it("names the sources that won't read the instructions", () => {
    renderField({ value: { mode: "add", text: "x" }, otherSources: ["Similar titles (TMDB)", "Related titles (Trakt)"] });
    expect(screen.getByText(/Similar titles \(TMDB\) and Related titles \(Trakt\) don't read these instructions/)).toBeInTheDocument();
  });

  it("says doesn't when only one other source won't read the instructions", () => {
    renderField({ value: { mode: "add", text: "x" }, otherSources: ["Similar titles (TMDB)"] });
    expect(
      screen.getByText("Similar titles (TMDB) doesn't read these instructions, so this row will be a mix."),
    ).toBeInTheDocument();
  });

  it("asks for the instructions when a row adds to or replaces the default with nothing written", () => {
    const message = "Write the instructions, or choose Use the default.";
    renderField({ value: { mode: "add", text: "" } });
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Also tell the AI" })).toHaveAccessibleDescription(
      expect.stringContaining(message),
    );
    cleanup();
    renderField({ value: { mode: "own", text: "   " } });
    expect(screen.getByText(message)).toBeInTheDocument();
    cleanup();
    renderField({ value: { mode: "add", text: "x" } });
    expect(screen.queryByText(message)).toBeNull();
    cleanup();
    renderField({ value: { mode: "default", text: "" } });
    expect(screen.queryByText(message)).toBeNull();
  });

  it("lists three or more sources with commas and a final and", () => {
    renderField({ value: { mode: "add", text: "x" }, otherSources: ["Similar titles (TMDB)", "Popular in their favourite genres (TMDB)", "Related titles (Trakt)"] });
    expect(
      screen.getByText("Similar titles (TMDB), Popular in their favourite genres (TMDB) and Related titles (Trakt) don't read these instructions, so this row will be a mix."),
    ).toBeInTheDocument();
  });

  it("says the instructions do nothing on Exa without an AI provider", () => {
    renderField({ value: { mode: "add", text: "x" }, backend: "exa", inert: "no_provider" });
    expect(
      screen.getByText(
        "With no AI provider, Exa's titles are used as found, so these instructions have no effect. Add an AI provider in Settings → Connections.",
      ),
    ).toBeInTheDocument();
  });

  it("says the instructions do nothing yet on any other backend without an AI provider", () => {
    renderField({ value: { mode: "add", text: "x" }, backend: "native", inert: "no_provider" });
    expect(
      screen.getByText(
        "AI web search needs an AI provider, so these instructions have no effect yet. Add one in Settings → Connections.",
      ),
    ).toBeInTheDocument();
  });

  it("says the instructions do nothing on native search when the AI provider can't search for itself", () => {
    renderField({ value: { mode: "add", text: "x" }, backend: "native", inert: "no_native_search" });
    expect(
      screen.getByText(
        "Your AI provider can't search the web itself, so these instructions have no effect. Choose Exa, SearXNG or Keenable in Settings → Connections.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/needs an AI provider/)).toBeNull();
  });

  it.each(["exa", "searxng", "keenable", "native"])("says nothing extra when the AI reads the instructions on %s", (backend) => {
    renderField({ value: { mode: "add", text: "x" }, backend });
    expect(screen.queryByText(/have no effect/)).toBeNull();
  });

  it("shows exactly what's sent when opened", async () => {
    previewWebPrompt.mockResolvedValue({ backend: "native", system: "SYSTEM TEXT", builtin_guidance: "", inert: false });
    renderField({ value: { mode: "add", text: "x" } });
    expect(previewWebPrompt).not.toHaveBeenCalled();
    await userEvent.click(screen.getByText("What's sent"));
    expect(await screen.findByText(/SYSTEM TEXT/)).toBeInTheDocument();
    expect(previewWebPrompt).toHaveBeenCalledWith({ ai_instructions: { mode: "add", text: "x" } });
    expect(screen.getByText(/Then the person's 20 most recent watches are added, and the AI finds the titles itself/)).toBeInTheDocument();
    expect(screen.queryByText(/what the search found/)).toBeNull();
  });

  it.each([
    ["native", "favourites, older watches and ratings are added, and the AI finds the titles itself"],
    ["exa", "favourites, older watches and ratings are added, with what the search found"],
  ])("says favourites and older watches are sent too for a row that searches them (%s)", async (backend, footnote) => {
    previewWebPrompt.mockResolvedValue({ backend, system: "SYSTEM TEXT", builtin_guidance: "", inert: false, wide: true });
    const history = { favourite_count: 3, older_count: null, max_seeds: 30 };
    renderField({ value: { mode: "add", text: "x" }, backend, history });
    await userEvent.click(screen.getByText("What's sent"));
    expect(await screen.findByText(new RegExp(footnote))).toBeInTheDocument();
    expect(screen.queryByText(/20 most recent/)).toBeNull();
    expect(previewWebPrompt).toHaveBeenCalledWith({
      ai_instructions: { mode: "add", text: "x" },
      favourite_count: 3,
      max_seeds: 30,
    });
  });

  it.each([
    ["default", { mode: "default", text: "" }, true],
    ["add", { mode: "add", text: "x" }, true],
    ["own", { mode: "own", text: "x" }, false],
  ] as const)("native footnote mentions the recent-releases line only when it is sent (%s)", async (_name, value, sent) => {
    previewWebPrompt.mockResolvedValue({ backend: "native", system: "SYSTEM TEXT", builtin_guidance: "", inert: false });
    renderField({ value: { ...value } });
    await userEvent.click(screen.getByText("What's sent"));
    await screen.findByText(/SYSTEM TEXT/);
    const line = screen.queryByText(/asking for titles released in the last two years/);
    expect(line !== null).toBe(sent);
  });

  it("leaves the recent-releases line out when the server-wide text replaces the default", async () => {
    getSettings.mockResolvedValue({ "llm_web.instructions": "Favour classics." } as Settings);
    previewWebPrompt.mockResolvedValue({ backend: "native", system: "SYSTEM TEXT", builtin_guidance: "", inert: false });
    renderField({ value: { mode: "add", text: "x" } });
    await userEvent.click(screen.getByText("What's sent"));
    await screen.findByText(/SYSTEM TEXT/);
    expect(screen.queryByText(/asking for titles released/)).toBeNull();
  });

  it.each(["exa", "searxng", "keenable"])("says what else is sent on %s, without the recent-releases line", async (backend) => {
    const footnote = "Then the person's 20 most recent watches and what the search found are added.";
    previewWebPrompt.mockResolvedValue({ backend, system: "SYSTEM TEXT", builtin_guidance: "BUILT IN", inert: false });
    // On the default wording, which appears only once the settings have loaded: before that the line is
    // held back on every backend, so its absence would prove nothing.
    renderField({ value: { mode: "default", text: "" }, backend });
    expect(await screen.findByText("BUILT IN")).toBeInTheDocument();
    await userEvent.click(screen.getByText("What's sent"));
    expect(await screen.findByText(footnote)).toBeInTheDocument();
    expect(screen.queryByText(/asking for titles released/)).toBeNull();
  });

  it.each([
    ["the built-in wording", previewWebPrompt],
    ["the settings", getSettings],
  ])("offers a retry when %s can't be read for the default instructions", async (_name, read) => {
    read.mockRejectedValueOnce(new Error("boom"));
    renderField({ value: { mode: "default", text: "" } });
    expect(await screen.findByText("Couldn't load the default instructions.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("BUILT IN")).toBeInTheDocument();
  });

  it("says why the preview can't load, when the server gave a reason", async () => {
    previewWebPrompt.mockRejectedValueOnce(new ApiError(500, "The database is locked."));
    renderField({ value: { mode: "add", text: "x" } });
    await userEvent.click(screen.getByText("What's sent"));
    expect(await screen.findByText("The database is locked.")).toBeInTheDocument();
  });

  it("offers a retry when the preview can't load", async () => {
    previewWebPrompt.mockRejectedValueOnce(new Error("boom"));
    renderField({ value: { mode: "add", text: "x" } });
    await userEvent.click(screen.getByText("What's sent"));
    expect(await screen.findByText("Couldn't load the preview.")).toBeInTheDocument();
    previewWebPrompt.mockResolvedValue({ backend: "native", system: "SYSTEM TEXT", builtin_guidance: "", inert: false });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/SYSTEM TEXT/)).toBeInTheDocument();
  });
});

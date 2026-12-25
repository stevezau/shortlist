import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AiWebSearchCard } from "@/components/settings/ai-web-search-card";
import type { Settings } from "@/lib/types";

function renderCard(settings: Record<string, string>, enabled = true) {
  render(
    <AiWebSearchCard
      settings={settings as unknown as Settings}
      enabled={enabled}
      onToggle={() => {}}
    />,
  );
}

const OLLAMA = { "curator.provider": "openai_compatible" };
const CLAUDE = { "curator.provider": "anthropic" };
const SEARX = { "searxng.url": "http://searx.local:8080" };
const EXA = { "exa.apikey": "•••••" };

describe("AiWebSearchCard", () => {
  it("does not duplicate the backend picker that lives in Connections", () => {
    // The same control rendered in two places with no way to tell which was authoritative. This
    // card owns whether the source runs; Connections owns which service it runs through.
    renderCard({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" });
    expect(
      screen.queryByRole("button", { name: "SearXNG" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/SearXNG address/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Exa API key/i)).not.toBeInTheDocument();
  });

  it("still names the backend it will search with, and links to where to change it", () => {
    // Not duplicating the control must not mean hiding what it is — "on" has to be readable.
    renderCard({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" });
    expect(screen.getByText(/your SearXNG instance/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /change it in Connections/i }),
    ).toHaveAttribute("href", "#connections");
  });

  it("names the provider's own search when that is the backend", () => {
    renderCard({ ...CLAUDE, "llm_web.search_provider": "native" });
    expect(
      screen.getByText(/your AI provider’s own search/),
    ).toBeInTheDocument();
  });

  it("says so when the chosen backend has not been set up", () => {
    renderCard({ ...OLLAMA, "llm_web.search_provider": "searxng" });
    expect(
      screen.getByText(/No SearXNG address is saved yet/),
    ).toBeInTheDocument();
  });

  it("tells an Ollama owner why the provider's own search cannot work", () => {
    renderCard({ ...OLLAMA, "llm_web.search_provider": "native" });
    expect(
      screen.getByText(/can’t search the web on its own/),
    ).toBeInTheDocument();
  });

  it("reports a missing AI provider ahead of any backend detail", () => {
    renderCard({ ...SEARX, "llm_web.search_provider": "searxng" });
    expect(screen.getByText(/needs an AI provider/)).toBeInTheDocument();
  });

  it("is silent about problems once the source can actually run", () => {
    renderCard({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" });
    expect(screen.queryByText(/saved yet/)).not.toBeInTheDocument();
    expect(screen.queryByText(/needs an AI provider/)).not.toBeInTheDocument();
  });

  it("keeps stating the JSON prerequisite while SearXNG is the backend", () => {
    // A stock SearXNG serves HTML only and refuses us with a 403; the failure is otherwise silent.
    renderCard({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" });
    expect(screen.getByText(/search\.formats/)).toBeInTheDocument();
  });

  it("does not nag about JSON when the backend isn't SearXNG", () => {
    renderCard({ ...OLLAMA, ...EXA, "llm_web.search_provider": "exa" });
    expect(screen.queryByText(/search\.formats/)).not.toBeInTheDocument();
  });

  it("ends the backend name with a full stop, no space before it", () => {
    renderCard({ ...OLLAMA, ...EXA, "llm_web.search_provider": "exa" });
    const line = screen.getByText("Exa").closest("p");
    expect(line?.textContent).toBe("Searching with Exa. Change it in Connections.");
  });

  it("leaves vendor billing and limits out of the card", () => {
    renderCard({ ...OLLAMA, ...EXA, "llm_web.search_provider": "exa" });
    expect(screen.queryByText(/free tier/i)).not.toBeInTheDocument();
    expect(screen.getByText(/one search per recent watch/)).toBeInTheDocument();
  });

  it("does not describe per-watch searching on the provider's own backend", () => {
    // That line (one search per recent watch, capped) is only true of the external path. `native` is the DEFAULT now, so it is what most owners read.
    renderCard({ ...CLAUDE, "llm_web.search_provider": "native" });
    expect(screen.queryByText(/one search per recent watch/)).not.toBeInTheDocument();
    expect(screen.queryByText(/AI tokens/)).not.toBeInTheDocument();
  });

  it("does describe it on an external backend, where it is true", () => {
    renderCard({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" });
    expect(screen.getByText(/one search per recent watch/)).toBeInTheDocument();
  });

  it("shows none of the detail while the source is switched off", () => {
    renderCard(
      { ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" },
      false,
    );
    expect(screen.queryByText(/Searching with/)).not.toBeInTheDocument();
    expect(screen.queryByText(/one search per recent watch/)).not.toBeInTheDocument();
    expect(screen.queryByText(/The cost shows up as AI tokens/)).not.toBeInTheDocument();
  });

  it("treats a stored 'auto' as the default rather than showing a retired backend", () => {
    // 0063 pins every install off `auto`, but the UI must not render a dead value if one survives.
    renderCard({ ...CLAUDE, "llm_web.search_provider": "auto" });
    expect(
      screen.getByText(/your AI provider’s own search/),
    ).toBeInTheDocument();
  });

  it("names Keenable, needs no key to be ready, and leaves what it logs to Connections", () => {
    renderCard({ ...CLAUDE, "llm_web.search_provider": "keenable" });
    expect(screen.getByText("Keenable")).toBeInTheDocument();
    expect(screen.queryByText(/logs/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/No Keenable/i)).not.toBeInTheDocument();
  });

  it("asks Keenable owners for an AI provider, since it returns raw snippets", () => {
    renderCard({ "curator.provider": "none", "llm_web.search_provider": "keenable" });
    expect(screen.getByText(/to read Keenable’s raw results/)).toBeInTheDocument();
  });
});

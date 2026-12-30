import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import type { Settings } from "@/lib/types";
import type { CuratorProvider } from "@/lib/wizard";

/**
 * One canonical description of an AI-curator provider — the single source the settings screen, the
 * setup wizard, and the brand glyphs all read from, so a provider's name, default model, and what
 * it needs (a key, a URL, neither) can never drift between screens.
 */
export interface CuratorProviderInfo {
  id: CuratorProvider;
  /** Brand name shown to the owner. "Claude"/"Gemini" are the recognizable marks, not the vendor. */
  label: string;
  /** Which brand glyph renders for this provider, or null for the no-AI option. */
  glyph: "anthropic" | "openai" | "google" | "ollama" | null;
  defaultModel: string;
  needsKey: boolean;
  /**
   * Offer a key field without requiring one. A local runtime needs no key, but the same
   * OpenAI-compatible API is what hosted gateways (ollama.com cloud, OpenRouter) speak, and those
   * reject every call without one — so "needs a key" and "has somewhere to type a key" are two
   * different questions (issue #88).
   */
  optionalKey?: boolean;
  /** Extra line under the key field, for when it isn't obvious whether one is needed. */
  keyHint?: string;
  needsUrl: boolean;
  /** Which setting the URL is stored under — each URL-taking provider has its own. */
  urlKey?: "curator.openai_base_url";
  /** What to call that URL field, and an example of the shape it wants. */
  urlLabel?: string;
  urlPlaceholder?: string;
  /** Where the owner gets an API key (the wizard links to its host). */
  keyUrl?: string;
  /** What this key can also do, said once it is picked. */
  line?: string;
}

export const CURATOR_PROVIDERS: readonly CuratorProviderInfo[] = [
  {
    id: "anthropic",
    label: "Claude",
    glyph: "anthropic",
    // Undated alias, matching the backend's DEFAULT_MODEL. A dated id rots on the provider's
    // retirement schedule — which is exactly how `gemini-2.5-flash` below started 404ing.
    defaultModel: "claude-haiku-4-5",
    needsKey: true,
    needsUrl: false,
    keyUrl: "https://console.anthropic.com/settings/keys",
    line: "Can also search the web.",
  },
  {
    id: "openai",
    label: "OpenAI",
    glyph: "openai",
    // Must match DEFAULT_MODEL in shortlist/engine/curator/openai.py — the wizard WRITES this into
    // `curator.model`, so a disagreement means two different defaults depending on how you set up.
    // gpt-4o-mini and gpt-4.1-mini shut down on 14 Jan 2027; gpt-6-luna is OpenAI's replacement.
    // The reasoning effort it is sent with differs by request type; that file owns it.
    defaultModel: "gpt-6-luna",
    needsKey: true,
    needsUrl: false,
    keyUrl: "https://platform.openai.com/api-keys",
    line: "Can also search the web and draw AI posters.",
  },
  {
    id: "google",
    label: "Gemini",
    glyph: "google",
    // An alias, matching the backend's DEFAULT_MODEL. `gemini-2.5-flash` was here until Google
    // retired it for new users, which 404'd every fresh Google setup on its first run.
    defaultModel: "gemini-flash-latest",
    needsKey: true,
    needsUrl: false,
    keyUrl: "https://aistudio.google.com/apikey",
    line: "Can also draw AI posters.",
  },
  {
    // ONE entry for every self-hosted runtime: Ollama, llama.cpp, LM Studio, vLLM, LocalAI — and
    // hosted gateways like OpenRouter. They all speak the same OpenAI-compatible API, so a card
    // per runtime was one capability wearing several hats (issue #7).
    id: "openai_compatible",
    label: "Local / OpenAI-compatible",
    glyph: "ollama",
    defaultModel: "",
    needsKey: false,
    optionalKey: true,
    keyHint:
      "Only needed for a hosted gateway like ollama.com. Leave blank for a server on your own network.",
    needsUrl: true,
    urlKey: "curator.openai_base_url",
    urlLabel: "Server URL",
    urlPlaceholder: "http://localhost:11434",
  },
  {
    id: "none",
    label: "None",
    glyph: null,
    defaultModel: "",
    needsKey: false,
    needsUrl: false,
  },
];

/** The ways to connect that setup and Settings both offer. Exactly one AI is in use. */
export type AiChoice = "key" | "openrouter" | "plan" | "server";

/** One name and one line each, the same on both screens. */
export const AI_CHOICES: Record<AiChoice | "none", { title: string; line: string }> = {
  key: { title: "API key", line: "From Claude, OpenAI or Gemini. Billed by use." },
  openrouter: { title: "OpenRouter", line: "One sign-in for Claude, GPT, Gemini and Grok models. Billed by use." },
  plan: {
    title: "AI plan",
    line: "Use your ChatGPT, Claude or GitHub Copilot plan. It makes one list at a time and counts towards your plan’s limits.",
  },
  server: { title: "Your own server", line: "For a model you run yourself, such as Ollama or LM Studio." },
  none: {
    title: "No AI for now",
    line: "Everyone still gets their own rows. Ask Shortlist and rows you describe need an AI. Connect one later in Settings.",
  },
};

function isOpenRouter(url: string): boolean {
  try {
    const { hostname } = new URL(url);
    return hostname === "openrouter.ai" || hostname.endsWith(".openrouter.ai");
  } catch {
    return false;
  }
}

/** Which choice the saved settings are using. */
export function aiKind(settings: Settings): AiChoice | "none" {
  const provider = settingString(settings, "curator.provider");
  if (provider === "openai_compatible")
    return isOpenRouter(settingString(settings, "curator.openai_base_url")) ? "openrouter" : "server";
  if (provider === "plan") return "plan";
  return findProvider(provider)?.needsKey ? "key" : "none";
}

/** What the AI in use is called, or "" with none. */
export function aiName(settings: Settings, plan: { title: string } | null): string {
  const kind = aiKind(settings);
  if (kind === "none") return "";
  if (kind === "plan") return plan ? `${plan.title} plan` : AI_CHOICES.plan.title;
  if (kind === "key") return findProvider(settingString(settings, "curator.provider"))?.label ?? "";
  return AI_CHOICES[kind].title;
}

/** Look a provider up by its stored `curator.provider` id. */
export function findProvider(id: string): CuratorProviderInfo | undefined {
  return CURATOR_PROVIDERS.find((provider) => provider.id === id);
}

/** What to say under the key box while `savedKeyLeftBehind` holds. */
export const KEY_LEFT_BEHIND =
  "The server address changed, so enter the API key again. Saving without it removes the saved key.";

/**
 * Whether saving a self-hosted server at `url` would remove the saved AI key: the server keeps a key only for
 * the address it was saved for. The same comparison as its `ai_key_moves`.
 */
export function savedKeyLeftBehind(settings: Settings, provider: string, url: string): boolean {
  const address = (value: string) => value.trim().replace(/\/+$/, "");
  return (
    provider === "openai_compatible" &&
    settingString(settings, "curator.provider") === provider &&
    settingString(settings, "curator.api_key") === REDACTED &&
    address(url) !== address(settingString(settings, "curator.openai_base_url"))
  );
}

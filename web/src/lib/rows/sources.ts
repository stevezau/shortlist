import type { Settings } from "@/lib/types";
import { settingString } from "@/lib/format";

/**
 * The candidate sources the engine knows how to run. Shortlist pools every enabled source, keeps
 * only what's already in the library, then ranks them in code. Enabled globally in Settings →
 * Defaults → Where picks come from, or overridden per row in the row editor. Mirrors engine `KNOWN_SOURCES`.
 */
interface SourceInfo {
  id: string;
  label: string;
  desc: string;
  /** A dependency this source needs before it can run; the toggle is disabled until it's satisfied. */
  requires?: "trakt" | "web_search" | "ai" | "similarity";
}

/** Curator providers that can search the web themselves (a native web-search tool). Ollama and OpenAI-compatible servers can't. */
export const NATIVE_WEB_SEARCH_PROVIDERS = ["anthropic", "openai", "google"];

export const SOURCES: readonly SourceInfo[] = [
  {
    id: "tmdb_similar",
    label: "Similar titles (TMDB)",
    desc: "Titles TMDB says are similar to what each person watched.",
  },
  {
    id: "tmdb_discover",
    label: "Popular in their favourite genres (TMDB)",
    desc: "Popular, well-rated titles TMDB lists in the genres each person watches most.",
  },
  {
    id: "library_similar",
    label: "Similar titles in your library",
    desc: "Titles you already have that are most like what each person watched, never new ones; needs Compare titles by what they are about.",
    requires: "similarity",
  },
  {
    id: "trakt",
    label: "Related titles (Trakt)",
    desc: "Trakt's “watch next” picks for what each person watched; needs a Trakt API key.",
    requires: "trakt",
  },
  {
    id: "llm_web",
    label: "AI web search",
    desc: "Searches the web for well-reviewed titles and keeps those in your library; needs Claude or GPT, or Exa, SearXNG or Keenable (Settings → Connections). Gemini works too, but answers without searching.",
    requires: "web_search",
  },
  {
    id: "ai_similar",
    label: "AI names similar titles",
    desc: "Your AI provider names titles like the ones each person watched, and those in your library are kept.",
    requires: "ai",
  },
];

export const SIMILARITY_LABEL = "Compare titles by what they are about";
export const SIMILARITY_OFF_REASON = `Turn on ${SIMILARITY_LABEL} under Settings, Defaults to use this.`;

/** The name for a source id — falls back to the raw id for a source the UI doesn't know. */
export function sourceName(id: string): string {
  return SOURCES.find((s) => s.id === id)?.label ?? id;
}

/** What "Where to search" offers for AI web search. Connections is the only place the backend is chosen. */
export const SEARCH_BACKENDS = [
  { value: "exa", label: "Exa" },
  { value: "native", label: "Your AI provider's own search" },
  { value: "searxng", label: "SearXNG" },
  { value: "keenable", label: "Keenable" },
] as const;

export function globalSources(settings: Settings | undefined): string[] {
  const value = settings?.["candidates.sources"];
  return Array.isArray(value)
    ? value.filter((x): x is string => typeof x === "string")
    : ["tmdb_similar", "tmdb_discover", "library_similar"];
}

/** The sources a row actually gathers from: its own override, else the server's set. */
export function effectiveSources(
  rowSources: string[],
  settings: Settings | undefined,
): string[] {
  return rowSources.length > 0 ? rowSources : globalSources(settings);
}

/** Whether an AI curator is configured (needed by curator-dependent sources). */
export function hasCurator(settings: Settings): boolean {
  return !["", "none"].includes(settingString(settings, "curator.provider"));
}

/** Whether the AI in use is the owner's signed-in plan. */
export function usesPlan(settings: Settings): boolean {
  return settingString(settings, "curator.provider") === "plan";
}

/** Whether a Trakt API key is on file (needed by the Trakt source). */
export function hasTrakt(settings: Settings): boolean {
  return Boolean(settingString(settings, "trakt.client_id"));
}

/** Whether an MDBList API key is on file (needed by every non-TMDB request rating source). */
export function hasMdblist(settings: Settings): boolean {
  return Boolean(settingString(settings, "requests.mdblist.apikey"));
}

/** Which backend the llm_web source searches with: 'native' | 'exa' | 'searxng' | 'keenable' (owner-chosen). */
export function webSearchProvider(settings: Settings): string {
  return settingString(settings, "llm_web.search_provider") || "native";
}

/** Whether the current curator provider can search the web with its OWN tool (Claude/GPT/Gemini). */
export function hasNativeWebSearch(settings: Settings): boolean {
  return NATIVE_WEB_SEARCH_PROVIDERS.includes(
    settingString(settings, "curator.provider"),
  );
}

/** Whether the AI names titles from what it already knows: Gemini has a search tool and doesn't use it here. */
export function answersWithoutSearching(settings: Settings): boolean {
  return webSearchProvider(settings) === "native" && settingString(settings, "curator.provider") === "google";
}

/** Why a row's AI instructions would have no effect, or null when the AI reads them. */
export type AiInstructionsInert = "no_provider" | "no_native_search" | null;

/**
 * Whether anything reads a row's AI instructions. With no AI provider nothing does: Exa's titles are
 * kept as found and native and SearXNG search don't run. Native search also needs a provider with its
 * own search tool. Mirrors `inert` in the server's prompt preview (`api/ai.py`); the two must agree.
 */
export function aiInstructionsInert(settings: Settings): AiInstructionsInert {
  if (!hasCurator(settings)) return "no_provider";
  const backend = webSearchProvider(settings);
  const external = backend === "exa" || backend === "searxng" || backend === "keenable";
  return external || hasNativeWebSearch(settings) ? null : "no_native_search";
}

/** Whether an Exa web-search key is on file (a universal search backend — works for any provider). */
export function hasExa(settings: Settings): boolean {
  return Boolean(settingString(settings, "exa.apikey"));
}

/** Whether a self-hosted SearXNG address is on file (the fully-local search backend). */
export function hasSearxng(settings: Settings): boolean {
  return Boolean(settingString(settings, "searxng.url"));
}

/** Whether Keenable is the chosen backend. It needs no setup — with no key it searches Keenable's
 *  keyless endpoint — so choosing it is what makes it ready; `keenable.apikey` only lifts the limits. */
export function hasKeenable(settings: Settings): boolean {
  return webSearchProvider(settings) === "keenable";
}

/** Whether an external search backend is set up (the ways a non-native provider searches). */
export function hasExternalSearch(settings: Settings): boolean {
  return hasExa(settings) || hasSearxng(settings) || hasKeenable(settings);
}

/**
 * Whether the llm_web source can actually search under the chosen backend — the mode decides which
 * capability is required, so the toggle can never claim "on" where it would silently do nothing.
 *
 * Whether an AI provider is needed depends on the BACKEND, not on one blanket rule: Exa returns
 * extracted titles and reads its own results, so Exa alone is a complete setup. SearXNG returns raw snippets that only a model can read, and native search IS the model.
 *
 * Mirrors `candidates._web_search_capable` on the server — the two must agree, or the toggle and the
 * run disagree about whether the source can run.
 */
export function hasWebSearch(settings: Settings): boolean {
  const mode = webSearchProvider(settings);
  if (mode === "exa") return hasExa(settings); // Exa extracts titles itself — no AI needed
  if (mode === "searxng") return hasSearxng(settings) && hasCurator(settings);
  if (mode === "keenable") return hasCurator(settings); // snippets only, like SearXNG — a model reads them
  return hasNativeWebSearch(settings); // native — the provider's own tool IS the AI
}

/** The reason a source can't be enabled yet, or null when its dependency is satisfied. */
export function sourceBlockedReason(
  source: SourceInfo,
  settings: Settings,
): string | null {
  if (source.requires === "similarity" && settings["library.similarity"] === false)
    return SIMILARITY_OFF_REASON;
  if (source.requires === "ai" && !hasCurator(settings)) return "Needs an AI provider (add one in Connections).";
  if (source.requires === "trakt" && !hasTrakt(settings))
    return "Needs a Trakt API key (add it in Connections).";
  if (source.requires === "web_search" && !hasWebSearch(settings)) {
    // The BACKEND decides what is missing, so it is asked first. Leading with "needs an AI provider"
    // sent Exa owners off to configure one while the real gap — the Exa key — stayed; and Exa needs
    // no AI at all, because it extracts the titles itself.
    const mode = webSearchProvider(settings);
    if (mode === "exa")
      return "Needs an Exa API key (Connections), or switch the search backend.";
    if (mode === "searxng")
      return !hasSearxng(settings)
        ? "Needs your SearXNG address (Connections), or switch the search backend."
        : "Needs an AI provider to read SearXNG's results (Connections), or switch the search backend to Exa.";
    if (mode === "keenable")
      return "Needs an AI provider to read Keenable's results (Connections), or switch the search backend to Exa.";
    // SearXNG and Keenable need a model too, so with no provider only Exa is a way out.
    return hasCurator(settings)
      ? "Your AI provider can't search the web by itself. Change it to Claude or GPT in Connections, or switch the search backend to Exa, Keenable or SearXNG."
      : "Needs Claude, GPT or Gemini (add one in Connections), or switch the search backend to Exa.";
  }
  return null;
}

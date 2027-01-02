import { SEARCH_BACKENDS } from "@/lib/rows/sources";

/** The Privacy page's switch: one name for it on the page, in the settings search and in the docs. */
export const DISABLED_SEE_NOTHING_LABEL = "Disabled people see no rows at all";

/** The Settings tabs, in display order. Each is its own address: `/settings/<value>`. */
export const SETTINGS_TABS = [
  { value: "connections", label: "Connections" },
  { value: "defaults", label: "Defaults" },
  { value: "requests", label: "Requests" },
  { value: "system", label: "System" },
] as const;

export type SettingsTab = (typeof SETTINGS_TABS)[number]["value"];

export function isSettingsTab(value: string | undefined): value is SettingsTab {
  return SETTINGS_TABS.some((tab) => tab.value === value);
}

/** The Defaults tab's sections, in page order — the jump list beside them reads from this. */
export const DEFAULTS_SECTIONS = [
  { id: "sources", label: "Where picks come from" },
  { id: "refresh", label: "Refresh & variety" },
  { id: "row-defaults", label: "Row defaults" },
  { id: "names", label: "What people are called" },
  { id: "placement", label: "Row placement" },
] as const;

/** The Requests tab's pages, in menu order. It shows one at a time; each id is also its anchor. */
export const REQUEST_PAGES = [
  { id: "how-it-works", label: "How it works" },
  { id: "requests", label: "Basics" },
  { id: "request-titles", label: "Which titles" },
  { id: "request-downloads", label: "Download options" },
  { id: "email", label: "Email" },
  { id: "trailers", label: "Titles to ask for" },
] as const;

export type RequestPage = (typeof REQUEST_PAGES)[number]["id"];

/** Every anchor on the Requests tab, by the page that holds it: the pages themselves and the fields on them. */
const REQUEST_ANCHORS: Record<string, RequestPage> = {
  "how-it-works": "how-it-works",
  requests: "requests",
  "watchlist-requests": "requests",
  "request-titles": "request-titles",
  "request-language": "request-titles",
  "request-min-rating": "request-titles",
  "request-genres": "request-titles",
  "request-downloads": "request-downloads",
  "request-filing": "request-downloads",
  "request-seasons": "request-downloads",
  "request-tag": "request-downloads",
  email: "email",
  trailers: "trailers",
};

/** Tabs that were renamed or merged, by the last part of their old address, and where a link without an anchor lands. */
export const OLD_TABS: Readonly<Record<string, { tab: SettingsTab; anchor: string }>> = {
  email: { tab: "requests", anchor: "email" },
  ask: { tab: "requests", anchor: "watchlist-requests" },
};

/**
 * Where a known anchor lives now, for the addresses that were in use before Settings was split
 * into tabs. They are in bookmarks, the docs, webhook messages already sent, and other screens'
 * links (`/settings#defaults` from a row's "Global row defaults"). The server's notifications
 * write this form too (`/settings#pause-all`).
 *
 * An id renamed by the split maps to its new one (`recommendations` was the "Finding titles"
 * section, which is now Where picks come from + Refresh & variety); every other entry keeps its id.
 */
const ANCHORS: Record<string, { tab: SettingsTab; anchor?: string }> = {
  connections: { tab: "connections" },
  "connections-heading": { tab: "connections", anchor: "connections" },
  // The webhook's switch and events sit with its connection now, so there is one Webhook.
  notifications: { tab: "connections" },
  recommendations: { tab: "defaults", anchor: "sources" },
  "recs-heading": { tab: "defaults", anchor: "sources" },
  sources: { tab: "defaults" },
  refresh: { tab: "defaults" },
  defaults: { tab: "defaults", anchor: "row-defaults" },
  "defaults-heading": { tab: "defaults", anchor: "row-defaults" },
  "row-defaults": { tab: "defaults" },
  names: { tab: "defaults" },
  placement: { tab: "defaults" },
  "placement-heading": { tab: "defaults", anchor: "placement" },
  advanced: { tab: "system" },
  "advanced-heading": { tab: "system", anchor: "advanced" },
  "plex-audit": { tab: "system" },
  "single-sign-on": { tab: "system" },
  "single-sign-on-heading": { tab: "system", anchor: "single-sign-on" },
  "api-access": { tab: "system" },
  "api-access-heading": { tab: "system", anchor: "api-access" },
  "assistant-access": { tab: "connections" },
  "assistant-access-heading": { tab: "connections", anchor: "assistant-access" },
  "library-ai-search": { tab: "connections" },
  danger: { tab: "system" },
  "danger-heading": { tab: "system", anchor: "danger" },
};

/** Controls that other screens deep-link to, all on the Defaults tab (most inside "More
 *  recommendation controls", which opens itself when one of them is the target). */
const DEFAULTS_FIELDS = [
  "watched-pct",
  "refresh-days",
  "idle-hold-days",
  "recency",
  "max-seeds",
  "recent-count",
  "use-plex-ratings",
  "dislike-threshold",
  "min-history",
  "cold-start",
  "rating-source",
  "row-language",
];

/** System's controls, each with an id so search can land on it. */
const SYSTEM_FIELDS = ["runs-retention", "events-retention", "log-level", "run-concurrency", "plex-timeout", "pause-all", "weekly-suggestions"];

/**
 * The tab and element an anchor names, or `null` when it is not one Settings knows by name (a
 * caller may still find it in the page). `connection-<service>` is each service's row.
 */
export function resolveSettingsAnchor(id: string): { tab: SettingsTab; anchor: string; page?: RequestPage } | null {
  const known = ANCHORS[id];
  if (known) return { tab: known.tab, anchor: known.anchor ?? id };
  const anchor = id === "requests-heading" ? "requests" : id;
  const page = REQUEST_ANCHORS[anchor];
  if (page) return { tab: "requests", anchor, page };
  if (id.startsWith("connection-")) return { tab: "connections", anchor: id };
  if (DEFAULTS_FIELDS.includes(id)) return { tab: "defaults", anchor: id };
  if (SYSTEM_FIELDS.includes(id)) return { tab: "system", anchor: id };
  return null;
}

/** The tab an old `/settings#…` address opens on. Anything unrecognised opens Connections, which
 *  is where `/settings` alone always landed. */
export function settingsTabForHash(hash: string): SettingsTab {
  return resolveSettingsAnchor(hash.replace(/^#/, ""))?.tab ?? "connections";
}

/** One thing the Settings search can find. `to` is the full address it jumps to. */
export type SettingsSearchEntry = {
  label: string;
  /** Extra words people might type for it: what it is, the services it names. */
  keywords: string;
  to: string;
  /** Where it is, shown beside the result. */
  where: string;
  /** Set when the setting no longer lives in Settings, so the result says so instead of failing. */
  moved?: boolean;
};

const at = (tab: SettingsTab, anchor: string) => `/settings/${tab}#${anchor}`;

/** The search backends by name, so typing one finds where it is set up. */
const EXTERNAL_BACKENDS = SEARCH_BACKENDS.filter((backend) => backend.value !== "native")
  .map((backend) => backend.label.toLowerCase())
  .join(" ");

const SETTINGS_SEARCH_INDEX: SettingsSearchEntry[] = [
  { label: "Search your library", keywords: "films shows titles find description up to date check now", to: "/library", where: "Library" },
  { label: "Turn new people on automatically", keywords: "new users people enable default automatically join", to: "/users", where: "Users" },
  { label: "AI assistants", keywords: "mcp chatgpt claude codex connect connection assistant access permissions", to: "/assistant-access", where: "Connections & permissions" },
  { label: "Plex", keywords: "server address token pms", to: at("connections", "connection-plex"), where: "Connections" },
  { label: "TMDB", keywords: "api key catalogue posters", to: at("connections", "connection-tmdb"), where: "Connections" },
  {
    label: "AI",
    keywords:
      "provider openrouter sign in model anthropic claude openai gpt gemini google ollama local curator key ai plan chatgpt github copilot subscription no api key",
    to: at("connections", "connection-llm"),
    where: "Connections",
  },
  {
    label: "Let your AI help with Library searches",
    keywords: "library search understand mood ai read",
    to: at("connections", "library-ai-search"),
    where: "Connections",
  },
  {
    label: "AI web search",
    keywords: `web search ${EXTERNAL_BACKENDS}`,
    to: at("connections", "connection-web"),
    where: "Connections",
  },
  { label: "Tautulli", keywords: "names display friendly", to: at("connections", "connection-tautulli"), where: "Connections" },
  { label: "Trakt", keywords: "related titles vip client id", to: at("connections", "connection-trakt"), where: "Connections" },
  { label: "MDBList", keywords: "imdb rotten tomatoes metacritic scores ratings", to: at("connections", "connection-mdblist"), where: "Connections" },
  { label: "Overseerr / Jellyseerr", keywords: "seerr requests", to: at("connections", "connection-overseerr"), where: "Connections" },
  { label: "Radarr", keywords: "movies requests", to: at("connections", "connection-radarr"), where: "Connections" },
  { label: "Sonarr", keywords: "shows tv requests", to: at("connections", "connection-sonarr"), where: "Connections" },
  { label: "Webhook", keywords: "discord slack ntfy gotify home assistant n8n alerts header", to: at("connections", "connection-notify"), where: "Connections" },
  { label: "Send alerts to a webhook", keywords: "notifications what to send events failed run", to: at("connections", "notifications"), where: "Connections" },
  { label: "Where picks come from", keywords: "tmdb similar discover trakt related candidates your library compare about", to: at("defaults", "sources"), where: "Defaults" },
  { label: "AI web search", keywords: `web search ${EXTERNAL_BACKENDS} what to watch next`, to: at("defaults", "sources"), where: "Defaults" },
  { label: "Titles refresh every", keywords: "cadence nightly weekly monthly never days refresh", to: at("defaults", "refresh-days"), where: "Defaults" },
  { label: "Already-watched titles", keywords: "watched familiar rewatch percent", to: at("defaults", "watched-pct"), where: "Defaults" },
  { label: "Recent releases", keywords: "recency newer year preference", to: at("defaults", "recency"), where: "Defaults" },
  { label: "Hold for inactive people", keywords: "idle inactive hold more recommendation controls", to: at("defaults", "idle-hold-days"), where: "Defaults" },
  { label: "Recent watches to match", keywords: "watches history taste", to: at("defaults", "max-seeds"), where: "Defaults" },
  { label: "Recent watches for AI web search", keywords: "recent count searches", to: at("defaults", "recent-count"), where: "Defaults" },
  { label: "History for AI web search", keywords: "history mix favourites older watches presets", to: at("defaults", "history-mix"), where: "Defaults" },
  { label: "Older watches from", keywords: "look back lookback years older history", to: at("defaults", "older-lookback"), where: "Defaults" },
  { label: "Respect Plex ratings", keywords: "ratings dislike thumbs down stars", to: at("defaults", "use-plex-ratings"), where: "Defaults" },
  { label: "Enough watch history", keywords: "minimum history threshold", to: at("defaults", "min-history"), where: "Defaults" },
  { label: "Fallback for new people", keywords: "cold start new user fallback", to: at("defaults", "cold-start"), where: "Defaults" },
  { label: "Rate titles using", keywords: "rating source highest rated imdb tmdb", to: at("defaults", "rating-source"), where: "Defaults" },
  { label: "Row name template", keywords: "row name library name user top_seed", to: at("defaults", "row-defaults"), where: "Defaults" },
  { label: "How many titles", keywords: "row size length", to: at("defaults", "row-defaults"), where: "Defaults" },
  { label: "Language for row names", keywords: "translate locale season christmas danish dutch french german italian norwegian polish portuguese spanish swedish", to: at("defaults", "row-language"), where: "Defaults" },
  { label: "What people are called", keywords: "tautulli nickname username display friendly notes", to: at("defaults", "names"), where: "Defaults" },
  { label: "Let Shortlist order the Recommended shelf", keywords: "shelf order placement kometa agregarr", to: at("defaults", "placement"), where: "Defaults" },
  { label: "Find missing titles", keywords: "fill in the gaps automatically requests radarr sonarr overseerr", to: at("requests", "requests"), where: "Requests" },
  { label: "What downloads without asking you", keywords: "approve approval automatic automatically auto send ok requests", to: at("requests", "requests"), where: "Requests" },
  { label: "Quality and folder", keywords: "quality profile root folder radarr sonarr 4k resolution", to: at("requests", "request-filing"), where: "Requests" },
  { label: "Language", keywords: "original language english foreign anime requests", to: at("requests", "request-language"), where: "Requests" },
  { label: "Minimum rating", keywords: "score votes imdb tmdb rules requests", to: at("requests", "request-min-rating"), where: "Requests" },
  { label: "How much of a show to grab", keywords: "season seasons episodes monitor sonarr", to: at("requests", "request-seasons"), where: "Requests" },
  { label: "Tag added items", keywords: "tag tags radarr sonarr label", to: at("requests", "request-tag"), where: "Requests" },
  { label: "Always ask me about these", keywords: "genre genres tag block exclude hold skip don’t request automatically", to: at("requests", "request-genres"), where: "Requests" },
  { label: "Watchlist requests", keywords: "send watchlist titles ask approve plex requests from people", to: at("requests", "watchlist-requests"), where: "Requests" },
  { label: "Picks email", keywords: "mail smtp gmail google yahoo outlook account password connect send people missing titles ready watch watchlist overseerr", to: at("requests", "email"), where: "Requests" },
  { label: "We got your request email", keywords: "watchlist asked requests", to: at("requests", "email"), where: "Requests" },
  { label: "Ready to watch email", keywords: "watchlist arrived available in plex requests", to: at("requests", "email"), where: "Requests" },
  { label: "Titles to ask for", keywords: "row in plex trailer clip library folder stand-in placeholder watchlist", to: at("requests", "trailers"), where: "Requests" },
  { label: "Runs kept", keywords: "history retention months", to: at("system", "runs-retention"), where: "System" },
  { label: "Change log kept", keywords: "events audit retention", to: at("system", "events-retention"), where: "System" },
  { label: "Console log detail", keywords: "log level debug trace docker logs", to: at("system", "log-level"), where: "System" },
  { label: "People at once", keywords: "run concurrency parallel speed", to: at("system", "run-concurrency"), where: "System" },
  { label: "Plex request timeout", keywords: "timeout seconds slow", to: at("system", "plex-timeout"), where: "System" },
  { label: "Plex audit", keywords: "audit leftovers collections check plex", to: at("system", "plex-audit"), where: "System" },
  { label: "Single sign-on", keywords: "sso oidc openid authentik authelia login sign in provider", to: at("system", "single-sign-on"), where: "System" },
  { label: "API access", keywords: "token api scripts", to: at("system", "api-access"), where: "System" },
  { label: "Pause all people", keywords: "pause resume stop", to: at("system", "pause-all"), where: "System" },
  { label: "Weekly suggestions", keywords: "suggest rows changes check", to: at("system", "weekly-suggestions"), where: "System" },
  { label: "Connect a replacement Plex server", keywords: "reinstall reinstalled new server change switch move danger", to: at("system", "danger"), where: "System" },
  { label: "Full uninstall", keywords: "uninstall remove delete restore danger", to: at("system", "danger"), where: "System" },
  {
    label: "Run schedule",
    keywords: "schedule time nightly daily when cron rows",
    to: "/rows",
    where: "Moved to Rows",
    moved: true,
  },
  {
    label: DISABLED_SEE_NOTHING_LABEL,
    keywords: "privacy disabled users hide shared rows",
    to: "/privacy",
    where: "Moved to Privacy",
    moved: true,
  },
];

/**
 * The entries matching `query`: every word must appear in the label or its keywords. Label matches
 * come first, so typing a setting's own name finds it at the top.
 */
export function searchSettings(query: string, index: SettingsSearchEntry[] = SETTINGS_SEARCH_INDEX): SettingsSearchEntry[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const scored = index
    .map((entry) => {
      const label = entry.label.toLowerCase();
      const haystack = `${label} ${entry.keywords.toLowerCase()}`;
      if (!words.every((word) => haystack.includes(word))) return null;
      const score = label.startsWith(words.join(" ")) ? 0 : words.every((word) => label.includes(word)) ? 1 : 2;
      return { entry, score };
    })
    .filter((hit): hit is { entry: SettingsSearchEntry; score: number } => hit !== null);
  return scored.sort((a, b) => a.score - b.score).map((hit) => hit.entry);
}

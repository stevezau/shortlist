import { Compass, Film, Globe, Inbox, Server, Sparkles, Tv, Webhook } from "lucide-react";
import type { ReactNode } from "react";

import {
  MdblistGlyph,
  TautulliGlyph,
  TmdbGlyph,
} from "@/components/brand-glyphs";
import { ConnectionCard } from "@/components/connection-card";
import { ChatGptCard } from "@/components/settings/chatgpt-card";
import { NotificationsSection, WebhookAlertsSwitch } from "@/components/settings/notifications-section";
import { useWebhookAlerts } from "@/components/settings/webhook-alerts";
import { plural, settingBool, settingString } from "@/lib/format";
import { CURATOR_PROVIDERS, findProvider } from "@/lib/providers";
import { latestRunChain } from "@/lib/dashboard-status";
import { useRuns } from "@/lib/queries";
import {
  hasCurator,
  hasExa,
  hasExternalSearch,
  hasNativeWebSearch,
  hasSearxng,
  SEARCH_BACKENDS,
} from "@/lib/rows/sources";
import type { Run, Settings, TestableService } from "@/lib/types";

/** How hard Exa works per search.
 *
 *  The buttons carry the name only; the trade-off goes in `hint`, shown one line at a time for
 *  whichever depth is selected. Price and caveat inline in the labels would make a row of
 *  four buttons unreadable.
 *
 *  The cheap modes are called erratic because they measurably are: on the same two searches
 *  "Auto" found 13 and 8 usable titles where "Deep lite" found 47 and 36, and "Instant" once
 *  returned nothing at all. Values must match EXA_SEARCH_TYPES on the server. */
const EXA_SEARCH_TYPES = [
  {
    value: "instant",
    label: "Instant",
    hint: "Fastest, but results vary run to run. Fine with an AI provider; risky without one.",
  },
  {
    value: "auto",
    label: "Auto",
    hint: "Exa picks the strategy per search.",
  },
  {
    value: "deep-lite",
    label: "Deep lite",
    hint: "Recommended.",
  },
  {
    value: "deep",
    label: "Deep",
    hint: "Steadier than Deep lite, but finds fewer titles.",
  },
] as const;

const CANNOT_SEARCH_ALONE =
  "Claude, GPT and Gemini can search by themselves. For another provider, pick Exa, SearXNG or Keenable.";

// Gemini issues no searches here but still answers with recent titles, so it is a caveat and stays selectable.
const GEMINI_NOTE = "Gemini does not search; it answers from its training data, so picks age with the model.";

/** The line under the backend buttons: what the chosen backend does, or what it is still missing. */
function backendHint(chosen: string | undefined, settings: Settings): string {
  const backend = chosen || "native";
  if (backend === "exa") return "Recommended. Reads its own results, so no AI provider is needed.";
  if (backend === "searxng") return "Self-hosted. It needs an AI provider to read its web snippets.";
  if (backend === "keenable")
    return "Keenable logs queries and IP addresses, with or without a key. It needs an AI provider to read its web snippets.";
  if (!hasNativeWebSearch(settings)) return CANNOT_SEARCH_ALONE;
  if (settingString(settings, "curator.provider") === "google") return GEMINI_NOTE;
  return "Your AI searches the web itself, in one call per person. Billed by your provider.";
}

/** What the saved search choice still lacks, or has to be told, shown on the closed card. */
function searchNote(settings: Settings): string | undefined {
  const backend = settingString(settings, "llm_web.search_provider") || "native";
  if (backend === "native") {
    if (!hasNativeWebSearch(settings)) return CANNOT_SEARCH_ALONE;
    return settingString(settings, "curator.provider") === "google" ? GEMINI_NOTE : undefined;
  }
  if (backend !== "exa" && !hasCurator(settings))
    return "Needs an AI provider to read its results. Add one under AI provider.";
  return undefined;
}

/** Whether the card should show `backend`'s fields for the pending choice. Exactly one backend runs,
 *  so exactly one backend's fields are ever asked for. */
function offers(
  values: Record<string, string>,
  backend: "exa" | "searxng" | "keenable",
): boolean {
  return (values["llm_web.search_provider"] || "native") === backend;
}

/** Whether the AI provider does the searching itself, which only Claude, GPT and Gemini can. */
function usesNativeSearch(settings: Settings): boolean {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  return chosen === "native" && hasNativeWebSearch(settings);
}

/** Whether the chosen backend has what it needs on file to search. */
function searchSetUp(settings: Settings): boolean {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  if (chosen === "exa") return hasExa(settings);
  if (chosen === "searxng") return hasSearxng(settings);
  if (chosen === "keenable") return true;
  return hasNativeWebSearch(settings);
}

/** What the web search card's Test probes: the chosen backend. The provider's own search is billed per
 *  search, so that one runs only when the owner presses the button. The AI provider has its own card. */
function testableSearchService(settings: Settings): TestableService {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  if (chosen === "exa" || chosen === "searxng" || chosen === "keenable") return chosen;
  return "native_search";
}

/** The closed web search card's one line: where it searches. */
function searchSummary(settings: Settings): string {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  if (!searchSetUp(settings)) return "";
  if (chosen === "searxng") return `SearXNG at ${settingString(settings, "searxng.url")}`;
  if (chosen === "exa") return "Exa";
  if (chosen === "keenable") return "Keenable";
  return `${providerName(settings)}’s own web search`;
}

function providerName(settings: Settings): string {
  const id = settingString(settings, "curator.provider");
  return findProvider(id)?.label ?? id;
}

/** The closed AI provider card's one line: who, and for a local server where. */
function providerSummary(settings: Settings): string {
  if (!hasCurator(settings)) return "";
  const url = settingString(settings, "curator.openai_base_url");
  return settingString(settings, "curator.provider") === "openai_compatible" && url
    ? `${providerName(settings)} at ${url}`
    : providerName(settings);
}

/** How long a web search is reused before it is paid for again — the copy half of
 *  `WEB_SEARCH_CACHE_TTL_S` in shortlist/engine/picking/candidates.py. Kept in step by
 *  `test_cache_prune.py::test_cache_ttl_matches_the_ui`, which reads this file. */
const WEB_SEARCH_CACHE_DAYS = 7;

/** "Last run: 46 web searches" — a spend proxy, since neither backend exposes a live quota, so the
 *  most recent finished run's count is the closest thing to "usage today".
 *
 *  Deliberately does NOT say "billed": the counter records searches by WHICHEVER backend that run
 *  used, while the backend shown here is whatever is configured NOW. Someone who has just switched
 *  SearXNG → Exa would otherwise see a bill claimed for searches that were free. */
function searchFootnote(
  settings: Settings,
  lastSearches: number | undefined,
): string | undefined {
  // Only where an external backend is actually set up. `runs.persistence` always writes
  // `exa_searches`, so without this a native-only (Claude) server reads "Last run: 0 web searches"
  // while its provider searched all night, and a server that removed its backend keeps showing the
  // count from before.
  if (lastSearches == null || !hasExternalSearch(settings)) return undefined;
  // The cache is why this number is far lower than "people x titles" and why it swings run to run,
  // so state it here rather than leaving the count looking broken. It is also the only place the
  // owner is told their picks can lag a new release by up to a week.
  // Mirrors WEB_SEARCH_CACHE_TTL_S (shortlist/engine/picking/candidates.py); test_cache_ttl_matches_the_ui
  // fails if the two drift apart.
  return `Last run: ${plural(lastSearches, "web search", "web searches")}. Results are reused for ${WEB_SEARCH_CACHE_DAYS} days.`;
}

/** Searches in the latest finished run plus the scheduled runs chained with it. Two cron groups run
 *  back to back and the second often searches nothing, so its 0 must not stand in for the night. */
function lastNightsSearches(runs: Run[] | undefined): number | undefined {
  const chain = latestRunChain(runs)?.runs ?? [runs?.find((r) => r.finished_at)];
  const counts = chain.map((run) => run?.stats?.exa_searches);
  return counts.some((n) => n != null) ? counts.reduce<number>((sum, n) => sum + (n ?? 0), 0) : undefined;
}

/** One group of services: a heading, an optional line under it, and one row per service. */
function ConnectionGroup({
  id,
  title,
  description,
  children,
}: {
  id: string;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      aria-labelledby={`${id}-title`}
      className="scroll-mt-32 overflow-hidden rounded-lg border bg-card md:scroll-mt-8"
    >
      <div className="space-y-0.5 border-b px-4 py-3.5 sm:px-5">
        <h2 id={`${id}-title`} className="text-sm font-semibold">
          {title}
        </h2>
        {description && <p className="max-w-prose text-sm text-muted-foreground">{description}</p>}
      </div>
      <div className="divide-y">{children}</div>
    </section>
  );
}

/** Connections: every service Shortlist talks to, one row each, editable and testable in place. */
export function ConnectionsSection({ settings }: { settings: Settings }) {
  const runs = useRuns();
  const lastSearches = lastNightsSearches(runs.data);
  const searchService = testableSearchService(settings);
  const nativeSearch = searchService === "native_search";
  const alerts = useWebhookAlerts(settings);
  const at = (key: string) => settingString(settings, key);
  return (
    <div id="connections" className="scroll-mt-32 space-y-6 md:scroll-mt-8">

      <ConnectionGroup
        id="connections-essential"
        title="Essential"
      >
        <ConnectionCard
          service="plex"
          title="Plex"
          need="required"
          purpose="Watch history source and row destination."
          settings={settings}
          summary={at("plex.url")}
          glyph={<Server aria-hidden className="text-muted-foreground" />}
          fields={[
            {
              key: "plex.url",
              label: "Server address",
              kind: "text",
              placeholder: "http://your-host:32400",
            },
            {
              key: "plex.token",
              label: "Plex token",
              kind: "password",
              helpUrl:
                "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/",
              helpLabel: "Find your token",
            },
          ]}
        />
        <ConnectionCard
          service="tmdb"
          title="TMDB"
          need="required"
          purpose="Title database. The API key is free."
          settings={settings}
          summary=""
          isSetUp={Boolean(at("tmdb.apikey"))}
          glyph={<TmdbGlyph />}
          fields={[
            {
              key: "tmdb.apikey",
              label: "API key",
              kind: "password",
              helpUrl: "https://www.themoviedb.org/settings/api",
            },
          ]}
        />
      </ConnectionGroup>
      <ConnectionGroup
        id="connections-ai"
        title="AI"
        description="Optional. Ask Shortlist, AI rows, AI posters, AI web search and AI names similar titles use it."
      >
        <ConnectionCard
          service="llm"
          title="AI provider"
          purpose="Claude, OpenAI, Gemini, or a model you run yourself."
          settings={settings}
          summary={providerSummary(settings)}
          // "None" is a choice, not a connection: there is nothing to test.
          builtInOnly={at("curator.provider") === "none"}
          glyph={<Sparkles aria-hidden className="text-primary" />}
          fields={[
            {
              key: "curator.provider",
              label: "AI provider",
              kind: "select",
              options: CURATOR_PROVIDERS.map(({ id, label }) => ({ value: id, label })),
              // Switching provider invalidates the old provider's model + key — clear both so the new
              // provider's models load fresh once its key is entered.
              resets: ["curator.model", "curator.agent_model", "curator.api_key"],
            },
            {
              key: "curator.model",
              label: "Model (blank = a sensible default)",
              kind: "model",
              placeholder: "e.g. claude-haiku-4-5",
              showIf: (v) => v["curator.provider"] !== "none",
            },
            {
              key: "curator.agent_model",
              label: "Model for AI rows",
              kind: "model",
              blankNote: "Blank uses the model above. With Claude and no model above, it uses Claude Haiku 5.5.",
              showIf: (v) => v["curator.provider"] !== "none",
            },
            {
              key: "curator.api_key",
              label: "API key",
              kind: "password",
              showIf: (v) =>
                // A local server needs no key, but a hosted gateway (OpenRouter) does — so the
                // field stays and the backend substitutes a placeholder when it's left blank.
                (v["curator.provider"] ?? "") !== "none",
              // Link straight to the selected provider's key page (Anthropic/OpenAI/Google console).
              helpUrl: (v) => findProvider(v["curator.provider"] ?? "")?.keyUrl,
            },
            {
              // One field for every self-hosted runtime. `/v1` is appended server-side when the URL
              // is a bare host, so the address people know their server by just works.
              key: "curator.openai_base_url",
              label: "Server URL",
              kind: "text",
              placeholder: "http://localhost:11434",
              showIf: (v) => v["curator.provider"] === "openai_compatible",
            },
          ]}
        />
        <ChatGptCard />
      </ConnectionGroup>
      <ConnectionGroup
        id="connections-discovery"
        title="Discovery & watch history"
        description="Optional. Adds more places picks come from, or nicer names."
      >
        <ConnectionCard
          // A test of the provider's own search says nothing about a different provider or model.
          testOf={nativeSearch ? `native/${at("curator.provider")}/${at("curator.model")}` : "external"}
          service={searchService}
          testId="connection-web"
          title="AI web search"
          need="optional"
          purpose="Finds titles critics and “watch next” articles recommend and keeps those you own."
          settings={settings}
          summary={searchSummary(settings)}
          isSetUp={searchSetUp(settings)}
          note={searchNote(settings)}
          autoTest={!nativeSearch}
          testLabel={nativeSearch ? "Test web search" : "Test"}
          // The provider's own search has nothing on file here to remove.
          removable={!nativeSearch}
          glyph={<Globe aria-hidden className="text-primary" />}
          footnote={
            usesNativeSearch(settings)
              ? "A test runs one real search, which your AI provider bills."
              : searchFootnote(settings, lastSearches)
          }
          fields={[
            {
              key: "llm_web.search_provider",
              label: "Where to search",
              kind: "select",
              options: [...SEARCH_BACKENDS],
              hint: (v) => backendHint(v["llm_web.search_provider"], settings),
            },
            {
              key: "exa.apikey",
              label: "Exa API key",
              kind: "password",
              helpUrl: "https://dashboard.exa.ai/api-keys",
              showIf: (v) => offers(v, "exa"),
            },
            {
              key: "exa.search_type",
              label: "Search depth",
              kind: "select",
              // `label` alone — the option's `hint` is rendered under the row, not on the button.
              options: EXA_SEARCH_TYPES.map(({ value, label }) => ({
                value,
                label,
              })),
              hint: (v) =>
                EXA_SEARCH_TYPES.find(
                  (t) => t.value === (v["exa.search_type"] || "deep-lite"),
                )?.hint,
              showIf: (v) => offers(v, "exa"),
            },
            {
              key: "keenable.apikey",
              label: "Keenable API key (optional, works without one)",
              kind: "password",
              helpUrl: "https://docs.keenable.ai/authentication",
              showIf: (v) => offers(v, "keenable"),
            },
            {
              key: "searxng.url",
              label: "SearXNG address",
              kind: "text",
              placeholder: "http://your-host:8080",
              showIf: (v) => offers(v, "searxng"),
            },
            {
              key: "searxng.username",
              label: "SearXNG username (only if behind a login)",
              kind: "text",
              showIf: (v) => offers(v, "searxng"),
            },
            {
              key: "searxng.password",
              label: "SearXNG password",
              kind: "password",
              showIf: (v) => offers(v, "searxng"),
            },
          ]}
        />
        <ConnectionCard
          service="tautulli"
          title="Tautulli"
          purpose="Supplies display names, so rows say “Sarah” instead of an email address."
          settings={settings}
          summary={at("tautulli.url")}
          glyph={<TautulliGlyph />}
          fields={[
            {
              key: "tautulli.url",
              label: "Address",
              kind: "text",
              placeholder: "http://your-host:8181",
            },
            { key: "tautulli.apikey", label: "API key", kind: "password" },
          ]}
        />
        <ConnectionCard
          service="trakt"
          title="Trakt"
          // Trakt made API keys VIP-only, so people followed our instructions, found no way to
          // create a key, and reported it as a Shortlist bug (issue #73). The badge says it before
          // they go looking, rather than burying it mid-paragraph where it was skimmed past.
          requires="Needs paid Trakt VIP"
          purpose="Adds Trakt’s related titles. Turn it on under Defaults → Where picks come from."
          settings={settings}
          summary=""
          isSetUp={Boolean(at("trakt.client_id"))}
          glyph={<Compass aria-hidden className="text-primary" />}
          fields={[
            {
              key: "trakt.client_id",
              label: "API key (Trakt app client ID)",
              kind: "password",
            },
          ]}
        />
        <ConnectionCard
          service="mdblist"
          title="MDBList"
          // Two consumers, not one: `requests.rating_source` gates what gets requested, and
          // `recommendations.rating_source` orders any row set to "Highest rated". Naming only
          // Requests left the row-ordering setting looking like it needed nothing.
          // "off TMDB" read two ways — scores taken FROM TMDB, or a row switched AWAY from TMDB —
          // and it means the second. Say which score is being swapped for which instead.
          purpose="IMDb, Rotten Tomatoes, Metacritic and Trakt scores. Needed only to rank or request by those instead of TMDB."
          settings={settings}
          summary=""
          isSetUp={Boolean(at("requests.mdblist.apikey"))}
          glyph={<MdblistGlyph />}
          fields={[
            {
              key: "requests.mdblist.apikey",
              label: "API key",
              kind: "password",
              placeholder: "Free key from mdblist.com",
              helpUrl: "https://mdblist.com/preferences/",
            },
          ]}
        />
      </ConnectionGroup>
      <ConnectionGroup
        id="connections-requests"
        title="Requests"
        description="Receives requests for picks not in your library (turn on in Requests)."
      >
        <ConnectionCard
          service="overseerr"
          title="Overseerr / Jellyseerr"
          purpose="Use instead of Radarr and Sonarr: Shortlist files a request and Overseerr applies its own quality and approval rules. Works with Jellyseerr and Seerr too."
          settings={settings}
          summary={at("requests.overseerr.url")}
          glyph={<Inbox aria-hidden className="text-primary" />}
          fields={[
            {
              key: "requests.overseerr.url",
              label: "Address",
              kind: "text",
              placeholder: "http://your-host:5055",
            },
            {
              key: "requests.overseerr.apikey",
              label: "API key",
              kind: "password",
            },
          ]}
        />
        <ConnectionCard
          service="radarr"
          title="Radarr"
          purpose="Downloads films missing from your server."
          settings={settings}
          summary={at("requests.radarr.url")}
          glyph={<Film aria-hidden className="text-primary" />}
          fields={[
            {
              key: "requests.radarr.url",
              label: "Address",
              kind: "text",
              placeholder: "http://your-host:7878",
            },
            {
              key: "requests.radarr.apikey",
              label: "API key",
              kind: "password",
            },
          ]}
        />
        <ConnectionCard
          service="sonarr"
          title="Sonarr"
          purpose="Downloads shows missing from your server."
          settings={settings}
          summary={at("requests.sonarr.url")}
          glyph={<Tv aria-hidden className="text-primary" />}
          fields={[
            {
              key: "requests.sonarr.url",
              label: "Address",
              kind: "text",
              placeholder: "http://your-host:8989",
            },
            {
              key: "requests.sonarr.apikey",
              label: "API key",
              kind: "password",
            },
          ]}
        />
      </ConnectionGroup>
      <ConnectionGroup
        id="notifications"
        title="Notifications"
      >
        <ConnectionCard
          service="notify"
          title="Webhook"
          purpose="Sends alerts to any webhook receiver (Discord, Slack, ntfy, Gotify, n8n)."
          settings={settings}
          footnote={settingString(settings, "notify.webhook.url") ? <WebhookNextStep settings={settings} /> : undefined}
          headerExtra={<WebhookAlertsSwitch alerts={alerts} />}
          summary=""
          isSetUp={Boolean(at("notify.webhook.url"))}
          glyph={<Webhook aria-hidden className="text-primary" />}
          // Its test posts a real message into the owner's channel, so it never runs by itself.
          autoTest={false}
          testLabel="Send a test"
          testBlocked={alerts.enabled ? undefined : "Turn on alerts first"}
          fields={[
            {
              // A secret: a Discord or Slack webhook address works as a password for that channel.
              key: "notify.webhook.url",
              label: "Address",
              kind: "password",
              placeholder: "https://discord.com/api/webhooks/…",
            },
            {
              key: "notify.webhook.auth_header_name",
              label: "Header name",
              kind: "text",
              placeholder: "Authorization",
              hint: "Only if your receiver needs a key, as ntfy, Gotify and n8n can. Clear the name to stop sending a header.",
            },
            {
              key: "notify.webhook.auth_header_value",
              label: "Header value",
              kind: "password",
              placeholder: "Bearer …",
              hint: "Sent with every message. Hidden once saved.",
            },
          ]}
        />
        {/* The switch and the events sit with the webhook they send to: one Webhook, one place. */}
        <NotificationsSection alerts={alerts} />
      </ConnectionGroup>
      {/* Required by the TMDB API terms of use whenever their data is displayed. */}
      <p className="text-xs text-muted-foreground">
        This product uses the TMDB API but is not endorsed or certified by TMDB.
      </p>
    </div>
  );
}

/**
 * Saving the address sends nothing by itself: the switch is in this card's header and the events are just
 * below it. Once an address is saved, say which of those states it is in.
 */
function WebhookNextStep({ settings }: { settings: Settings }) {
  const events = settings["notify.webhook.events"];
  const count = Array.isArray(events) ? events.length : 0;
  if (!settingBool(settings, "notify.webhook.enabled")) return "Not sending yet. Turn on Send alerts.";
  if (count === 0) return "On, but nothing is ticked. Choose what to send below.";
  return `Sends ${plural(count, "kind")} of alert, chosen below.`;
}

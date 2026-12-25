import { useMutation } from "@tanstack/react-query";
import { Compass, Film, Globe, Inbox, Server, Tv, Webhook } from "lucide-react";
import type { ReactNode } from "react";

import {
  MdblistGlyph,
  TautulliGlyph,
  TmdbGlyph,
} from "@/components/brand-glyphs";
import { ConnectionCard } from "@/components/connection-card";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { NotificationsSection, WebhookAlertsSwitch } from "@/components/settings/notifications-section";
import { useWebhookAlerts } from "@/components/settings/webhook-alerts";
import { api } from "@/lib/api";
import { settingBool, settingString } from "@/lib/format";
import { plainTestMessage } from "@/lib/plain-test-error";
import { CURATOR_PROVIDERS, findProvider } from "@/lib/providers";
import { latestRunChain } from "@/lib/dashboard-status";
import { useRuns } from "@/lib/queries";
import { hasExa, hasExternalSearch, hasKeenable, hasNativeWebSearch, hasSearxng } from "@/lib/sources";
import type { Run, Settings, TestableService } from "@/lib/types";

/** What "Where to search" offers. This card is the only place the backend is chosen; the AI web search
 *  card on Defaults names it and links here. */
const SEARCH_BACKENDS = [
  { value: "exa", label: "Exa" },
  { value: "native", label: "AI Search" },
  { value: "searxng", label: "SearXNG" },
  { value: "keenable", label: "Keenable" },
] as const;

/** Providers whose own model can search the web. Mirrors NATIVE_WEB_SEARCH_PROVIDERS in sources.ts
 *  and `supports_native_web_search` on each curator. Local/OpenAI-compatible runtimes are absent
 *  because there is no tool to switch on — they speak `/v1/chat/completions` and nothing else. */
const CAN_SEARCH_ALONE = ["anthropic", "openai", "google"];

/** The AI providers this backend can actually use, with a reason on any it can't.
 *
 *  Three different answers, which is why one flat list was never going to work:
 *  - `exa`     — every provider, plus None: Exa extracts titles itself, so an AI is optional here.
 *  - `native`  — only providers whose model can search. A local model has no search tool at all.
 *  - `searxng` — every provider EXCEPT None: raw snippets need something to read them.
 *  - `keenable` — the same as SearXNG: snippets only. */
function providerOptionsFor(values: Record<string, string>) {
  const backend = values["llm_web.search_provider"] || "native";
  return CURATOR_PROVIDERS.map((provider) => {
    const isNone = provider.id === "none";
    if (backend === "native" && !CAN_SEARCH_ALONE.includes(provider.id))
      return {
        value: provider.id,
        label: provider.label,
        disabled: true,
        reason: isNone
          ? "AI search needs an AI provider. Pick Exa to search without one."
          : `${provider.label} cannot search the web. Pick Exa, SearXNG or Keenable and it can still choose the titles.`,
      };
    if (backend === "searxng" && isNone)
      return {
        value: provider.id,
        label: provider.label,
        disabled: true,
        reason:
          "SearXNG returns raw pages, so it needs an AI provider (a local one is fine) to read them. Exa does not.",
      };
    if (backend === "keenable" && isNone)
      return {
        value: provider.id,
        label: provider.label,
        disabled: true,
        reason:
          "Keenable returns web snippets, so something has to read them to find the titles. Pick any provider (a local one works) or switch to Exa above, which reads its own results.",
      };
    return { value: provider.id, label: provider.label };
  });
}

/** The line under the provider buttons: whether one is needed here, and the Gemini caveat.
 *
 *  Gemini is NOT disabled. Re-measured 2026-09-03 under the year-anchored prompt: it still issues no
 *  search queries, but returned 12 of 12 titles from 2024 or later, overlapping what a searching
 *  control found. Its training data is recent enough. The real cost is that it cannot refresh itself
 *  as its cutoff recedes — a caveat, not a defect, so it says so rather than blocking the choice. */
function providerHint(values: Record<string, string>): string | undefined {
  const backend = values["llm_web.search_provider"] || "native";
  const provider = values["curator.provider"] || "none";
  // If the SELECTED provider is one this backend can't use, that is the only thing worth saying —
  // and it has to be said in text: a disabled button carries `pointer-events-none`, so its tooltip
  // is unreachable by both mouse and keyboard.
  const blocked = providerOptionsFor(values).find(
    (o) => o.value === provider && o.disabled,
  );
  if (blocked?.reason) return blocked.reason;
  if (backend === "native" && provider === "google")
    return "Gemini does not search; it answers from its training data, so picks age with the model.";
  if (backend === "exa")
    return "Optional. Picks which of Exa’s titles suit each person; on OpenAI or Gemini it also makes poster art.";
  if (backend === "searxng")
    return "Required: reads SearXNG’s raw snippets. Any provider works, including local.";
  if (backend === "keenable")
    return "Required: reads Keenable’s snippets. Any provider works, including local.";
  return "Required: your AI does the searching.";
}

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

/** The line under the backend buttons: whether this backend needs an AI provider, and what it does
 *  without one. The answer differs per backend and none of it was visible anywhere:
 *
 *  - native  — the AI IS the search, so an AI is required by definition (and Gemini declines to).
 *  - exa     — Exa extracts titles itself via `outputSchema`, so it works with NO AI at all.
 *  - searxng — returns raw snippets, so something must read them: an AI is required.
 *  - keenable — the same: snippets only, so an AI is required.
 *
 *  Worth stating plainly because the failure was silent and expensive: Exa with the provider set to
 *  None would pay for every search and discard the titles. */
function backendHint(chosen: string | undefined): string | undefined {
  const backend = chosen || "native";
  if (backend === "exa")
    return "Recommended. Reads its own results, so no AI provider is needed.";
  if (backend === "searxng")
    return "Self-hosted. It needs an AI provider below to read its web snippets.";
  if (backend === "keenable")
    return "Keenable logs queries and IP addresses, with or without a key. It needs an AI provider below to read its web snippets.";
  // native — which provider does the searching, and its caveats, belong to the provider field below.
  return "Your AI searches the web itself, in one call per person. Billed by your provider.";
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

/** What the one Test button probes.
 *
 *  The external backend when one is set up — a bad Exa key is the failure people actually hit — and
 *  the AI provider otherwise. With the provider on None and no external backend there is nothing to
 *  probe: the card is built-in only (`searchBuiltInOnly`) and runs no test.
 *
 *  Deliberately never `native_search`: that probe fires a REAL billable web search, and this card
 *  auto-tests on every visit to Settings. `NativeSearchTest` runs it, only when the owner presses it. */
function testableSearchService(settings: Settings): TestableService {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  if (chosen === "exa" && hasExa(settings)) return "exa";
  if (chosen === "searxng" && hasSearxng(settings)) return "searxng";
  if (hasKeenable(settings)) return "keenable";
  // No external backend on file: the useful probe is the AI provider itself.
  return "llm";
}

/** Runs one real search with the AI provider's own web-search tool, which the card's silent test cannot: a plan
 *  or model without the tool answers a plain prompt and fails every run. A button, never automatic: it is billed. */
function NativeSearchTest() {
  const test = useMutation({ mutationFn: () => api.testConnection("native_search") });
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Button type="button" variant="outline" size="sm" onClick={() => test.mutate()} loading={test.isPending}>
          Test web search
        </Button>
        <span>Runs one real search, which your AI provider bills.</span>
      </div>
      {test.data ? (
        <TestResult result={{ ...test.data, message: plainTestMessage(test.data, "AI web search") }} />
      ) : null}
      {test.isError ? <TestResult error={test.error} /> : null}
    </div>
  );
}

/** The collapsed card's one-line state. Covers BOTH halves the merged card owns, because either
 *  alone is a real configuration: with `exa` chosen but no key yet, a perfectly good Claude key was
 *  rendering as "Not set up" with a disabled Test button, because `configured` is `Boolean(summary)`. */
function searchSummary(settings: Settings): string {
  const chosen = settingString(settings, "llm_web.search_provider") || "native";
  const providerId = settingString(settings, "curator.provider");
  // "None" (heuristic mode) is a choice, so it names itself here beside an external backend. With no
  // external backend the card is built-in only, and shows neither this line nor a Test button.
  const ai = providerId ? (findProvider(providerId)?.label ?? providerId) : "";
  const where =
    chosen === "searxng"
      ? hasSearxng(settings)
        ? `SearXNG · ${settingString(settings, "searxng.url")}`
        : ""
      : hasKeenable(settings)
        ? "Keenable"
        : chosen === "exa"
        ? hasExa(settings)
          ? "Exa"
          : ""
        : // "its own web search" only where there IS one — never for None or a local model.
          providerId && providerId !== "none"
          ? "its own web search"
          : "";
  // Either half alone counts as configured: Exa runs with no AI, and a saved AI key is real even
  // before its backend has one. Empty only when genuinely nothing is set.
  if (ai && where) return `${ai} · ${where}`;
  return where || ai;
}

/** How long a web search is reused before it is paid for again — the copy half of
 *  `WEB_SEARCH_CACHE_TTL_S` in shortlist/engine/candidates.py. Kept in step by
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
  // Only where an external backend is actually set up. `run_persistence` always writes
  // `exa_searches`, so without this a native-only (Claude) server reads "Last run: 0 web searches"
  // while its provider searched all night, and a server that removed its backend keeps showing the
  // count from before.
  if (lastSearches == null || !hasExternalSearch(settings)) return undefined;
  // The cache is why this number is far lower than "people x titles" and why it swings run to run,
  // so state it here rather than leaving the count looking broken. It is also the only place the
  // owner is told their picks can lag a new release by up to a week.
  // Mirrors WEB_SEARCH_CACHE_TTL_S (shortlist/engine/candidates.py); test_cache_ttl_matches_the_ui
  // fails if the two drift apart.
  return `Last run: ${lastSearches.toLocaleString()} web search${lastSearches === 1 ? "" : "es"} · results cached for ${WEB_SEARCH_CACHE_DAYS} days`;
}

/** Searches in the latest finished run plus the scheduled runs chained with it. Two cron groups run
 *  back to back and the second often searches nothing, so its 0 must not stand in for the night. */
function lastNightsSearches(runs: Run[] | undefined): number | undefined {
  const chain = latestRunChain(runs)?.runs ?? [runs?.find((r) => r.finished_at)];
  const counts = chain.map((run) => run?.stats?.exa_searches);
  return counts.some((n) => n != null) ? counts.reduce<number>((sum, n) => sum + (n ?? 0), 0) : undefined;
}

/** "2 of 4 set up": how many of a group's services have something on file. Set up, not "connected" —
 *  whether each one actually answers is its own pill, from a real test. */
function setUpCount(summaries: string[]): string {
  const done = summaries.filter(Boolean).length;
  return done === 0 ? "None set up" : `${done} of ${summaries.length} set up`;
}

/** One group of services: a heading, a line on why the group matters, and one row per service. */
function ConnectionGroup({
  id,
  title,
  description,
  count,
  children,
}: {
  id: string;
  title: string;
  description: string;
  count?: string;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      aria-labelledby={`${id}-title`}
      className="scroll-mt-32 overflow-hidden rounded-lg border bg-card md:scroll-mt-8"
    >
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1 border-b px-4 py-3.5 sm:px-5">
        <div className="min-w-0 space-y-0.5">
          <h2 id={`${id}-title`} className="text-sm font-semibold">
            {title}
          </h2>
          <p className="max-w-prose text-sm text-muted-foreground">{description}</p>
        </div>
        {count && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{count}</span>}
      </div>
      <div className="divide-y">{children}</div>
    </section>
  );
}

/** Connections: every service Shortlist talks to, one row each, editable and testable in place. */
export function ConnectionsSection({ settings }: { settings: Settings }) {
  const runs = useRuns();
  const lastSearches = lastNightsSearches(runs.data);
  // "No AI" is a choice, not a connection: rows use the built-in picker and there is nothing to test.
  const searchBuiltInOnly = settingString(settings, "curator.provider") === "none" && !hasExternalSearch(settings);
  const alerts = useWebhookAlerts(settings);
  const summaries = {
    plex: settingString(settings, "plex.url"),
    tmdb: settingString(settings, "tmdb.apikey") ? "API key saved" : "",
    search: searchSummary(settings),
    tautulli: settingString(settings, "tautulli.url"),
    trakt: settingString(settings, "trakt.client_id") ? "API key saved" : "",
    mdblist: settingString(settings, "requests.mdblist.apikey") ? "API key saved" : "",
    overseerr: settingString(settings, "requests.overseerr.url"),
    radarr: settingString(settings, "requests.radarr.url"),
    sonarr: settingString(settings, "requests.sonarr.url"),
    webhook: settingString(settings, "notify.webhook.url")
      ? settingString(settings, "notify.webhook.auth_header_value") &&
        settingString(settings, "notify.webhook.auth_header_name")
        ? "Address and auth header saved"
        : "Address saved"
      : "",
  };
  return (
    <div id="connections" className="scroll-mt-32 space-y-6 md:scroll-mt-8">

      <ConnectionGroup
        id="connections-essential"
        title="Essential"
        description="Required."
        count={setUpCount([summaries.plex, summaries.tmdb])}
      >
        <ConnectionCard
          service="plex"
          title="Plex"
          need="required"
          purpose="Watch history source and row destination."
          settings={settings}
          summary={summaries.plex}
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
          summary={summaries.tmdb}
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
        id="connections-discovery"
        title="Discovery & watch history"
        description="Optional. Adds title sources or nicer names."
        count={setUpCount([searchBuiltInOnly ? "" : summaries.search, summaries.tautulli, summaries.trakt, summaries.mdblist])}
      >
        <ConnectionCard
          service={testableSearchService(settings)}
          testId="connection-llm"
          title="AI web search"
          need="optional"
          purpose="Finds titles critics and “watch next” articles recommend and keeps those you own. Optional."
          settings={settings}
          summary={summaries.search}
          builtInOnly={searchBuiltInOnly}
          glyph={<Globe aria-hidden className="text-primary" />}
          footnote={
            usesNativeSearch(settings) ? (
              <NativeSearchTest
                key={`${settingString(settings, "curator.provider")}/${settingString(settings, "curator.model")}`}
              />
            ) : (
              searchFootnote(settings, lastSearches)
            )
          }
          fields={[
            {
              key: "llm_web.search_provider",
              label: "Where to search",
              kind: "select",
              options: [...SEARCH_BACKENDS],
              hint: (v) => backendHint(v["llm_web.search_provider"]),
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
            {
              key: "curator.provider",
              label: "AI provider",
              kind: "select",
              // The list narrows to what the chosen backend can actually use. Disabled options stay
              // visible with the reason attached, so "why can't I pick this?" is answered in place.
              options: providerOptionsFor,
              hint: providerHint,
              // Switching provider invalidates the old provider's model + key — clear both so the new
              // provider's models load fresh once its key is entered.
              resets: ["curator.model", "curator.api_key"],
            },
            {
              key: "curator.model",
              label: "Model (blank = a sensible default)",
              kind: "model",
              placeholder: "e.g. claude-haiku-4-5",
              showIf: (v) => v["curator.provider"] !== "none",
            },
            {
              key: "curator.api_key",
              label: "API key",
              kind: "password",
              showIf: (v) =>
                // A local server needs no key, but a hosted gateway (OpenRouter) does — so the
                // field stays and the backend substitutes a placeholder when it's left blank.
                !["none", "ollama"].includes(v["curator.provider"] ?? ""),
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
              showIf: (v) =>
                ["openai_compatible", "ollama"].includes(
                  v["curator.provider"] ?? "",
                ),
            },
          ]}
        />
        <ConnectionCard
          service="tautulli"
          title="Tautulli"
          purpose="Supplies display names, so rows say “Sarah” instead of an email address."
          settings={settings}
          summary={summaries.tautulli}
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
          purpose="Adds Trakt’s related titles. Turn it on under Defaults → Title sources."
          settings={settings}
          summary={summaries.trakt}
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
          summary={summaries.mdblist}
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
        count={setUpCount([summaries.overseerr, summaries.radarr, summaries.sonarr])}
      >
        <ConnectionCard
          service="overseerr"
          title="Overseerr / Jellyseerr"
          purpose="Use instead of Radarr and Sonarr: Shortlist files a request and Overseerr applies its own quality and approval rules. Works with Jellyseerr and Seerr too."
          settings={settings}
          summary={summaries.overseerr}
          unsetLabel="Not set up"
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
          summary={summaries.radarr}
          unsetLabel="Not set up"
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
          summary={summaries.sonarr}
          unsetLabel="Not set up"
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
        description="Sends run results to a webhook."
      >
        <ConnectionCard
          service="notify"
          title="Webhook"
          purpose="Sends alerts to any webhook receiver (Discord, Slack, ntfy, Gotify, n8n)."
          settings={settings}
          footnote={settingString(settings, "notify.webhook.url") ? <WebhookNextStep settings={settings} /> : undefined}
          headerExtra={<WebhookAlertsSwitch alerts={alerts} />}
          summary={summaries.webhook}
          unsetLabel="Not set up"
          glyph={<Webhook aria-hidden className="text-primary" />}
          // Its test posts a real message into the owner's channel, so it never runs by itself.
          autoTest={false}
          testLabel="Send a test"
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
        <NotificationsSection settings={settings} alerts={alerts} />
      </ConnectionGroup>
      {/* Required by the TMDB API terms of use whenever their data is displayed. */}
      <p className="text-xs text-muted-foreground">
        This product uses the TMDB API but is not endorsed or certified by TMDB.
      </p>
    </div>
  );
}

/**
 * Saving the address sends nothing by itself: the switch and the events are just below it, under
 * Notifications. Once an address is saved, say which of those states it is in and link there.
 */
function WebhookNextStep({ settings }: { settings: Settings }) {
  if (!settingString(settings, "notify.webhook.url")) return null;
  const events = settings["notify.webhook.events"];
  const count = Array.isArray(events) ? events.length : 0;
  const lead = !settingBool(settings, "notify.webhook.enabled")
    ? "Not sending yet. Turn it on and choose what to send in"
    : count === 0
      ? "On, but nothing is ticked. Choose what to send in"
      : `Sends ${count} ${count === 1 ? "kind" : "kinds"} of alert. Change them in`;
  return (
    <>
      {lead}{" "}
      <a
        href="#notifications"
        className="font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        Notifications →
      </a>
    </>
  );
}

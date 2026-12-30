import type { UseQueryResult } from "@tanstack/react-query";
import { Fragment, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";

import { MAX_SEEDS_LABEL } from "@/components/fields/max-seeds-field";
import { HistoryMixField, HISTORY_MIX_HELP, HISTORY_MIX_LABEL } from "@/components/fields/history-mix-field";
import { RECENT_COUNT_LABEL } from "@/components/fields/recent-count-field";
import { AiWebSearchCard } from "@/components/settings/ai-web-search-card";
import { RefreshDaysField } from "@/components/settings/refresh-days-field";
import { IdleHoldField } from "@/components/settings/idle-hold-field";
import { InlineKeyField } from "@/components/settings/inline-key-field";
import { RecencySlider } from "@/components/settings/recency-slider";
import { WatchedSlider } from "@/components/settings/watched-slider";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { NumberInput } from "@/components/fields/number-input";
import { settingContainer, useModifiedMarks } from "@/components/settings/modified-marks";
import { TitleLine } from "@/components/settings/modified";
import { useSaveBarReport } from "@/components/settings/save-bar-context";
import {
  SettingBlock,
  SettingRow,
  SettingsPanel,
  SettingsSection,
} from "@/components/settings/section-layout";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { Switch } from "@/components/ui/switch";
import {
  asColdStart,
  COLD_START_HINTS,
  COLD_START_LABELS,
  COLD_STARTS,
} from "@/lib/rows/cold-start";
import { useBuiltinWebPrompt } from "@/lib/queries";
import {
  asRatingSource,
  RATING_LABELS,
  RATING_SOURCES,
} from "@/lib/requests/rating-sources";
import { useSettingsForm } from "@/lib/autosave";
import { plural } from "@/lib/format";
import { recencySeed } from "@/lib/rows/row-globals";
import {
  IDLE_HOLD_DAYS_DEFAULT,
  REFRESH_DAYS_DEFAULT,
  RECENCY_DEFAULT,
  WATCHED_PCT_DEFAULT,
  MAX_MAX_SEEDS,
  MAX_MIN_HISTORY,
  MAX_RECENT_COUNT,
  MIN_GLOBAL_MAX_SEEDS,
  MIN_MIN_HISTORY,
  MIN_RECENT_COUNT,
} from "@/lib/constants";
import { mixModeLine } from "@/lib/rows/history-mix";
import { useLibraryStatus, useSettingDefaults } from "@/lib/queries";
import {
  globalSources,
  hasCurator, hasTrakt,
  SIMILARITY_LABEL,
  SOURCES,
} from "@/lib/rows/sources";
import type { LibraryStatus, Settings, WebPromptPreview } from "@/lib/types";

// Every source except AI web search — that one gets its own card (its toggle plus what it costs;
// the backend it searches with lives on the Connections card).
const SIMPLE_SOURCES = SOURCES.filter((s) => s.id !== "llm_web");

/** The look-back for "older watches", by the years the server stores (0 = any time). */
const LOOKBACK_LABELS: Record<number, string> = {
  0: "Any time",
  5: "Last 5 years",
  3: "Last 3 years",
  1: "Last year",
};

/** A global 0..1 setting, edited as whole percent. */
function readPercent(
  settings: Settings,
  key: string,
  fallback: number,
  min = 0,
): number {
  const value = Number(settings[key]);
  if (!Number.isFinite(value)) return fallback;
  return Math.round(Math.min(1, Math.max(min, value)) * 100);
}

/** A global setting that is already a whole number in its own units (days, counts). */
function readWholeNumber(
  settings: Settings,
  key: string,
  fallback: number,
): number {
  const value = Number(settings[key]);
  return Number.isFinite(value) ? Math.round(value) : fallback;
}

/**
 * The `llm_web.instructions` to store. Blank, or Shortlist's own template untouched, is "" — it IS the
 * default — so typing nothing or clicking Write your own and walking away changes no row's recipe.
 */
function storedInstructions(text: string, builtinTemplate: string): string {
  const trimmed = text.trim();
  return trimmed === "" || trimmed === builtinTemplate.trim() ? "" : text;
}

/** When an enabled source is missing its dependency, show how to satisfy it RIGHT HERE. */
function InlineFix({
  sourceId,
  settings,
}: {
  sourceId: string;
  settings: Settings;
}) {
  if (sourceId === "trakt" && !hasTrakt(settings)) {
    return (
      <InlineKeyField
        settingKey="trakt.client_id"
        label="Trakt API key"
        placeholder="Trakt app client id"
        hint="Paste your Trakt app client ID to turn this source on."
        helpUrl="https://trakt.tv/oauth/applications"
        settings={settings}
      />
    );
  }
  if (sourceId === "ai_similar" && !hasCurator(settings)) {
    return (
      <p className="text-sm text-warning">
        The AI names similar titles source needs an AI provider.{" "}
        <Link to="/settings/connections#connection-llm" className="font-medium text-primary hover:underline">Add one in Connections</Link>
      </p>
    );
  }
  return null;
}

/** Says something only while there is something to say: a problem, or titles still to read. */
function LibraryReading({ status }: { status: LibraryStatus }) {
  if (status.problem) return <p className="text-sm text-warning">{status.problem}</p>;
  if (status.titles === 0) return <p className="text-sm text-muted-foreground">Your libraries haven't been read yet. Press Check now on the Library page.</p>;
  if (status.ready >= status.titles) return null;
  return (
    <p role="status" className="text-sm text-muted-foreground">
      Reading your library: {status.ready.toLocaleString("en-US")} of {status.titles.toLocaleString("en-US")} titles done.
    </p>
  );
}

function readForm(settings: Settings) {
  const recentCount = Number(settings["recommendations.recent_count"]);
  const maxSeeds = Number(settings["recommendations.max_seeds"]);
  const minHistory = Number(settings["recommendations.min_history"]);
  const dislikeThreshold = Number(settings["recommendations.dislike_threshold"]);
  return {
    enabled: globalSources(settings),
    similarity: settings["library.similarity"] !== false,
    watchedPct: readPercent(settings, "recommendations.watched_pct", WATCHED_PCT_DEFAULT),
    refreshDays: readWholeNumber(settings, "recommendations.refresh_days", REFRESH_DAYS_DEFAULT),
    idleHoldDays: readWholeNumber(settings, "recommendations.idle_hold_days", IDLE_HOLD_DAYS_DEFAULT),
    recency: readPercent(settings, "recommendations.recency", RECENCY_DEFAULT, -1),
    recentCount: Number.isFinite(recentCount) ? Math.min(25, Math.max(1, recentCount)) : 10,
    favouriteCount: readWholeNumber(settings, "recommendations.favourite_count", 0),
    olderCount: readWholeNumber(settings, "recommendations.older_count", 0),
    olderLookback: readWholeNumber(settings, "recommendations.older_lookback_years", 0),
    ratingSource: asRatingSource(settings["recommendations.rating_source"]),
    maxSeeds: Number.isFinite(maxSeeds) ? Math.min(100, Math.max(5, maxSeeds)) : 30,
    minHistory: Number.isFinite(minHistory) ? Math.min(100, Math.max(1, minHistory)) : 10,
    coldStart: asColdStart(settings["recommendations.cold_start"]),
    usePlexRatings: settings["recommendations.use_plex_ratings"] !== false,
    dislikeThreshold: Number.isFinite(dislikeThreshold) ? Math.min(6, Math.max(0, dislikeThreshold)) : 2,
    aiInstructions: String(settings["llm_web.instructions"] ?? ""),
  };
}

export function RecommendationsSection({ settings }: { settings: Settings }) {
  // Persist the owner's INTENT (the enabled set as chosen). A source whose dependency isn't met yet
  // no-ops safely in the engine and shows an inline "here's what's needed" prompt — never a silent lie.
  const builtinTemplate = useRef("");
  const { form, set, ...save } = useSettingsForm(readForm(settings), (next) => ({
      "candidates.sources": next.enabled,
      "library.similarity": next.similarity,
      "recommendations.min_history": next.minHistory,
      "recommendations.cold_start": next.coldStart,
      "recommendations.use_plex_ratings": next.usePlexRatings,
      "recommendations.dislike_threshold": next.dislikeThreshold,
      "recommendations.watched_pct": next.watchedPct / 100,
      "recommendations.refresh_days": next.refreshDays,
      "recommendations.idle_hold_days": next.idleHoldDays,
      "recommendations.recency": next.recency / 100,
      "recommendations.recent_count": next.recentCount,
      "recommendations.favourite_count": next.favouriteCount,
      "recommendations.older_count": next.olderCount,
      "recommendations.older_lookback_years": next.olderLookback,
      "recommendations.max_seeds": next.maxSeeds,
      "recommendations.rating_source": next.ratingSource,
      "llm_web.instructions": storedInstructions(next.aiInstructions, builtinTemplate.current),
  }));
  const {
    enabled,
    similarity,
    watchedPct,
    refreshDays,
    idleHoldDays,
    recency,
    recentCount,
    favouriteCount,
    olderCount,
    olderLookback,
    ratingSource,
    maxSeeds,
    minHistory,
    coldStart,
    usePlexRatings,
    dislikeThreshold,
    aiInstructions,
  } = form;
  const setEnabled = (value: (typeof form)["enabled"]) => set({ enabled: value });
  const setSimilarity = (value: (typeof form)["similarity"]) => set({ similarity: value });
  const setWatchedPct = (value: (typeof form)["watchedPct"]) => set({ watchedPct: value });
  const setRefreshDays = (value: (typeof form)["refreshDays"]) => set({ refreshDays: value });
  const setIdleHoldDays = (value: (typeof form)["idleHoldDays"]) => set({ idleHoldDays: value });
  const setRecency = (value: (typeof form)["recency"]) => set({ recency: value });
  const setRecentCount = (value: (typeof form)["recentCount"]) => set({ recentCount: value });
  const setFavouriteCount = (value: (typeof form)["favouriteCount"]) => set({ favouriteCount: value });
  const setOlderCount = (value: (typeof form)["olderCount"]) => set({ olderCount: value });
  const setOlderLookback = (value: (typeof form)["olderLookback"]) => set({ olderLookback: value });
  const setRatingSource = (value: (typeof form)["ratingSource"]) => set({ ratingSource: value });
  const setMaxSeeds = (value: (typeof form)["maxSeeds"]) => set({ maxSeeds: value });
  const setMinHistory = (value: (typeof form)["minHistory"]) => set({ minHistory: value });
  const setColdStart = (value: (typeof form)["coldStart"]) => set({ coldStart: value });
  const setUsePlexRatings = (value: (typeof form)["usePlexRatings"]) => set({ usePlexRatings: value });
  const setDislikeThreshold = (value: (typeof form)["dislikeThreshold"]) => set({ dislikeThreshold: value });
  const setAiInstructions = (value: (typeof form)["aiInstructions"]) => set({ aiInstructions: value });

  const toggle = (id: string) =>
    set((previous) => ({
      enabled: previous.enabled.includes(id)
        ? previous.enabled.filter((x) => x !== id)
        : [...previous.enabled, id],
    }));

  const webSearchOn = enabled.includes("llm_web");
  // Shortlist's built-in guidance: shown until the owner writes their own, and the template (placeholders
  // unfilled) that "Write your own" starts from and that saving compares against.
  const builtin = useBuiltinWebPrompt(
    String(settings["llm_web.search_provider"] || "native"),
    recencySeed(settings),
    {},
    webSearchOn,
  );
  useEffect(() => {
    builtinTemplate.current = builtin.data?.builtin_template ?? "";
  }, [builtin.data]);
  useSaveBarReport("recommendations", save);

  // Each setting that differs from its built-in default, in the units this section holds it in.
  // `reset` goes through the section's own state, so the usual auto-save writes it.
  const mark = useModifiedMarks();
  const asPercent = (raw: unknown) => Math.round(Number(raw) * 100);
  const sortedSources = [...enabled].sort();
  const mSources = mark("candidates.sources", sortedSources, {
    fromDefault: (raw) => [...(raw as string[])].sort(),
    label: (ids) => ids.map((id) => SOURCES.find((source) => source.id === id)?.label ?? id).join(", ") || "none",
    reset: setEnabled,
  });
  const mSimilarity = mark("library.similarity", similarity, {
    label: (on) => (on ? "on" : "off"),
    reset: setSimilarity,
  });
  // Read only while this tab is showing: every tab stays mounted.
  const { tab } = useParams();
  const library = useLibraryStatus(tab === "defaults").data;
  const mRefresh = mark("recommendations.refresh_days", refreshDays, {
    fromDefault: Number,
    label: (days) => plural(days, "day"),
    reset: setRefreshDays,
  });
  const mWatched = mark("recommendations.watched_pct", watchedPct, {
    fromDefault: asPercent,
    label: (pct) => `${pct}%`,
    reset: setWatchedPct,
  });
  const mRecency = mark("recommendations.recency", recency, {
    fromDefault: asPercent,
    label: (pct) => (pct < 0 ? `${-pct}% older` : `${pct}% preference`),
    reset: setRecency,
  });
  const mIdle = mark("recommendations.idle_hold_days", idleHoldDays, {
    fromDefault: Number,
    label: (days) => (days === 0 ? "off" : plural(days, "day")),
    reset: setIdleHoldDays,
  });
  const mMaxSeeds = mark("recommendations.max_seeds", maxSeeds, {
    fromDefault: Number,
    label: (count) => plural(count, "watch", "watches"),
    reset: setMaxSeeds,
  });
  const mRecentCount = mark("recommendations.recent_count", recentCount, {
    fromDefault: Number,
    label: (count) => plural(count, "watch", "watches"),
    reset: setRecentCount,
  });
  // One control for two settings, so one mark: its reset has to put both halves back together.
  const olderDefault = Number(useSettingDefaults().data?.["recommendations.older_count"]);
  const mHistoryMix = mark(
    "recommendations.favourite_count",
    { favourites: favouriteCount, older: olderCount },
    {
      fromDefault: (raw) => ({ favourites: Number(raw), older: olderDefault }),
      label: (mix) => `${mix.favourites} favourites, ${mix.older} older watches`,
      reset: (mix) => {
        setFavouriteCount(mix.favourites);
        setOlderCount(mix.older);
      },
    },
  );
  const mLookback = mark("recommendations.older_lookback_years", olderLookback, {
    fromDefault: Number,
    label: (years) => LOOKBACK_LABELS[years] ?? `${years} years`,
    reset: setOlderLookback,
  });
  const mRatings = mark("recommendations.use_plex_ratings", usePlexRatings, {
    label: (on) => (on ? "on" : "off"),
    reset: setUsePlexRatings,
  });
  const mDislike = mark("recommendations.dislike_threshold", dislikeThreshold, {
    fromDefault: Number,
    label: (value) => `${value / 2} ${value === 2 ? "star" : "stars"} and below`,
    reset: setDislikeThreshold,
  });
  const mMinHistory = mark("recommendations.min_history", minHistory, {
    fromDefault: Number,
    label: (count) => `${count} watched titles`,
    reset: setMinHistory,
  });
  const mColdStart = mark("recommendations.cold_start", coldStart, {
    fromDefault: asColdStart,
    label: (choice) => COLD_START_LABELS[choice],
    reset: setColdStart,
  });
  const mRatingSource = mark("recommendations.rating_source", ratingSource, {
    fromDefault: asRatingSource,
    label: (source) => RATING_LABELS[source],
    reset: setRatingSource,
  });
  return (
    <>
      <SettingsSection
        id="sources"
        title="Where picks come from"
        description="Rows picked from what people watch use these, unless you choose others on the row."
        modified={mSources}
      >
        <SettingsPanel>
          {SIMPLE_SOURCES.map((source) => (
            <Fragment key={source.id}>
            {source.id === "library_similar" && (
              <SettingRow
                title={SIMILARITY_LABEL}
                description="Reads the plot, cast and genres of everything in your libraries, on your server. The first read takes a few minutes."
                modified={mSimilarity}
                control={<Switch checked={similarity} onCheckedChange={setSimilarity} aria-label={SIMILARITY_LABEL} />}
              >
                {similarity && library?.enabled && <LibraryReading status={library} />}
              </SettingRow>
            )}
            <SettingRow
              title={source.label}
              description={source.desc}
              control={<Switch checked={enabled.includes(source.id)} disabled={source.id === "library_similar" && !similarity} onCheckedChange={() => toggle(source.id)} aria-label={`Enable ${source.label}`} />}
            >
              {enabled.includes(source.id) && <InlineFix sourceId={source.id} settings={settings} />}
              {source.id === "library_similar" && !similarity && <p className="text-sm text-warning">Turn on {SIMILARITY_LABEL} first.</p>}
            </SettingRow>
            </Fragment>
          ))}
          {enabled.length === 0 && <p role="status" className="px-4 py-3 text-sm text-warning sm:px-5">Nothing enabled. Shortlist uses Similar titles (TMDB), Popular in their favourite genres (TMDB) and Similar titles in your library. Turn on a source to choose your own.</p>}
          <SettingDisclosure title="AI web search" value={webSearchOn ? "On" : "Off"} description="Finds titles beyond the usual sources." defaultOpen={webSearchOn}>
            <p className="text-sm text-muted-foreground">The TMDB sources need no AI. With none added in <Link to="/settings/connections#connection-llm" className="font-medium text-primary hover:underline">Connections</Link>, rows still build, ranked by score.</p>
            <AiWebSearchCard settings={settings} enabled={webSearchOn} onToggle={() => toggle("llm_web")} />
            <AiInstructionsDefault value={aiInstructions} onChange={setAiInstructions} webSearchOn={webSearchOn} builtin={builtin} />
          </SettingDisclosure>
        </SettingsPanel>
      </SettingsSection>

      <SettingsSection
        id="refresh"
        title="Refresh & variety"
      >
        <SettingsPanel>
          <SettingBlock
            title="Titles refresh every"
            htmlFor="refresh-days"
            modified={mRefresh}
            description="How often a row swaps in new titles. Each row keeps its own schedule."
          >
            <RefreshDaysField id="refresh-days" value={refreshDays} onChange={setRefreshDays} />
          </SettingBlock>
          <SettingBlock title="Already-watched titles" htmlFor="watched-pct" modified={mWatched} description="How much of a row may be familiar.">
            <WatchedSlider id="watched-pct" value={watchedPct} onChange={setWatchedPct} />
          </SettingBlock>
          <SettingBlock title="Recent releases" htmlFor="recency" modified={mRecency} description="Lean towards newer or older releases without filtering anything out.">
            <RecencySlider id="recency" value={recency} onChange={setRecency} />
          </SettingBlock>
          <SettingDisclosure title="More recommendation controls" value="Show" description="Watch history, ratings and inactive people.">
            <div {...settingContainer("space-y-2 border-t pt-4")}>
              <TitleLine modified={mIdle} name="Hold for inactive people">
                <Label htmlFor="idle-hold-days">
                  Hold for inactive people
                </Label>
              </TitleLine>
              <p className="text-sm text-muted-foreground">
                Skips refreshing the row of anyone who has watched nothing since it was
                built.
              </p>
              <IdleHoldField
                id="idle-hold-days"
                value={idleHoldDays}
                cadence={refreshDays}
                scope="global"
                onChange={setIdleHoldDays}
              />
            </div>
            <div {...settingContainer("space-y-2 border-t pt-4")}>
              <TitleLine modified={mMaxSeeds} name={MAX_SEEDS_LABEL}>
                <Label htmlFor="max-seeds">
                  {MAX_SEEDS_LABEL}
                </Label>
              </TitleLine>
              <p className="text-sm text-muted-foreground">
                How many recent watches Shortlist uses to work out someone&rsquo;s
                taste. Applies to every source.
              </p>
              <div className="flex items-center gap-2">
                <NumberInput
                  id="max-seeds"
                  min={MIN_GLOBAL_MAX_SEEDS}
                  max={MAX_MAX_SEEDS}
                  value={maxSeeds}
                  onCommit={setMaxSeeds}
                  className="w-24"
                />
                <span className="text-sm text-muted-foreground">watches</span>
              </div>
              <div {...settingContainer("space-y-2 pt-2")}>
                <TitleLine modified={mRecentCount} name={RECENT_COUNT_LABEL}>
                  <Label htmlFor="recent-count">
                    {RECENT_COUNT_LABEL}
                  </Label>
                </TitleLine>
                {/* No "cached for 7 days" here any more: the AI web search card above owns the
                    cost story and already says it, in more detail. */}
                <p className="text-sm text-muted-foreground">
                  How many of those AI web search looks up with Exa, SearXNG or
                  Keenable, newest first. A number above &ldquo;
                  {MAX_SEEDS_LABEL}&rdquo; changes nothing. Your AI provider&rsquo;s own search
                  doesn&rsquo;t use this number: there, choose which rows use AI web search,
                  the model or the schedule instead.
                </p>
                <div className="flex items-center gap-2">
                  <NumberInput
                    id="recent-count"
                    min={MIN_RECENT_COUNT}
                    max={MAX_RECENT_COUNT}
                    value={recentCount}
                    onCommit={setRecentCount}
                    className="w-24"
                  />
                  <span className="text-sm text-muted-foreground">watches</span>
                </div>
              </div>
              <div id="history-mix" {...settingContainer("space-y-2 pt-2")}>
                <TitleLine modified={mHistoryMix} name={HISTORY_MIX_LABEL}>
                  <p className="text-sm font-medium">
                    {HISTORY_MIX_LABEL}
                  </p>
                </TitleLine>
                <p className="text-sm text-muted-foreground">{HISTORY_MIX_HELP}</p>
                <HistoryMixField
                  label=""
                  value={{ favourites: favouriteCount, older: olderCount }}
                  onChange={(mix) => {
                    if (!mix) return;
                    setFavouriteCount(mix.favourites);
                    setOlderCount(mix.older);
                  }}
                  modeLine={mixModeLine(settings)}
                />
              </div>
              <div {...settingContainer("space-y-1.5 pt-2")}>
                <TitleLine modified={mLookback} name="Older watches from">
                  <Label htmlFor="older-lookback">
                    Older watches from
                  </Label>
                </TitleLine>
                <p className="text-sm text-muted-foreground">
                  Narrow it if older history no longer reflects someone. Favourites
                  always count.
                </p>
                <Select
                  id="older-lookback"
                  value={olderLookback}
                  onChange={(e) => setOlderLookback(Number(e.target.value))}
                  className="max-w-md"
                >
                  {[0, 5, 3, 1].map((years) => (
                    <option key={years} value={years}>
                      {LOOKBACK_LABELS[years]}
                    </option>
                  ))}
                </Select>
              </div>
            </div>
            {/* The switch and the line it draws stay in one block: "respect ratings" says nothing
                about WHICH ratings, and a threshold with no switch above it can't be turned off. */}
            <div {...settingContainer("space-y-2 border-t pt-4")}>
              <div className="flex items-start justify-between gap-4">
                <div className="space-y-0.5">
                  <TitleLine modified={mRatings} name="Respect Plex ratings">
                    <Label htmlFor="use-plex-ratings">
                      Respect Plex ratings
                    </Label>
                  </TitleLine>
                  {/* Every other setting in this card advertises "any row can choose its own", so
                      staying silent about scope reads as "presumably also per row". Say it: a
                      rating is a fact about a PERSON, and "respect what they disliked on the movies
                      row but ignore it on the TV row" is not a preference anyone holds. */}
                  <p className="text-sm text-muted-foreground">
                    A title someone rates low in Plex is no longer used to find
                    similar ones for them. Applies server-wide; shared rows
                    ignore ratings.
                  </p>
                </div>
                <Switch
                  id="use-plex-ratings"
                  checked={usePlexRatings}
                  onCheckedChange={setUsePlexRatings}
                  aria-label="Respect Plex ratings"
                />
              </div>
              {usePlexRatings && (
                <div {...settingContainer("space-y-2 pt-2")}>
                  <TitleLine modified={mDislike} name="Treat as didn’t like it">
                    <Label htmlFor="dislike-threshold">
                      Treat as &ldquo;didn&rsquo;t like it&rdquo;
                    </Label>
                  </TitleLine>
                  <p className="text-sm text-muted-foreground">
                    At or below this rating, a title stops shaping their picks.
                    A thumbs-down in Plex counts as 1 star.
                  </p>
                  <div className="flex items-center gap-2">
                    <NumberInput
                      id="dislike-threshold"

                      min={0.5}
                      max={3}
                      step={0.5}
                      // Stored on Plex's 0..10 scale, shown as stars — the scale people actually see
                      // in Plex. Halving/doubling here rather than storing stars keeps the setting in
                      // the same units as the raw `userRating` every comparison uses.
                      value={dislikeThreshold / 2}
                      onCommit={(value) => setDislikeThreshold(value * 2)}
                  className="w-24"
                    />
                    <span className="text-sm text-muted-foreground">
                      {dislikeThreshold === 2 ? "star" : "stars"} and below
                    </span>
                  </div>
                </div>
              )}
            </div>
            {/* Threshold and consequence together: the number is meaningless without knowing what
                happens below it, and the choice is meaningless without knowing where the line is. */}
            <div {...settingContainer("space-y-2 border-t pt-4")}>
              <TitleLine modified={mMinHistory} name="Enough watch history">
                <Label htmlFor="min-history">
                  Enough watch history
                </Label>
              </TitleLine>
              <p className="text-sm text-muted-foreground">
                How many titles someone needs to have watched before Shortlist
                recommends from <strong>their</strong> taste. Below it they get
                the choice below.
              </p>
              <div className="flex items-center gap-2">
                <NumberInput
                  id="min-history"

                  min={MIN_MIN_HISTORY}
                  max={MAX_MIN_HISTORY}
                  value={minHistory}
                  onCommit={setMinHistory}
                  className="w-24"
                />
                <span className="text-sm text-muted-foreground">
                  watched titles
                </span>
              </div>
            </div>
            <div {...settingContainer("space-y-2 border-t pt-4")}>
              <TitleLine modified={mColdStart} name="Fallback for new people">
                <Label htmlFor="cold-start">
                  Fallback for new people
                </Label>
              </TitleLine>
              <p className="text-sm text-muted-foreground">
                What someone new gets instead. Skip suits a row named after one title (
                <span className="font-mono">{"{top_seed}"}</span>), which has no
                watch to name itself after.
              </p>
              <Select
                id="cold-start"
                value={coldStart}
                onChange={(e) => setColdStart(asColdStart(e.target.value))}
                className="max-w-md"
              >
                {COLD_STARTS.map((choice) => (
                  <option key={choice} value={choice}>
                    {COLD_START_LABELS[choice]}
                  </option>
                ))}
              </Select>
              <p className="text-sm text-muted-foreground">
                {COLD_START_HINTS[coldStart]}
              </p>
            </div>
            <div {...settingContainer("space-y-1.5 border-t pt-4")}>
              <TitleLine modified={mRatingSource} name="Rate titles using">
                <Label htmlFor="rating-source">
                  Rate titles using
                </Label>
              </TitleLine>
              <p className="text-sm text-muted-foreground">
                Which score a row set to <strong>Highest rated</strong> sorts
                on. Anything but TMDB needs an MDBList key in{" "}
                <Link
                  to="/settings/connections#connection-mdblist"
                  className="font-medium underline"
                >
                  Connections
                </Link>
                , and falls back to TMDB without one.
              </p>
              <Select
                id="rating-source"
                value={ratingSource}
                onChange={(e) =>
                  setRatingSource(asRatingSource(e.target.value))
                }
                className="w-56"
              >
                {RATING_SOURCES.map((source) => (
                  <option key={source} value={source}>
                    {RATING_LABELS[source]}
                  </option>
                ))}
              </Select>
            </div>
          </SettingDisclosure>
        </SettingsPanel>
      </SettingsSection>
    </>
  );
}

const AI_INSTRUCTIONS_MAX = 2000;

/** The server-wide AI web search instructions (#138): Shortlist's built-in wording until the owner writes their own. */
function AiInstructionsDefault({
  value,
  onChange,
  webSearchOn,
  builtin,
}: {
  value: string;
  onChange: (next: string) => void;
  webSearchOn: boolean;
  /** The built-in prompt preview, which only loads while web search is on. */
  builtin: UseQueryResult<WebPromptPreview>;
}) {
  // Editing starts with "Write your own" (or a saved text) and ends only with Reset, so clearing the
  // box mid-edit keeps the textarea, and its focus, rather than swapping it for the built-in block.
  const [editing, setEditing] = useState(() => value.trim() !== "");
  // A text written elsewhere (another tab, an assistant) arrives while the built-in block is showing.
  if (!editing && value.trim() !== "") setEditing(true);
  // The server reads blank text as "use the built-in wording", so that is what an empty box shows.
  const builtinText = builtin.data?.builtin_guidance ?? "";
  const builtinTemplate = builtin.data?.builtin_template ?? "";

  return (
    <div className="space-y-2 border-t pt-4">
      {editing ? (
        <Label htmlFor="ai-instructions">AI instructions</Label>
      ) : (
        <p id="ai-instructions-label" className="text-sm font-medium leading-none">AI instructions</p>
      )}
      <p className="text-sm text-muted-foreground">
        What the AI looks for, on every row that doesn&rsquo;t have its own. A row can add to these or replace them in its editor, under What goes in.
      </p>
      {editing ? (
        <>
          <Textarea
            id="ai-instructions"
            rows={6}
            value={value}
            maxLength={AI_INSTRUCTIONS_MAX}
            onChange={(event) => onChange(event.target.value)}
          />
          <p className="text-sm text-muted-foreground">You can use {"{count}"}, {"{year}"} and {"{last_year}"}.</p>
          <Button type="button" variant="ghost" size="sm" onClick={() => {
            setEditing(false);
            onChange("");
          }}>
            Reset to Shortlist&apos;s default
          </Button>
          <div className="space-y-1 rounded-md border border-dashed p-3">
            <p className="text-sm font-medium">Shortlist always adds these</p>
            <p className="text-sm text-muted-foreground">
              Today&apos;s year, an instruction to search the web, the title and release year
              of every pick, a rule to pick only titles already out, and the reply format.
            </p>
          </div>
          <p className="text-sm text-muted-foreground">
            A change here rebuilds every row that uses AI web search, on that row&rsquo;s next run.
          </p>
        </>
      ) : !webSearchOn ? (
        // The built-in wording comes from the server, which is only asked while web search is on.
        <p className="text-sm text-muted-foreground">Turn on AI web search to set these.</p>
      ) : (
        <>
          {builtin.isError ? (
            <div role="alert" className="flex flex-wrap items-center gap-3">
              <p className="text-sm text-destructive-text">Couldn&apos;t load Shortlist&apos;s default instructions.</p>
              <Button type="button" variant="outline" size="sm" onClick={() => void builtin.refetch()}>
                Try again
              </Button>
            </div>
          ) : builtin.isPending ? (
            <Skeleton className="h-16 w-full" />
          ) : (
            <pre aria-labelledby="ai-instructions-label" className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md border bg-muted/30 p-3 font-mono text-xs">
              {builtinText}
            </pre>
          )}
          <Button type="button" variant="outline" size="sm" disabled={!builtinTemplate} onClick={() => {
              setEditing(true);
              onChange(builtinTemplate);
            }}>
            Write your own
          </Button>
        </>
      )}
    </div>
  );
}

import type { ReactNode } from "react";
import { useId } from "react";

import {
  RECENT_COUNT_LABEL,
  RecentCountField,
} from "@/components/fields/recent-count-field";
import { HistoryMixField, HISTORY_MIX_HELP, HISTORY_MIX_LABEL } from "@/components/fields/history-mix-field";
import { InheritableField } from "@/components/rows/fields/inheritable-field";
import { RowAiInstructionsField } from "@/components/rows/ai/row-ai-instructions-field";
import { RowLimitsFields } from "@/components/rows/fields/row-limits-fields";
import { RowMaxSeedsSetting } from "@/components/rows/fields/row-max-seeds-setting";
import { RowSourcesField } from "@/components/rows/fields/row-sources-field";
import { RecencySlider } from "@/components/settings/recency-slider";
import { WatchedSlider } from "@/components/settings/watched-slider";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { mixModeLine } from "@/lib/rows/history-mix";
import {
  historyMixGlobal,
  historyMixSeed,
  recencyGlobal,
  recencySeed,
  recentCountGlobal,
  recentCountSeed,
  watchedPctGlobal,
  watchedPctSeed,
} from "@/lib/rows/row-globals";
import type { RowFill, RowSettingKey } from "@/lib/rows/row-kinds";
import {
  aiInstructionsInert,
  sourceName,
  webSearchProvider, effectiveSources } from "@/lib/rows/sources";
import type { CollectionInput, Settings } from "@/lib/types";

/**
 * The part of "What goes in it" that depends on the row's kind: where picks come from and which
 * titles may be in it. Each setting renders only when the kind shows it (`visibleSettings`); a
 * control the engine ignores promises a behaviour.
 *
 * A Watch it again row groups its own under "When their finished titles run out": they only decide
 * the new picks that fill the row once the rewatches are used up.
 */
export function RowContentsFields({
  input,
  set,
  shown,
  settings,
  fill,
  takeTurns = null,
  limitsNote = null,
  rules = false,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  shown: ReadonlySet<RowSettingKey>;
  settings: Settings | undefined;
  fill: RowFill;
  /** Watch it again's "Take turns": the engine rotates the fill-up's seed list, so it sits here. */
  takeTurns?: ReactNode;
  /** When the limits take effect, where that is not the next run. */
  limitsNote?: string | null;
  /** An agent row's "Rules for every list": what is refused comes first, then what is only a preference. */
  rules?: boolean;
}) {
  const fillUpId = useId();
  const isSeasonal = input.seasons.length > 0;

  const sources = shown.has("candidate_sources") && (
    <div data-setting="candidate_sources" className="space-y-2">
      <RowSourcesField
        value={input.candidate_sources}
        onChange={(candidate_sources) => set({ candidate_sources })}
      />
      {/* The engine drops it on a seasonal row (`effective_row_sources`): its searches are per
          watched title, not seasonal, so nearly all it found would be filtered out. */}
      {isSeasonal && (
        <p className="text-sm text-muted-foreground">
          AI web search is off on a seasonal row, and so is the AI names similar titles source. The season’s own titles are added.
        </p>
      )}
    </div>
  );

  const recentCount = shown.has("recent_count") && (
    <InheritableField
      setting="recent_count"
      label={RECENT_COUNT_LABEL}
      description="How many of their most recent watches AI web search looks up with Exa, SearXNG or Keenable. More means more searches. Your AI provider's own search doesn't use this number."
      inheriting={input.recent_count === null}
      globalValue={recentCountGlobal(settings)}
      onToggle={(on) =>
        set({ recent_count: on ? null : recentCountSeed(settings) })
      }
    >
      <RecentCountField
        label=""
        value={input.recent_count ?? 0}
        onChange={(next) => set({ recent_count: next })}
      />
    </InheritableField>
  );

  const inheritingMix = input.favourite_count === null && input.older_count === null;
  const historyMix = shown.has("history_mix") && (
    <InheritableField
      setting="history_mix"
      label={HISTORY_MIX_LABEL}
      description={HISTORY_MIX_HELP}
      inheriting={inheritingMix}
      globalValue={historyMixGlobal(settings)}
      onToggle={(on) => {
        const seed = historyMixSeed(settings);
        set(
          on
            ? { favourite_count: null, older_count: null }
            : { favourite_count: seed.favourites, older_count: seed.older },
        );
      }}
    >
      <HistoryMixField
        label=""
        value={{ favourites: input.favourite_count ?? 0, older: input.older_count ?? 0 }}
        onChange={(mix) => mix && set({ favourite_count: mix.favourites, older_count: mix.older })}
        modeLine={mixModeLine(settings)}
      />
    </InheritableField>
  );

  // Same test as the server's preview (`api/ai.py`). While settings load neither is known, so nothing
  // is claimed.
  const aiInstructions = shown.has("ai_instructions") && (
    <div data-setting="ai_instructions">
      <RowAiInstructionsField
        value={input.ai_instructions}
        onChange={(ai_instructions) => set({ ai_instructions })}
        otherSources={effectiveSources(input.candidate_sources, settings)
          .filter((source) => source !== "llm_web")
          .map(sourceName)}
        backend={settings ? webSearchProvider(settings) : "native"}
        inert={settings === undefined ? null : aiInstructionsInert(settings)}
        recency={input.recency}
        history={{
          favourite_count: input.favourite_count,
          older_count: input.older_count,
          max_seeds: input.max_seeds,
        }}
      />
    </div>
  );

  // Anything that can hold shows, which is what the API accepts — it refuses this only on a
  // movies-only row, where `visibleSettings` leaves it out.
  const unstarted = shown.has("unstarted_only") && (
    <div
      data-setting="unstarted_only"
      className="flex items-start justify-between gap-4 border-t pt-4"
    >
      <div className="space-y-1">
        <Label htmlFor="row-unstarted">
          Only series they haven&rsquo;t started
        </Label>
        <p className="text-sm text-muted-foreground">
          Drops any show they&rsquo;ve watched even one episode of. Only matters
          if already-watched titles are allowed above.
        </p>
      </div>
      <Switch
        id="row-unstarted"
        aria-label="Only series they have not started"
        checked={input.unstarted_only}
        onCheckedChange={(unstarted_only) => set({ unstarted_only })}
      />
    </div>
  );

  const watched = shown.has("watched_pct") && (
    <InheritableField
      setting="watched_pct"
      label="Already-watched titles"
      labelFor="row-watched-pct"
      description="At 0, every title is new to them."
      inheriting={input.watched_pct === null}
      globalValue={watchedPctGlobal(settings)}
      onToggle={(on) =>
        set({ watched_pct: on ? null : watchedPctSeed(settings) })
      }
      after={unstarted}
    >
      <WatchedSlider
        id="row-watched-pct"
        value={Math.round((input.watched_pct ?? 0) * 100)}
        onChange={(pct) => set({ watched_pct: pct / 100 })}
      />
    </InheritableField>
  );

  // Every row that searches, including one that follows a watch: which titles win is a free choice
  // there even though its cadence is forced. A shared row has no scored pool for it to act on.
  const recency = shown.has("recency") && (
    <InheritableField
      setting="recency"
      label="Recent releases"
      labelFor="row-recency"
      description="Higher favours newer releases. No titles are excluded."
      inheriting={input.recency === null}
      globalValue={recencyGlobal(settings)}
      onToggle={(on) => set({ recency: on ? null : recencySeed(settings) })}
    >
      <RecencySlider
        id="row-recency"
        value={Math.round((input.recency ?? 0) * 100)}
        onChange={(pct) => set({ recency: pct / 100 })}
      />
    </InheritableField>
  );

  if (fill === "popular") {
    // A shared row IS the count: the titles the most people on this server have watched, most
    // watched first. There is no search to configure, so there is nothing else to show here.
    return (
      <p className="text-sm text-muted-foreground">
        A shared row shows your server’s most-watched titles. Set how many
        people must have watched one under &ldquo;What counts as popular&rdquo;.
      </p>
    );
  }

  if (fill === "again") {
    return (
      <section aria-labelledby={fillUpId} className="space-y-4 border-t pt-4">
        <div className="space-y-1">
          <h3 id={fillUpId} className="text-sm font-semibold">
            When their finished titles run out
          </h3>
        </div>
        {shown.has("max_seeds") && (
          <RowMaxSeedsSetting input={input} set={set} settings={settings} />
        )}
        {takeTurns}
        {sources}
        {recentCount}
        {historyMix}
        {aiInstructions}
        {recency}
        {shown.has("limits") && <RowLimitsFields input={input} set={set} note={limitsNote} />}
      </section>
    );
  }

  const limits = shown.has("limits") && <RowLimitsFields input={input} set={set} note={limitsNote} />;
  if (rules) {
    return (
      <>
        {limits}
        {watched}
        <div className="space-y-2 border-t pt-4 [&>[data-setting]]:border-t-0 [&>[data-setting]]:py-0">
          <h3 className="text-sm font-semibold">A preference</h3>
          <p className="text-sm text-muted-foreground">Your request wins if it says otherwise.</p>
          {recency}
        </div>
      </>
    );
  }

  return (
    <>
      {sources}
      {recentCount}
      {historyMix}
      {aiInstructions}
      {watched}
      {/* Defensive: every kind that shows this also shows the cap it sits under. */}
      {!shown.has("watched_pct") && unstarted}
      {recency}
      {limits}
    </>
  );
}

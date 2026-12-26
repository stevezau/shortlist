import { useId, type ReactNode } from "react";
import { Link } from "react-router";

import { NumberInput } from "@/components/fields/number-input";
import { Segmented } from "@/components/fields/segmented";
import { AgentIdeas } from "@/components/rows/agent/agent-ideas";
import { AgentInstructions } from "@/components/rows/agent/agent-instructions";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { people, settingString } from "@/lib/format";
import { SETTINGS_LINK } from "@/components/requests/request-parts";
import {
  AGENT_HISTORY,
  AGENT_PROMPT_MAX,
  AGENT_PROMPT_MIN,
  AGENT_SEARCHES,
  AGENT_STEPS,
  AGENT_TOKENS,
  monthlyTokens,
  toolAvailable,
  useAgentRuns,
  type AgentTool,
} from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import { webSearchProvider } from "@/lib/rows/sources";
import type { AgentStatus, Collection, CollectionInput, Settings } from "@/lib/types";

const NEW_LIST_DAYS = [
  { days: 1, label: "Every day" },
  { days: 3, label: "Every 3 days" },
  { days: 7, label: "Every week" },
];
const DEFAULT_DAYS = 7;
const LINK = "underline underline-offset-2 hover:text-foreground";
const SEARCH_NAMES: Record<string, string> = { exa: "Exa", searxng: "SearXNG", keenable: "Keenable" };

/** One thing the agent can look at: what it is, and its switch or "Always on". */
function Source({
  id,
  name,
  hint,
  children,
  below,
}: {
  id: string;
  name: string;
  hint: ReactNode;
  children: ReactNode;
  /** A choice that belongs to this source, under its name. */
  below?: ReactNode;
}) {
  return (
    <li className="space-y-2 py-3">
      <div className="flex items-center justify-between gap-4">
        <span className="min-w-0 space-y-0.5">
          <span id={`${id}-name`} className="block text-sm font-medium">
            {name}
          </span>
          <span id={`${id}-hint`} className="block text-sm text-muted-foreground">
            {hint}
          </span>
        </span>
        {children}
      </div>
      {below}
    </li>
  );
}

/** What an AI agent row is asked to do, who for, how often, and what it may use. Saved with the row. */
export function AgentSettings({
  input,
  set,
  collection,
  status,
  settings,
  reach,
  onScope,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  status: AgentStatus;
  settings: Settings | undefined;
  /** How many people the row is for, so a list each can say how many that is. */
  reach: number;
  onScope: (scope: CollectionInput["agent_scope"]) => void;
}) {
  const id = useId();
  const tools = input.agent_tools;
  const toggle = (tool: AgentTool, on: boolean) =>
    set({ agent_tools: on ? [...tools, tool] : tools.filter((one) => one !== tool) });
  const days = input.theme_days ?? DEFAULT_DAYS;
  const dayOptions = NEW_LIST_DAYS.some((one) => one.days === days)
    ? NEW_LIST_DAYS
    : [...NEW_LIST_DAYS, { days, label: `Every ${days} days` }];
  const backend = settings ? (SEARCH_NAMES[webSearchProvider(settings)] ?? "") : "";
  const short = input.agent_prompt.trim().length < AGENT_PROMPT_MIN;
  const searxng = settings ? settingString(settings, "searxng.url") : "";
  const perPerson = input.agent_scope === "person";
  const history = AGENT_HISTORY.includes(input.agent_history)
    ? AGENT_HISTORY
    : [...AGENT_HISTORY, input.agent_history].sort((a, b) => a - b);
  // A row whose scope was just switched has lists of the other kind, which say nothing about the new one.
  const saved = collection !== null && collection.agent_scope === input.agent_scope ? collection.id : null;
  const lastList = useAgentRuns(saved).data?.runs.find((run) => run.status === "ok");

  const toolSwitch = (tool: AgentTool, label: string) => (
    <Switch
      aria-label={label}
      aria-describedby={`${id}-${tool}-hint`}
      checked={tools.includes(tool)}
      // One that is on can always be switched off.
      disabled={!toolAvailable(tool, status) && !tools.includes(tool)}
      onCheckedChange={(on) => toggle(tool, on)}
    />
  );

  const needsTmdbKey = (
    <>
      Needs a TMDB key in{" "}
      <Link to={CONNECTIONS_SETTINGS} className={LINK}>
        Settings
      </Link>
      .
    </>
  );

  return (
    <div data-setting="agent" className="space-y-6">
      <div className="space-y-2">
        <Label htmlFor={`${id}-prompt`}>What should this row do?</Label>
        <Textarea
          id={`${id}-prompt`}
          rows={4}
          maxLength={AGENT_PROMPT_MAX}
          value={input.agent_prompt}
          aria-describedby={short ? `${id}-short` : undefined}
          onChange={(event) => set({ agent_prompt: event.target.value })}
        />
        {short && (
          <p id={`${id}-short`} className="text-sm text-warning">
            Say what the row should do, in at least {AGENT_PROMPT_MIN} characters.
          </p>
        )}
        <AgentIdeas input={input} set={set} collection={collection} status={status} />
      </div>

      <div className="space-y-2">
        <Segmented
          legend="Who it is for"
          value={input.agent_scope}
          onChange={onScope}
          options={[
            { value: "everyone", label: "Same list for everyone" },
            { value: "person", label: "A list for each person" },
          ]}
        />
        <p className="text-sm text-muted-foreground">
          {input.agent_scope === "person"
            ? `The AI makes one list per person: ${people(reach)} now.`
            : `The AI makes one list. A list for each person would be one each for ${people(reach)}.`}
        </p>
      </div>

      <Segmented
        legend="New list"
        value={String(days)}
        onChange={(value) => set({ theme_days: Number(value) })}
        options={dayOptions.map((one) => ({ value: String(one.days), label: one.label }))}
      />

      <div>
        <h3 className="text-base font-semibold">What it can look at</h3>
        <ul className="divide-y">
          <Source id={`${id}-library`} name="Your library" hint="Only titles on your server can go in the row.">
            <span className="shrink-0 text-sm text-muted-foreground">Always on</span>
          </Source>
          {perPerson && (
            <Source
              id={`${id}-watched`}
              name="What they watched"
              hint="Titles, dates, how much they watched and their ratings go to your AI provider without their name."
              below={
                <Segmented
                  legend="Newest"
                  value={String(input.agent_history)}
                  onChange={(value) => set({ agent_history: Number(value) })}
                  options={history.map((count) => ({ value: String(count), label: `${count} titles` }))}
                />
              }
            >
              <span className="shrink-0 text-sm text-muted-foreground">Always on</span>
            </Source>
          )}
          {perPerson && (
            <Source
              id={`${id}-watchlist`}
              name="Their Watchlist"
              hint="Titles on your server that they saved to their Plex Watchlist."
            >
              {toolSwitch("watchlist", "Their Watchlist")}
            </Source>
          )}
          <Source
            id={`${id}-similar`}
            name="Similar titles"
            hint={status.trending_available ? "Titles on your server like one it names." : needsTmdbKey}
          >
            {toolSwitch("similar", "Similar titles")}
          </Source>
          <Source
            id={`${id}-popular`}
            name="What people here watch"
            hint="What two or more people here watched in the last 30 days. Nobody is named."
          >
            {toolSwitch("popular", "What people here watch")}
          </Source>
          <Source
            id={`${id}-trending`}
            name="Trending charts"
            hint={status.trending_available ? "What is popular on TMDB today and this week." : needsTmdbKey}
          >
            {toolSwitch("trending", "Trending charts")}
          </Source>
          <Source
            id={`${id}-web`}
            name="Web search"
            hint={
              status.web_search_available ? (
                `Uses your ${backend || (searxng ? "SearXNG" : "web")} search from Settings.${
                  perPerson ? " A search can name titles they watched, never the person." : ""
                }`
              ) : (
                <>
                  Needs a search provider.{" "}
                  <Link to={CONNECTIONS_SETTINGS} className={LINK}>
                    Set one up in Settings
                  </Link>
                  .
                </>
              )
            }
            below={
              tools.includes("web") && (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span aria-hidden="true">Up to</span>
                  <NumberInput
                    aria-label="Searches a list, at most"
                    value={input.agent_max_searches}
                    min={AGENT_SEARCHES.min}
                    max={AGENT_SEARCHES.max}
                    onCommit={(agent_max_searches) => set({ agent_max_searches })}
                    className="w-20"
                  />
                  <span aria-hidden="true">searches a list</span>
                </div>
              )
            }
          >
            {toolSwitch("web", "Web search")}
          </Source>
        </ul>
      </div>

      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <Label htmlFor={`${id}-missing`}>Also ask for titles you don’t have</Label>
          <p id={`${id}-missing-hint`} className="text-sm text-muted-foreground">
            Up to 10 a list. They wait on the Requests page.
          </p>
          {!status.requests_on && (
            <Link to={SETTINGS_LINK} className={`block text-sm ${LINK}`}>
              Turn on Find missing titles
            </Link>
          )}
        </div>
        <Switch
          id={`${id}-missing`}
          aria-describedby={`${id}-missing-hint`}
          checked={input.agent_ask_missing}
          disabled={!status.requests_on && !input.agent_ask_missing}
          onCheckedChange={(agent_ask_missing) => set({ agent_ask_missing })}
        />
      </div>

      <fieldset className="space-y-3">
        <legend className="text-base font-semibold">Limits</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <div className="space-y-2">
            <Label htmlFor={`${id}-steps`}>Stop after</Label>
            <div className="flex items-center gap-2 text-sm">
              <NumberInput
                id={`${id}-steps`}
                aria-describedby={`${id}-steps-unit ${id}-steps-hint`}
                value={input.agent_max_steps}
                min={AGENT_STEPS.min}
                max={AGENT_STEPS.max}
                onCommit={(agent_max_steps) => set({ agent_max_steps })}
                className="w-24"
              />
              <span id={`${id}-steps-unit`}>replies</span>
            </div>
          </div>
          <div className="space-y-2">
            <Label htmlFor={`${id}-tokens`}>Use at most</Label>
            <div className="flex items-center gap-2 text-sm">
              <NumberInput
                id={`${id}-tokens`}
                aria-describedby={`${id}-tokens-unit`}
                value={input.agent_max_tokens}
                min={AGENT_TOKENS.min}
                max={AGENT_TOKENS.max}
                onCommit={(agent_max_tokens) => set({ agent_max_tokens })}
                className="w-32"
              />
              <span id={`${id}-tokens-unit`}>tokens a list</span>
            </div>
          </div>
        </div>
        <p id={`${id}-steps-hint`} className="text-sm text-muted-foreground">
          One reply can hold several look-ups.
        </p>
        {lastList && (
          <p className="text-sm text-muted-foreground">
            The last list used {lastList.tokens.toLocaleString()} tokens. That is about{" "}
            {monthlyTokens(lastList.tokens, days, perPerson ? reach : 1).toLocaleString()} a month.
          </p>
        )}
      </fieldset>

      <AgentInstructions input={input} />
    </div>
  );
}

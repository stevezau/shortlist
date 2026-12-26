import { useId, type ReactNode } from "react";
import { Link } from "react-router";

import { NumberInput } from "@/components/fields/number-input";
import { Segmented } from "@/components/fields/segmented";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { people, settingString } from "@/lib/format";
import { AGENT_EXAMPLES, AGENT_PROMPT_MAX, AGENT_PROMPT_MIN, AGENT_STEPS, AGENT_TOKENS } from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import { webSearchProvider } from "@/lib/rows/sources";
import type { AgentStatus, CollectionInput, Settings } from "@/lib/types";

const NEW_LIST_DAYS = [
  { days: 1, label: "Every day" },
  { days: 3, label: "Every 3 days" },
  { days: 7, label: "Every week" },
];
const DEFAULT_DAYS = 7;
const SEARCH_NAMES: Record<string, string> = { exa: "Exa", searxng: "SearXNG", keenable: "Keenable" };

/** One thing the agent can look at: what it is, and its switch or "Always on". */
function Source({
  id,
  name,
  hint,
  children,
}: {
  id: string;
  name: string;
  hint: ReactNode;
  children: ReactNode;
}) {
  return (
    <li className="flex items-center justify-between gap-4 py-3">
      <span className="min-w-0 space-y-0.5">
        <span id={`${id}-name`} className="block text-sm font-medium">
          {name}
        </span>
        <span id={`${id}-hint`} className="block text-sm text-muted-foreground">
          {hint}
        </span>
      </span>
      {children}
    </li>
  );
}

/** What an AI agent row is asked to do, who for, how often, and what it may use. Saved with the row. */
export function AgentSettings({
  input,
  set,
  status,
  settings,
  reach,
  onScope,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  status: AgentStatus;
  settings: Settings | undefined;
  /** How many people the row is for, so a list each can say how many AI jobs that is. */
  reach: number;
  onScope: (scope: CollectionInput["agent_scope"]) => void;
}) {
  const id = useId();
  const tools = input.agent_tools;
  const toggle = (tool: "trending" | "web", on: boolean) =>
    set({ agent_tools: on ? [...tools, tool] : tools.filter((one) => one !== tool) });
  const days = input.theme_days ?? DEFAULT_DAYS;
  const dayOptions = NEW_LIST_DAYS.some((one) => one.days === days)
    ? NEW_LIST_DAYS
    : [...NEW_LIST_DAYS, { days, label: `Every ${days} days` }];
  const backend = settings ? (SEARCH_NAMES[webSearchProvider(settings)] ?? "") : "";
  const short = input.agent_prompt.trim().length < AGENT_PROMPT_MIN;
  const searxng = settings ? settingString(settings, "searxng.url") : "";

  const toolSwitch = (tool: "trending" | "web", available: boolean, label: string) => (
    <Switch
      aria-label={label}
      aria-describedby={`${id}-${tool}-hint`}
      checked={tools.includes(tool)}
      // One that is on can always be switched off.
      disabled={!available && !tools.includes(tool)}
      onCheckedChange={(on) => toggle(tool, on)}
    />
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
        <ul aria-label="Examples" className="flex flex-col items-start gap-1.5">
          {AGENT_EXAMPLES.map((example) => (
            <li key={example}>
              <button
                type="button"
                onClick={() => set({ agent_prompt: example })}
                className="rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-left text-xs text-muted-foreground hover:bg-raised hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {example}
              </button>
            </li>
          ))}
        </ul>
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
            ? `A list for each person is one AI job per person: ${people(reach)} now.`
            : `One AI job a refresh. A list for each person would be ${people(reach)}, one job each.`}
        </p>
      </div>

      <Segmented
        legend="New list"
        value={String(days)}
        onChange={(value) => set({ theme_days: Number(value) })}
        options={dayOptions.map((one) => ({ value: String(one.days), label: one.label }))}
      />

      <div>
        <h3 className="text-base font-semibold">What the agent can look at</h3>
        <ul className="divide-y">
          <Source id={`${id}-library`} name="Your library" hint="Only titles on your server can go in the row.">
            <span className="shrink-0 text-sm text-muted-foreground">Always on</span>
          </Source>
          {input.agent_scope === "person" && (
            <Source
              id={`${id}-watched`}
              name="What they watched"
              hint="Their recent titles go to your AI provider without their name."
            >
              <span className="shrink-0 text-sm text-muted-foreground">Always on</span>
            </Source>
          )}
          <Source
            id={`${id}-trending`}
            name="Trending charts"
            hint={
              status.trending_available ? (
                "What is popular on TMDB today and this week."
              ) : (
                <>
                  Needs a TMDB key in{" "}
                  <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
                    Settings
                  </Link>
                  .
                </>
              )
            }
          >
            {toolSwitch("trending", status.trending_available, "Trending charts")}
          </Source>
          <Source
            id={`${id}-web`}
            name="Web search"
            hint={
              status.web_search_available ? (
                `Uses your ${backend || (searxng ? "SearXNG" : "web")} search from Settings.${
                  input.agent_scope === "person" ? " A search can name titles they watched, never the person." : ""
                }`
              ) : (
                <>
                  Needs a search provider.{" "}
                  <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
                    Set one up in Settings
                  </Link>
                  .
                </>
              )
            }
          >
            {toolSwitch("web", status.web_search_available, "Web search")}
          </Source>
        </ul>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-base font-semibold">Limits</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <div className="space-y-2">
            <Label htmlFor={`${id}-steps`}>Stop after</Label>
            <div className="flex items-center gap-2 text-sm">
              <NumberInput
                id={`${id}-steps`}
                aria-describedby={`${id}-steps-unit`}
                value={input.agent_max_steps}
                min={AGENT_STEPS.min}
                max={AGENT_STEPS.max}
                onCommit={(agent_max_steps) => set({ agent_max_steps })}
                className="w-24"
              />
              <span id={`${id}-steps-unit`}>look-ups</span>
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
      </fieldset>
    </div>
  );
}

import { Fragment, useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { Segmented } from "@/components/fields/segmented";
import { AgentExamples } from "@/components/rows/agent/agent-examples";
import { PlanScheduleNote } from "@/components/rows/agent/plan-schedule-note";
import { AudiencePicker } from "@/components/rows/fields/audience-picker";
import { PeopleBrowser } from "@/components/rows/people-browser";
import { AiNameChoice } from "@/components/rows/ai/ai-name-choice";
import { RowName } from "@/components/rows/row-name";
import { RowPlexCard } from "@/components/rows/row-plex-card";
import { RowTrailerNote } from "@/components/rows/editor/row-trailer-note";
import { reachedUsers } from "@/components/rows/row-facts";
import { TemplateVarsHint } from "@/components/rows/template-vars-hint";
import { NumberInput } from "@/components/fields/number-input";
import { Textarea } from "@/components/ui/textarea";
import { UserAvatar } from "@/components/user-avatar";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { blankInput, OVER_TIME_DEFAULTS } from "@/lib/rows/collections";
import { rowLanguage } from "@/lib/rows/row-language";
import { ROW_NAME_MAX } from "@/lib/constants";
import { describeCron } from "@/lib/cron";
import { joinList, people, sampleLibraryName } from "@/lib/format";
import { isAiNamed, LIBRARY_NAME, USER } from "@/lib/placeholders";
import {
  useRequestRowSources,
  useSaveCollection,
  useSettings,
  useUsers,
} from "@/lib/queries";
import {
  CONNECTIONS_SETTINGS,
  NO_REQUEST_SOURCE,
  noRequestSource,
} from "@/lib/rows/row-kinds";
import {
  ALL_TEMPLATES,
  findRowTemplate,
  inLanguage,
  FINISHED_TEMPLATE_GROUP,
  AI_TEMPLATE_GROUP,
  ROW_TEMPLATE_GROUPS,
  TRAILERS_TEMPLATE_GROUP,
  ROW_TEMPLATES,
  type RowTemplate,
} from "@/lib/rows/row-templates";
import { scrollBehavior } from "@/lib/scroll-behavior";
import { selectedClass } from "@/lib/selected";
import type { NewRowAnswers } from "@/components/rows/editor/row-editor";
import type { CollectionInput, User } from "@/lib/types";
import { cn } from "@/lib/utils";
import { personName } from "@/lib/people/user-names";
import { coarseHitArea } from "@/lib/hit-area";
import {
  AGENT_DAYS,
  AGENT_DEFAULT_DAYS,
  agentExamplePatch,
  aiAccess,
  exampleLine,
  isOwnWords,
  offeredExamples,
  useAgentStatus,
  type AgentExample,
} from "@/lib/rows/agent";
import { MAX_BRIEF } from "@/lib/rows/theme-build";

/** Clear of the phone's sticky header when scrolled to. */
const SCROLL_TARGET = "scroll-mt-20 md:scroll-mt-8";

/** The templates of one kind, in the gallery's order. */
function templatesOfKind(kind: string): RowTemplate[] {
  return ALL_TEMPLATES.filter((template) => template.kind === kind);
}

function templateName(template: RowTemplate): string {
  return template.values.name ?? template.title;
}

const TILE_GROUPS = [
  AI_TEMPLATE_GROUP,
  FINISHED_TEMPLATE_GROUP,
  TRAILERS_TEMPLATE_GROUP,
  ...ROW_TEMPLATE_GROUPS,
];
const NEW_KINDS = ["ai", "finished", "trailers"];

function kindHeading(kind: string): string {
  return TILE_GROUPS.find((group) => group.kind === kind)?.heading ?? "";
}

/** Step 1: the kinds of row, one tile each. */
function KindTiles({
  selectedKind,
  onPick,
}: {
  selectedKind: string;
  onPick: (kind: string) => void;
}) {
  const agent = useAgentStatus();
  // The movie night tile follows the kinds and counts with them for the odd one out.
  const tileCount = TILE_GROUPS.length + 1;
  const noProvider = agent.data !== undefined && aiAccess(agent.data) === "none";
  return (
    <div
      // Two columns, every tile the height of the tallest, and an odd one out spans the row.
      className="grid gap-3 sm:auto-rows-fr sm:grid-cols-2"
      role="group"
      aria-label="Kinds of row"
    >
      {TILE_GROUPS.map((group) => {
        const first = templatesOfKind(group.kind)[0];
        if (!first) return null;
        const active = group.kind === selectedKind;
        return (
          <button
            key={group.kind}
            type="button"
            aria-pressed={active}
            onClick={() => onPick(group.kind)}
            className={cn(
              // A button centres its content; the tiles are equal height, so the headings would not line up.
              "flex flex-col items-stretch justify-start rounded-xl border bg-card p-4 text-left shadow-elevated transition-colors hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none",
              active && selectedClass,
            )}
          >
            {/* The long tag drops under the heading on a narrow tile, instead of squeezing it into three lines. */}
            <span
              className={cn(
                "flex items-start justify-between gap-x-2 gap-y-1",
                first.values.build === "shared" && "flex-wrap",
              )}
            >
              <span className="font-medium">{group.heading}</span>
              {NEW_KINDS.includes(group.kind) ? (
                <Badge variant="outline" className="shrink-0 font-normal text-primary">
                  New
                </Badge>
              ) : first.values.build === "shared" && (
                <Badge variant="outline" className="shrink-0 whitespace-nowrap font-normal text-muted-foreground">
                  One row for everyone
                </Badge>
              )}
            </span>
            <span className="mt-1 block text-sm text-muted-foreground">
              {group.kind === "ai" && noProvider
                ? "A row on one theme, like heist films. You choose what goes in it, or connect an AI to do it for you."
                : group.description}
            </span>
          </button>
        );
      })}
      {/* Not a kind of template: its people, films and end are chosen on its own screen. */}
      <Link
        to="/rows/movie-night"
        className={cn(
          "flex flex-col rounded-xl border bg-card p-4 shadow-elevated hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          tileCount % 2 === 1 && "sm:col-span-2",
        )}
      >
        <span className="flex items-start justify-between gap-2">
          <span className="font-medium">Movie night together</span>
          <Badge variant="outline" className="shrink-0 font-normal text-primary">
            New
          </Badge>
        </span>
        <span className="mt-1 text-sm text-muted-foreground">
          One row only the people watching can see, removed afterwards. For each person’s own films every week, use
          the Weekly films template.
        </span>
      </Link>
    </div>
  );
}

/** Whether the AI writes one list to keep, or a new one every few days: the two AI templates. */
function CadenceChoice({
  isNewList,
  days,
  noProvider,
  planOnly,
  needsConsent,
  onChange,
  onDays,
}: {
  isNewList: boolean;
  days: number;
  noProvider: boolean;
  /** An AI plan and no API key. */
  planOnly: boolean;
  /** The plan may not be used on a schedule yet. */
  needsConsent: boolean;
  onChange: (isNewList: boolean) => void;
  onDays: (days: number) => void;
}) {
  return (
    <div role="radiogroup" aria-labelledby="new-row-cadence" className="divide-y rounded-xl border bg-card shadow-elevated">
      <div className="space-y-1 p-4">
        <label className="flex cursor-pointer items-center gap-2 text-sm font-medium">
          <input type="radio" name="cadence" checked={!isNewList} onChange={() => onChange(false)} />
          Keep the same list
        </label>
        <p className="text-sm text-muted-foreground">
          {noProvider
            ? "You choose the genres and titles yourself. Each person gets the ones that suit them."
            : "The AI writes one list. Each person gets the titles from it that suit them."}
        </p>
      </div>
      <div className="space-y-1 p-4">
        <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="radio"
              name="cadence"
              aria-label={`New list every ${days} days`}
              checked={isNewList}
              disabled={noProvider}
              onChange={() => onChange(true)}
            />
            New list every
          </label>
          <NumberInput
            aria-label="Days between new lists"
            value={days}
            min={AGENT_DAYS.min}
            max={AGENT_DAYS.max}
            disabled={!isNewList}
            onCommit={onDays}
            className="w-20"
          />
          <span>days</span>
        </div>
        <p className="text-sm text-muted-foreground">
          The AI looks things up and makes a new list each time.
        </p>
        {planOnly && (
          <p className="text-sm text-muted-foreground">
            With your AI plan it is one list for everyone. A list for each person needs an API key, OpenRouter or your own AI server.
          </p>
        )}
        {needsConsent && isNewList && <PlanScheduleNote />}
        {noProvider && (
          <p className="text-sm text-warning">
            Needs an AI provider.{" "}
            <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2">
              Add one in Settings
            </Link>
          </p>
        )}
      </div>
    </div>
  );
}

/** The new row page's list under the picker. The editor's table needs a row's libraries, which don't exist yet. */
function NewRowPeople({
  users,
  chosen,
  onChange,
}: {
  users: User[];
  chosen: number[];
  onChange: (chosen: number[]) => void;
}) {
  return (
    <PeopleBrowser users={users}>
      {(visible) => (
        <ul aria-label="People" className="divide-y">
          {visible.map((user) => (
            <li key={user.id} className="flex min-w-0 items-center justify-between gap-3 py-2">
              <label htmlFor={`new-row-person-${user.id}`} className="flex min-w-0 cursor-pointer items-center gap-2 text-sm">
                <UserAvatar userId={user.id} name={personName(user)} size="sm" />
                <span className="min-w-0 break-words">{personName(user)}</span>
                {(!user.enabled || user.prefs?.paused) && (
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {user.enabled ? "Paused" : "Shortlist disabled"}
                  </span>
                )}
              </label>
              <Switch
                id={`new-row-person-${user.id}`}
                checked={chosen.includes(user.id)}
                onCheckedChange={(checked) =>
                  onChange(checked ? [...chosen, user.id] : chosen.filter((id) => id !== user.id))
                }
                aria-label={personName(user)}
              />
            </li>
          ))}
        </ul>
      )}
    </PeopleBrowser>
  );
}

/**
 * The add-a-row screen: pick a kind, name it, choose who gets it. Everything else starts from the
 * kind's template and is fine-tuned in the row editor once the row exists.
 *
 * `/rows/new?template=<id>` opens with that template selected. `/rows/new/full` is the full editor
 * for a row built from scratch, and where an AI row goes to write its list.
 */
export function RowNewPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const usersQuery = useUsers();
  const users = usersQuery.data ?? [];
  const save = useSaveCollection();
  const settings = useSettings();
  const toFillInId = useId();

  const initial = findRowTemplate(params.get("template") ?? "") ?? ROW_TEMPLATES[0]!;
  const [template, setTemplate] = useState<RowTemplate>(initial);
  // Null until typed in, so an untouched name follows the template's own.
  const [typedName, setTypedName] = useState<string | null>(null);
  // An AI row's question and days are kept while the cadence is switched.
  const [question, setQuestion] = useState("");
  const [days, setDays] = useState(AGENT_DEFAULT_DAYS);
  const [audience, setAudience] = useState<CollectionInput["audience"]>("everyone");
  const [chosen, setChosen] = useState<number[]>([]);
  // The example last pressed: its settings go with its words into the full editor, until the box is emptied.
  const [example, setExample] = useState<AgentExample | null>(null);
  const [kindPresses, setKindPresses] = useState(0);
  const questionRef = useRef<HTMLElement>(null);
  const kindExtraRef = useRef<HTMLDivElement>(null);
  const cadenceRef = useRef<HTMLElement>(null);
  const nameRef = useRef<HTMLElement>(null);

  // After the render, because the pressed kind decides what there is to scroll to.
  useEffect(() => {
    if (kindPresses === 0) return;
    const question = questionRef.current;
    // The first step below the tiles. With no AI provider an AI row has no question, only the cadence.
    const next = question ?? kindExtraRef.current ?? cadenceRef.current ?? nameRef.current;
    // Optional call: jsdom has no scrollIntoView.
    next?.scrollIntoView?.({ behavior: scrollBehavior(), block: "start" });
    question?.querySelector("textarea")?.focus({ preventScroll: true });
  }, [kindPresses]);

  const agent = useAgentStatus();
  const noProvider = agent.data !== undefined && aiAccess(agent.data) === "none";
  const planOnly = agent.data !== undefined && aiAccess(agent.data) === "plan";
  // With no AI provider nothing can make new lists, so an AI row keeps one the owner chooses.
  const picked = inLanguage(
    noProvider && template.kind === "agent" ? findRowTemplate("describe-a-row")! : template,
    rowLanguage(settings.data),
  );
  const isAi = picked.kind === "ai";
  const isAgent = picked.kind === "agent";
  const isAiTile = isAi || isAgent;
  const name = typedName ?? templateName(picked);
  const asked = noProvider ? "" : question.trim();
  // The AI row's list can be written as soon as there is a request to write it from.
  const writesNow = isAi && asked !== "";

  const sources = useRequestRowSources("", picked.values.requests_row === true);
  const needsRequestSource =
    picked.values.requests_row === true && sources.data !== undefined && noRequestSource(sources.data);

  const pickTemplate = (next: RowTemplate) => {
    setTemplate(next);
    setTypedName(null);
  };

  // An example's settings apply only while the list changes the way the example's does.
  const exampleInForce = asked && example && (example.cadence === "new") === isAgent ? example : null;
  const exampleFields =
    isAgent && exampleInForce && agent.data ? agentExamplePatch(exampleInForce, agent.data) : {};

  const input: CollectionInput = {
    ...blankInput(),
    ...picked.values,
    ...exampleFields,
    ...(isAgent ? { theme_days: days, ...(asked ? { agent_prompt: asked } : {}) } : {}),
    name: name.trim(),
    audience,
    audience_user_ids: audience === "subset" ? chosen : [],
  };
  const reach = reachedUsers(input, users);
  const perPerson = input.build !== "shared";
  // The name as Plex shows it: {user} filled per person, {library_name} per library. {top_seed}
  // stays a chip, because it is each person's own most-watched title and is not known until a run.
  const libraryNames = input.media === "both" ? ["Movies", "TV Shows"] : [sampleLibraryName(input.media)];
  const shownLibraries = name.includes(LIBRARY_NAME) ? libraryNames : libraryNames.slice(0, 1);
  // Only {user} makes one person's name differ from the next in this preview.
  const samples =
    perPerson && name.includes(USER)
      ? reach.slice(0, 3).map((user) => ({ id: user.id, who: personName(user) }))
      : [{ id: 0, who: "" }];
  // An AI row's name comes with its list, so there is none to show yet.
  const seen = name.trim() && !isAiNamed(name)
    ? samples.map(({ id, who }) => ({
        id,
        who,
        lines: shownLibraries.map((library) => ({
          library: name.includes(LIBRARY_NAME) ? library : joinList(libraryNames),
          name: name
            .replaceAll(USER, who || "Sarah")
            .replaceAll(LIBRARY_NAME, library)
            .replace(/\s+/g, " ")
            .trim(),
        })),
      }))
    : [];
  const variants = templatesOfKind(picked.kind);
  const hasKindExtra = picked.kind === "trailers" || picked.kind === "seasonal" || variants.length > 1;
  const nameStep = isAiTile ? (noProvider ? 3 : 4) : 2;
  const schedule = describeCron(input.schedule) || "At the next scheduled run";
  // What to fill in, said by the button. A missing request source has its own note, with a link.
  const toFillIn = !name.trim()
    ? "Give the row a name."
    : audience === "subset" && chosen.length === 0
      ? "Choose at least one person."
      : null;

  // What the full editor starts from on top of the template. A blank name keeps the template's.
  const answers: NewRowAnswers = {
    ...(input.name ? { name: input.name } : {}),
    audience: input.audience,
    audience_user_ids: input.audience_user_ids,
    ...exampleFields,
    ...(isAgent ? { theme_days: days, ...(asked ? { agent_prompt: asked } : {}) } : {}),
    ...(isAi && asked ? { brief: asked } : {}),
  };
  const fullEditor = `/rows/new/full?template=${picked.id}`;

  // Not `pickTemplate`: a name the owner typed stays. A name for the AI to fill is each template's own.
  const setCadence = (isNewList: boolean) => {
    setTemplate(findRowTemplate(isNewList ? "ai-agent" : "describe-a-row")!);
    if (isAiNamed(name)) setTypedName(null);
  };

  const applyExample = (next: AgentExample) => {
    setExample(next);
    setQuestion(next.prompt);
    if (next.cadence === "new") setDays(next.days);
    setCadence(next.cadence === "new");
  };

  const submit = () => {
    if (isAiTile) {
      // An AI row's list, and what an agent row does, are written in the full editor.
      navigate(fullEditor, { state: { ...answers, ...(writesNow ? { write: true } : {}) } });
      return;
    }
    save.mutate(
      { id: null, body: { ...input, theme_id: null, ...OVER_TIME_DEFAULTS, hub_anchor: {} } },
      { onSuccess: (created) => navigate(`/rows/${created.id}`) },
    );
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={
          <>
            <Link to="/rows" className="font-normal text-muted-foreground hover:text-foreground">
              Rows
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            Add a row
          </>
        }
        subtitle="Nothing reaches Plex until you add the row."
        className="mb-2"
      />

      <div className="grid gap-8 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-8">
          <section aria-labelledby="new-row-kind">
            <h2 id="new-row-kind" className="mb-3 text-lg font-semibold">
              <span className="mr-2 text-muted-foreground">1</span>Pick a kind of row
            </h2>
            <KindTiles
              selectedKind={isAiTile ? "ai" : picked.kind}
              onPick={(kind) => {
                // The AI tile again would drop the cadence already chosen.
                if (kind !== "ai" || !isAiTile) pickTemplate(templatesOfKind(kind)[0]!);
                setKindPresses((presses) => presses + 1);
              }}
            />
            {hasKindExtra && (
              <div ref={kindExtraRef} className={cn("mt-4", SCROLL_TARGET)}>
              {picked.kind === "trailers" && (
                <RowTrailerNote settings={settings.data} />
              )}
              {picked.kind === "seasonal" && (
                <p className="text-sm text-muted-foreground">
                  Starts with films for Valentine’s Day, Halloween and Christmas, and stays hidden in between. Change the
                  seasons after you add it.
                </p>
              )}
              {variants.length > 1 && (
                <div className="space-y-2">
                  <p className="text-sm font-medium text-muted-foreground">Kinds of “{kindHeading(picked.kind)}”</p>
                  <div className="[&_button]:text-sm">
                  <Segmented
                    ariaLabel="Starting point"
                    value={picked.id}
                    onChange={(id) => pickTemplate(findRowTemplate(id) ?? picked)}
                    options={variants.map((variant) => ({
                      value: variant.id,
                      label: `${variant.emoji} ${variant.title}`,
                    }))}
                  />
                  </div>
                  <p className="text-sm text-muted-foreground">{picked.blurb}</p>
                </div>
              )}
              </div>
            )}
          </section>

          {isAiTile && !noProvider && (
            <section ref={questionRef} className={cn("space-y-3", SCROLL_TARGET)}>
              <h2 className="text-lg font-semibold">
                <span className="mr-2 text-muted-foreground">2</span>What should this row be?
              </h2>
              <Textarea
                aria-label="What should this row be?"
                rows={3}
                maxLength={MAX_BRIEF}
                value={question}
                onChange={(event) => {
                  setQuestion(event.target.value);
                  // An empty box starts a new request, which the example's settings are no part of.
                  if (event.target.value.trim() === "") setExample(null);
                }}
                placeholder="Say it in your own words, or start from an example"
              />
              {exampleInForce && (
                <p className="text-sm text-muted-foreground">{exampleLine({ ...exampleInForce, days })}</p>
              )}
              {agent.data && (
                <AgentExamples
                  examples={offeredExamples(agent.data)}
                  limit={3}
                  grid
                  replaces={() =>
                    isOwnWords(question) ? "It replaces your request and the settings that go with it." : null
                  }
                  onUse={applyExample}
                />
              )}
            </section>
          )}

          {isAiTile && (
            <section ref={cadenceRef} aria-labelledby="new-row-cadence" className={SCROLL_TARGET}>
              <h2 id="new-row-cadence" className="mb-3 text-lg font-semibold">
                <span className="mr-2 text-muted-foreground">{noProvider ? 2 : 3}</span>When does the list change?
              </h2>
              <CadenceChoice
                isNewList={isAgent}
                days={days}
                noProvider={noProvider}
                planOnly={planOnly}
                needsConsent={planOnly && !agent.data?.plan_scheduled}
                onDays={setDays}
                onChange={setCadence}
              />
            </section>
          )}

          <section ref={nameRef} aria-labelledby="new-row-name" className={SCROLL_TARGET}>
            <h2 id="new-row-name" className="mb-3 text-lg font-semibold">
              <span className="mr-2 text-muted-foreground">{nameStep}</span>Name it
            </h2>
            <div className="rounded-xl border bg-card shadow-elevated">
              <div className="space-y-2 p-4">
                {isAiTile && !noProvider ? (
                  // Keyed by the cadence, whose two templates name the row differently.
                  <AiNameChoice key={picked.id} value={name} onChange={setTypedName} names={isAgent ? "new_lists" : "one_list"} />
                ) : (
                  <>
                    <Input
                      aria-label="Row name"
                      value={name}
                      maxLength={ROW_NAME_MAX}
                      onChange={(event) => setTypedName(event.target.value)}
                      placeholder="e.g. ✨ Hidden Gems for {user}"
                    />
                    {isAiTile && typedName === null && (
                      <p className="text-sm">
                        Leave this as it is to name the row after its theme, like “🌀 Twist endings”.
                      </p>
                    )}
                    <TemplateVarsHint seasonal={picked.kind === "seasonal"} themed={isAiTile} />
                  </>
                )}
              </div>
              {seen.length > 0 && (
                <div className="border-t">
                  <p className="px-4 pb-1 pt-3 text-sm font-medium text-muted-foreground">
                    {perPerson ? "What each person sees" : "What people see"}
                  </p>
                  <ul className="divide-y text-sm">
                    {seen.map((sample) => (
                      <li key={sample.id} className="px-4 py-2.5">
                        {sample.who && <p className="mb-1 truncate text-muted-foreground">{sample.who}</p>}
                        <dl className="grid grid-cols-[minmax(0,7rem)_minmax(0,1fr)] gap-x-4 gap-y-1">
                          {sample.lines.map((line) => (
                            <Fragment key={line.library}>
                              <dt className="text-muted-foreground">{line.library}</dt>
                              <dd className="[overflow-wrap:anywhere]">
                                <RowName name={line.name} className="" />
                              </dd>
                            </Fragment>
                          ))}
                        </dl>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </section>

          <section aria-labelledby="new-row-who">
            <h2 id="new-row-who" className="mb-3 text-lg font-semibold">
              <span className="mr-2 text-muted-foreground">{nameStep + 1}</span>Who gets it
            </h2>
            {usersQuery.isError ? (
              <p role="alert" className="text-sm text-destructive-text">
                Couldn’t load your users.{" "}
                <button type="button" className="underline underline-offset-2" onClick={() => void usersQuery.refetch()}>
                  Try again
                </button>
              </p>
            ) : usersQuery.isPending ? (
              <div role="status" aria-label="Loading people">
                <Skeleton className="h-28 w-full" />
              </div>
            ) : (
              <div className="rounded-xl border bg-card p-4 shadow-elevated">
                <AudiencePicker
                  hiddenLabel="Who gets this row"
                  quietCount
                  audience={audience}
                  audienceUserIds={chosen}
                  users={users}
                  onChange={(patch) => {
                    setAudience(patch.audience);
                    setChosen(patch.audience_user_ids);
                  }}
                >
                  {audience === "subset" ? (
                    <NewRowPeople users={users} chosen={chosen} onChange={setChosen} />
                  ) : (
                    reach.length > 0 && (
                      <p className="text-sm text-muted-foreground">
                        Everyone ({people(reach.length)}). People you enable later get it automatically.
                      </p>
                    )
                  )}
                </AudiencePicker>
              </div>
            )}
          </section>

          {needsRequestSource && (
            <p className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm text-muted-foreground">
              {NO_REQUEST_SOURCE}{" "}
              <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
                Settings → Connections
              </Link>
            </p>
          )}
          {save.isError && (
            <MutationAlert error={save.error} fallback="Couldn’t add this row. Try again." />
          )}

          <div className="flex flex-wrap items-center justify-between gap-4 border-t pt-5">
            <p className="max-w-md text-sm text-muted-foreground">
              {isAi
                ? noProvider
                  ? "Next you choose the genres and titles, then add it."
                  : writesNow
                    ? "The AI writes the list. You check it, then add the row."
                    : "Next you write the row’s list, then add it."
                : isAgent
                  ? "Next you check what it can look at, then add it."
                  : "Builds at the next run."}{" "}
              <Link to={fullEditor} state={answers} className="underline underline-offset-2 hover:text-foreground">
                Set every option yourself
              </Link>
            </p>
            <div className="flex flex-wrap items-center justify-end gap-2">
              {toFillIn && (
                <p id={toFillInId} className="text-sm text-muted-foreground">
                  {toFillIn}
                </p>
              )}
              <Button variant="ghost" onClick={() => navigate("/rows")}>
                Cancel
              </Button>
              <Button
                onClick={submit}
                loading={save.isPending}
                // The name shown is English until the settings say otherwise.
                disabled={toFillIn !== null || needsRequestSource || settings.isPending}
                aria-describedby={toFillIn ? toFillInId : undefined}
              >
                {writesNow ? "Write the list" : isAiTile ? "Continue" : "Add row"}
              </Button>
            </div>
          </div>
        </div>

        <aside className="lg:sticky lg:top-8 lg:self-start" aria-label="Preview">
          <h2 className="mb-3 text-lg font-semibold">What this row will look like</h2>
          <div className="rounded-xl border bg-card shadow-elevated">
            <div className="p-4">
              <RowPlexCard input={input} collectionId={null} hasImage={false} />
            </div>
            <dl className="divide-y border-t text-sm">
              <div className="flex justify-between gap-4 px-4 py-2.5">
                <dt className="text-muted-foreground">Gets it</dt>
                <dd className="text-right">
                  {usersQuery.isPending ? (
                    <Skeleton className="h-5 w-24" />
                  ) : usersQuery.isError ? (
                    "Unknown"
                  ) : (
                    <ReachList names={reach.map(personName)} everyone={audience === "everyone"} />
                  )}
                </dd>
              </div>
              <div className="flex justify-between gap-4 px-4 py-2.5">
                <dt className="text-muted-foreground">Size</dt>
                <dd className="text-right">
                  up to {input.size} titles
                  {input.media === "movie" ? ", movies" : input.media === "show" ? ", shows" : ""}
                </dd>
              </div>
              <div className="flex justify-between gap-4 px-4 py-2.5">
                <dt className="text-muted-foreground">Visible to</dt>
                <dd className="text-right">
                  {input.build === "shared" ? "everyone who gets it" : "only the person it is built for"}
                </dd>
              </div>
              <div className="flex justify-between gap-4 px-4 py-2.5">
                <dt className="text-muted-foreground">Runs</dt>
                <dd className="text-right">{schedule}</dd>
              </div>
            </dl>
          </div>
        </aside>
      </div>
    </div>
  );
}

/** A few names in full; a long roster as a count, because a wall of right-aligned names says nothing. */
function ReachList({ names, everyone }: { names: string[]; everyone: boolean }) {
  const [open, setOpen] = useState(false);
  if (names.length === 0) return <>No one yet</>;
  if (names.length <= 3) return <>{names.join(", ")}</>;
  return (
    <>
      {everyone ? `Everyone (${people(names.length)})` : people(names.length)}{" "}
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((shown) => !shown)}
        className={cn("rounded-sm text-muted-foreground underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", coarseHitArea)}
      >
        {open ? "Hide" : "Show all"}
      </button>
      {open && <span className="mt-1 block text-muted-foreground">{names.join(", ")}</span>}
    </>
  );
}

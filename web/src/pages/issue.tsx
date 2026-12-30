/**
 * "Have an issue?" — one door for everything that goes wrong.
 *
 * The person operating this page is not the person who needs the answer. A maintainer debugging
 * someone else's server only ever sees what that person pastes into a chat window, and everything
 * here is shaped by that:
 *
 *   - the page opens on the PROBLEM, not on a list of every inspector: Ask Shortlist first when an AI is
 *     connected, then the common problems, which need none;
 *   - whatever needs the checks switches them on itself, so nobody meets a switch before their answer;
 *   - each check states its verdict in a sentence, because the operator cannot read a table and the
 *     maintainer is not there to read it for them;
 *   - the exact text that will be sent is shown on screen, so "copy" holds no surprises;
 *   - filing the report — the GitHub link and the diagnostics — is the last step of the same page,
 *     not two separate sidebar buttons someone has to know to combine.
 *
 * Every block of copy text is rendered by the SERVER (`text` on each response), never assembled
 * here, so the format is decided and unit-tested in one place.
 */

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Bug,
  Check,
  ChevronDown,
  MessageCircle,
  MessagesSquare,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { Link } from "react-router";

import { CopyButton } from "@/components/copy-button";
import { DownloadButton } from "@/components/download-button";
import { useShell } from "@/components/layout/shell-context";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { PrivateReportLink } from "@/components/private-report-link";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api, apiErrorMessage } from "@/lib/api";
import { ASK_MESSAGE_MAX } from "@/lib/hooks/use-ask";
import { queryKeys, useAskAvailability, useVersion } from "@/lib/queries";
import { scrollBehavior } from "@/lib/scroll-behavior";
import { DISCUSSIONS_URL, newBugReportUrl } from "@/lib/support";
import { verdictFor } from "@/lib/issue-verdicts";
import type {
  SupportHealth,
  SupportStatus,
  SupportSuggestions,
} from "@/lib/types";
import { cn } from "@/lib/utils";

// ---------------------------------------------------------------------------
// The catalogue.
//
// One entry per check. `needs` says what the operator must supply first, which is the only thing
// that differs between them — everything else is the same fetch/verdict/copy shape, so the page has
// one panel component for all of them.
// ---------------------------------------------------------------------------

/** What an operator has to supply before a check can run. `person?` accepts one but does not need it. */
type Needs =
  "nothing" | "title" | "person" | "person?" | "person+title" | "read-as";

interface CheckArgs {
  title: string;
  person: string;
  endpoint: string;
  section: string;
}

const SUPPORT_COPY_LABEL = "Copy for support";
/** The failed copy's label where the text is on screen to select. */
const SELECT_INSTEAD_LABEL = "Select the text and press Ctrl+C";

interface Check {
  id: string;
  label: string;
  blurb: string;
  needs: Needs;
  run: (args: CheckArgs) => Promise<unknown>;
}

const CHECKS: Check[] = [
  {
    id: "title",
    label: "Watched status of a title",
    blurb:
      "Where one title stands for every person: watched record, episodes, cap, delivery.",
    needs: "title",
    run: ({ title }) => api.supportTitle(title),
  },
  {
    id: "person",
    label: "A person's watch history",
    blurb:
      "Library by library. Separates “watches nothing” from “a library refused their token”.",
    needs: "person",
    run: ({ person }) => api.supportPerson(person),
  },
  {
    id: "rows",
    label: "Settings that applied to each row",
    blurb:
      "The global default versus a per-row override, with the winner marked.",
    needs: "nothing",
    run: () => api.supportRows(),
  },
  {
    id: "row-schedule",
    label: "Next refresh of each row",
    blurb:
      "When each row's titles next refresh, which is when a setting change takes effect.",
    needs: "nothing",
    run: () => api.supportRowSchedule(),
  },
  {
    id: "libraries",
    label: "Libraries Shortlist can see",
    blurb: "Key, kind and number of titles.",
    needs: "nothing",
    run: () => api.supportLibraries(),
  },
  {
    id: "connection",
    label: "Watch history access per person",
    blurb:
      "Per person: whether Shortlist holds a working token, and which libraries it has read.",
    needs: "nothing",
    run: () => api.supportConnection(),
  },
  {
    id: "read-as",
    label: "Ask Plex directly, as one person",
    blurb:
      "Reads the server with their token.",
    needs: "read-as",
    run: ({ person, endpoint, section }) =>
      api.supportReadAs(person, endpoint, section),
  },
  {
    id: "sharing",
    label: "Who can see which rows",
    blurb:
      "The live share filters on Plex, with the rules Shortlist added shown separately.",
    needs: "nothing",
    run: () => api.supportSharing(),
  },
  {
    id: "surfaces",
    label: "Where each row shows",
    blurb:
      "Shows the owner's Home screen, where no share filter applies.",
    needs: "nothing",
    run: () => api.supportSurfaces(),
  },
  {
    id: "drift",
    label: "Plex against Shortlist's records",
    blurb:
      "Rows Shortlist recorded as delivered, against what is on the server.",
    needs: "nothing",
    run: () => api.supportDrift(),
  },
  {
    id: "pick",
    label: "Why a title is in a row",
    blurb:
      "The title it came from, the source that suggested it, and how strongly.",
    needs: "person+title",
    run: ({ person, title }) => api.supportPick(person, title),
  },
  {
    id: "missing",
    label: "Why a title is not in a row",
    blurb:
      "Never suggested, or suggested and then dropped, and at which stage.",
    needs: "person+title",
    run: ({ person, title }) => api.supportMissing(person, title),
  },
  {
    id: "funnel",
    label: "Why a row is short",
    blurb:
      "Counts at each stage.",
    needs: "person",
    run: ({ person }) => api.supportFunnel(person),
  },
  {
    id: "ai",
    label: "AI activity",
    blurb: "Provider, tokens spent per step, and any error it hit.",
    needs: "person",
    run: ({ person }) => api.supportAi(person),
  },
  {
    id: "timeline",
    label: "Recent activity",
    blurb:
      "Runs, jobs and changes on one axis, in your local time. Name someone to narrow it to them.",
    // The server has always taken a person here; the page hardcoded "" and so could never ask for
    // one, which left half the endpoint unreachable. Optional, because the whole-server timeline is
    // the common case and demanding a name to see it would be a step backwards.
    needs: "person?",
    run: ({ person }) => api.supportTimeline(person),
  },
  {
    id: "settings-history",
    label: "Recent changes",
    blurb: "Settings edits, and whether the rows have refreshed since.",
    needs: "nothing",
    run: () => api.supportSettingsHistory(),
  },
  {
    id: "errors",
    label: "Logged errors",
    blurb: "Recent warnings and errors, already stripped of anything secret.",
    needs: "nothing",
    run: () => api.supportErrors(),
  },
  {
    id: "runs",
    label: "Recent runs",
    blurb: "Per run: who it could not build for, and the error it hit.",
    needs: "nothing",
    run: () => api.supportRecentRuns(),
  },
  {
    id: "jobs",
    label: "Background jobs",
    blurb: "Queued, running and failed jobs, with the last error.",
    needs: "nothing",
    run: () => api.supportJobs(),
  },
  {
    id: "clocks",
    label: "Clocks and schedules",
    blurb: "Timezone, offset, and when each scheduled job next runs.",
    needs: "nothing",
    run: () => api.supportClocks(),
  },
  {
    id: "database",
    label: "Database health",
    blurb: "Whether the database is up to date, and how big it is.",
    needs: "nothing",
    run: () => api.supportDatabase(),
  },
  {
    id: "config",
    label: "Where settings came from",
    blurb:
      "For the settings an environment variable can fill on first start: whether each came from it or the database.",
    needs: "nothing",
    run: () => api.supportConfig(),
  },
];

/**
 * The common problems, in the words someone would use. Each runs the checks it promises.
 *
 * `checks` is a LIST because three of these were writing cheques one check could not cash: "checks
 * the queue, the schedule and the clocks" opened the queue and nothing else; "which value applied,
 * and when the row next rebuilds" opened the settings and never the schedule; "the recent errors,
 * and which people the last runs failed on" opened the errors and never the runs. The blurb was
 * right about what the question needs — the wiring only ran the first one.
 */
const PROBLEMS: { title: string; blurb: string; checks: string[] }[] = [
  {
    title: "They keep seeing something they've watched",
    blurb:
      "Checks for a watched record of it, and which cap applied.",
    checks: ["title"],
  },
  {
    title: "A setting I changed did nothing",
    blurb: "Shows which value applied, and when the row's titles next refresh.",
    checks: ["rows", "row-schedule"],
  },
  {
    title: "One person's recommendations look wrong",
    blurb: "Shows what Shortlist has read of their history.",
    checks: ["person"],
  },
  {
    title: "Someone can see another person's row",
    // Both halves, because they see different things. `sharing` reads the share filters that hide a
    // row from other people; `surfaces` reads the OWNER's Home screen, which no share filter covers
    // (plex-safety rule 5) and which `sharing` is therefore blind to.
    blurb:
      "Checks the share filters that hide each row, and the owner's own Home screen, which no filter covers.",
    checks: ["sharing", "surfaces"],
  },
  {
    title: "A row is empty or too short",
    blurb: "Follows the titles step by step and names the step that left the row empty.",
    checks: ["funnel"],
  },
  {
    title: "Something went wrong and I don't know what",
    blurb: "Shows the recent errors, and which people the last runs failed on.",
    checks: ["errors", "runs"],
  },
  {
    title: "Rows aren't updating at all",
    blurb: "Checks the queue, the schedule and the clocks.",
    checks: ["jobs", "row-schedule", "clocks"],
  },
];

// ---------------------------------------------------------------------------

/** Stable ids, so each list's buttons can `aria-controls` the region they actually open. */
const PROBLEM_RESULTS_ID = "issue-problem-results";
const ALL_RESULTS_ID = "issue-all-results";
const panelId = (checkId: string) => `issue-check-${checkId}`;

const textLinkClass =
  "font-medium text-foreground underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

export function IssuePage() {
  const queryClient = useQueryClient();
  // WHERE it was opened from, not just which check. The panels render directly below the list that
  // was clicked: opening one from the full list would render it above that list, off-screen
  // upward, so the click would look like it had done nothing at all.
  const [openFrom, setOpenFrom] = useState<"problems" | "all" | null>(null);
  // A LIST, not one id. Two things need that: a problem runs every check it promises rather than
  // only the first, and answering "what's wrong with my server" takes three or four answers —
  // opening the second must not destroy the first, or each would have to be copied before moving on.
  const [openIds, setOpenIds] = useState<string[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [checkSearch, setCheckSearch] = useState("");
  // The first panel the last click opened. A new object each click, so reopening scrolls again.
  const [scrollTo, setScrollTo] = useState<{ id: string } | null>(null);
  const visibleChecks = CHECKS.filter((check) => `${check.label} ${check.blurb}`.toLocaleLowerCase().includes(checkSearch.trim().toLocaleLowerCase()));

  const status = useQuery({
    queryKey: queryKeys.supportStatus,
    queryFn: api.supportStatus,
    // The mode expires on its own, so a page left open would otherwise go on claiming the checks
    // are usable long after they started refusing.
    refetchInterval: 60_000,
  });
  const enabled = status.data?.enabled ?? false;

  // A read already on its way would put the old answer back.
  const onMutate = () => queryClient.cancelQueries({ queryKey: queryKeys.supportStatus });
  const settled = (next: SupportStatus) => {
    queryClient.setQueryData(queryKeys.supportStatus, next);
    // Every check asks afresh the next time it opens. Not now: one still on screen would be refused.
    void queryClient.invalidateQueries({ queryKey: queryKeys.support, refetchType: "none" });
  };
  const switchOn = useMutation({ mutationFn: api.enableSupport, onMutate, onSuccess: settled });
  const switchOff = useMutation({
    mutationFn: api.disableSupport,
    onMutate,
    onSuccess: (next) => {
      settled(next);
      setOpenIds([]);
      setOpenFrom(null);
      setScrollTo(null);
    },
  });
  const switching = useRef<Promise<unknown> | null>(null);
  /** The checks refuse until they are switched on, so whatever needs one waits for this first. */
  const needChecks = async () => {
    if (enabled) return;
    // Shared, so two clicks at once switch them on once.
    switching.current ??= switchOn.mutateAsync().finally(() => {
      switching.current = null;
    });
    await switching.current;
  };
  /** For a list, which shows a failure where its results would be. */
  const startChecks = () => void needChecks().catch(() => undefined);
  // A list whose checks are neither showing nor on their way has nothing open, whatever was picked before.
  const shownFrom = enabled || switchOn.isPending ? openFrom : null;

  const availability = useAskAvailability();
  const shell = useShell();

  /** A problem card: show exactly its checks, or close them all if they are already showing. */
  const pickProblem = (checks: string[]) => {
    const showing =
      shownFrom === "problems" &&
      checks.length === openIds.length &&
      checks.every((id) => openIds.includes(id));
    setOpenIds(showing ? [] : checks);
    setOpenFrom(showing ? null : "problems");
    const [first] = checks;
    setScrollTo(showing || !first ? null : { id: first });
    if (!showing) startChecks();
  };

  /** A single check from the full list: add it to what's open, or take it away again. */
  const pickCheck = (id: string) => {
    // Switching lists starts a fresh set — the panels live under whichever list was used, so
    // carrying a problem's checks into the all-checks slot would move them out from under it.
    const base = shownFrom === "all" ? openIds : [];
    const closing = base.includes(id);
    setOpenFrom("all");
    setOpenIds(closing ? base.filter((other) => other !== id) : [...base, id]);
    setScrollTo(closing ? null : { id });
    if (!closing) startChecks();
  };

  // One scroll per click: each new smooth scroll cancels the one before it, so panels scrolling
  // themselves would always end on the last. On a short window a panel can open below the fold, and
  // a check that needs typing is useless if its input is off-screen.
  useEffect(() => {
    if (!scrollTo || !enabled) return;
    // Deferred a frame: straight from the effect the just-committed panel is not laid out yet and the
    // scroll does nothing. `scrollIntoView` is missing in jsdom.
    const frame = requestAnimationFrame(() => {
      // `start`, not `nearest`: nearest left the panel's input on the bottom edge of the viewport.
      document.getElementById(panelId(scrollTo.id))?.scrollIntoView?.({
        block: "start",
        behavior: scrollBehavior(),
      });
      // Done with, or the checks switching on again later would scroll away from what was clicked then.
      setScrollTo(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [scrollTo, enabled]);

  /** What was opened from one list: its checks, or how switching them on is going. */
  const results = (from: "problems" | "all") => {
    if (openFrom !== from) return null;
    if (enabled) {
      return openIds.map((id) => {
        const check = CHECKS.find((each) => each.id === id);
        return check && <CheckPanel key={id} check={check} />;
      });
    }
    if (switchOn.isPending) {
      return <Skeleton role="status" aria-label="Switching on the checks" className="h-28" />;
    }
    return switchOn.isError ? (
      <ErrorPanel
        error={switchOn.error}
        fallback="Couldn’t switch on the checks. Try again."
        onRetry={startChecks}
      />
    ) : null;
  };
  const readForReport = () => {
    // A problem picked before they were on may open now, but the report button keeps its place.
    setScrollTo(null);
    return needChecks();
  };
  const canAsk = availability.data?.available === true;

  return (
    <div className="flex min-w-0 flex-col gap-5">
      <PageHeader
        className="mb-0"
        title="Have an issue?"
        subtitle="Find out what's wrong, then fix it or report it."
      />

      {/* Both, so the problems don't move down when the Ask box turns up above them. */}
      {status.isLoading || availability.isLoading ? (
        <Skeleton role="status" aria-label="Checking" className="h-24" />
      ) : canAsk ? (
        <AskSection onAsk={shell.askAbout} />
      ) : null}

      {status.isError && (
        <ErrorPanel
          error={status.error}
          fallback="Couldn’t reach the Shortlist server. Try again."
          onRetry={() => void status.refetch()}
        />
      )}

      {status.data && !availability.isLoading ? (
        <>
          <section className="flex flex-col gap-3">
            <div className="flex flex-col gap-0.5">
              <h2 className="text-lg font-semibold">{canAsk ? "Or pick a problem" : "What's the problem?"}</h2>
              <ModeLine status={status.data} busy={switchOff.isPending} onSwitchOff={() => switchOff.mutate()} />
              {switchOff.isError && (
                <MutationAlert error={switchOff.error} fallback="Couldn’t switch off the checks. Try again." />
              )}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              {PROBLEMS.map((problem) => {
                const showing =
                  shownFrom === "problems" &&
                  problem.checks.every((id) => openIds.includes(id)) &&
                  problem.checks.length === openIds.length;
                return (
                  <button
                    key={problem.title}
                    type="button"
                    onClick={() => pickProblem(problem.checks)}
                    aria-expanded={showing}
                    // Names the region rather than only claiming to be expanded: the panels are a
                    // sibling of a whole different section, so "expanded" on its own left a screen
                    // reader with nothing to point at.
                    aria-controls={PROBLEM_RESULTS_ID}
                    className={cn(
                      "flex flex-col gap-1 rounded-lg border p-4 text-left transition-colors",
                      showing
                        ? "border-primary bg-accent"
                        : "border-border bg-card hover:bg-elevated",
                    )}
                  >
                    <span className="text-sm font-semibold">
                      {problem.title}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {problem.blurb}
                      {problem.checks.length > 1 &&
                        ` Runs ${problem.checks.length} checks.`}
                    </span>
                  </button>
                );
              })}
            </div>
            {availability.data?.available === false && (
              <p className="text-sm text-muted-foreground">
                <Link to="/settings/connections#connections-ai" className={textLinkClass}>
                  Connect an AI
                </Link>{" "}
                to ask in your own words.
              </p>
            )}
          </section>

          <div id={PROBLEM_RESULTS_ID} className="flex flex-col gap-4 empty:hidden">
            {results("problems")}
          </div>

          {/* Below the results: it turns up when the checks switch on, and above them it would push
              down the card that was just clicked. */}
          {enabled && <HealthStrip />}

          <section className="flex flex-col gap-3">
            <button
              type="button"
              onClick={() => setShowAll((v) => !v)}
              aria-expanded={showAll}
              className="flex w-fit items-center gap-1.5 text-sm font-medium text-muted-foreground hover:text-foreground"
            >
              <ChevronDown
                className={cn(
                  "h-4 w-4 transition-transform",
                  showAll && "rotate-180",
                )}
                aria-hidden="true"
              />
              {showAll ? "Hide" : "Show"} all {CHECKS.length} checks
            </button>
            {showAll ? (
              <div className="space-y-3">
              <Input type="search" aria-label="Search diagnostic checks" placeholder="Find a check…" value={checkSearch} onChange={(event) => setCheckSearch(event.target.value)} className="sm:max-w-sm" />
              {visibleChecks.length === 0 && <p className="text-sm text-muted-foreground">No checks match that search.</p>}
              <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                {visibleChecks.map((check) => {
                  const showing =
                    shownFrom === "all" && openIds.includes(check.id);
                  return (
                    <button
                      key={check.id}
                      type="button"
                      onClick={() => pickCheck(check.id)}
                      aria-expanded={showing}
                      aria-controls={ALL_RESULTS_ID}
                      className={cn(
                        "flex flex-col gap-0.5 rounded-md border p-3 text-left transition-colors",
                        showing
                          ? "border-primary bg-accent"
                          : "border-border bg-card hover:bg-elevated",
                      )}
                    >
                      <span className="text-sm font-medium">{check.label}</span>
                      <span className="text-xs text-muted-foreground">
                        {check.blurb}
                      </span>
                    </button>
                  );
                })}
              </div></div>
            ) : null}
          </section>

          {/* The second slot. A check opened from the full list renders HERE, below that list —
              rendering it in the slot above meant the click scrolled nothing into view and looked
              like it had failed. Several can stack: answering "what is wrong with my server" takes
              more than one, and opening the next used to destroy the last. */}
          <div id={ALL_RESULTS_ID} className="flex flex-col gap-4 empty:hidden">
            {results("all")}
          </div>
        </>
      ) : null}

      {/* Not behind the checks: someone who only wants to report a bug needs nothing switched on. Its two
          buttons that read the checks switch them on themselves, and are left out only when the server
          can't be reached. */}
      {!status.isLoading && <ReportSection needChecks={status.data ? readForReport : null} />}
    </div>
  );
}

/** The question box at the top. The answer comes in the Ask Shortlist panel. */
function AskSection({ onAsk }: { onAsk: (question: string) => void }) {
  const [question, setQuestion] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onAsk(question.trim());
    setQuestion("");
  };
  return (
    <section className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4">
      <div className="flex flex-col gap-0.5">
        <h2 className="text-sm font-semibold">Ask Shortlist</h2>
        <p className="text-sm text-muted-foreground">
          It checks your server and the docs, and can write a bug report for you.
        </p>
      </div>
      <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row">
        <Input
          aria-label="What's going wrong?"
          placeholder="What's going wrong?"
          autoComplete="off"
          maxLength={ASK_MESSAGE_MAX}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <Button type="submit">
          <MessageCircle aria-hidden="true" />
          Ask
        </Button>
      </form>
    </section>
  );
}

/** Whether the checks are on, and the way to switch them off early. */
function ModeLine({
  status,
  busy,
  onSwitchOff,
}: {
  status: SupportStatus;
  busy: boolean;
  onSwitchOff: () => void;
}) {
  if (!status.enabled) {
    return (
      <p className="text-sm text-muted-foreground">
        The checks only read. Using one switches them on for 24 hours.
      </p>
    );
  }
  const hours = Math.floor(status.seconds_remaining / 3600);
  const minutes = Math.floor((status.seconds_remaining % 3600) / 60);
  return (
    <p className="text-sm text-muted-foreground">
      The checks are on for another {hours}h {minutes}m.{" "}
      <button type="button" disabled={busy} onClick={onSwitchOff} className={textLinkClass}>
        Switch off
      </button>
    </p>
  );
}

/** A read that failed, boxed to sit where its panel would have. */
function ErrorPanel({
  error,
  fallback,
  onRetry,
}: {
  error: unknown;
  fallback: string;
  onRetry: () => void;
}) {
  return (
    <MutationAlert
      className="rounded-lg border border-destructive/40 bg-card p-4"
      error={error}
      fallback={fallback}
      onRetry={onRetry}
    />
  );
}

function CheckAgainButton({
  fetching,
  onClick,
}: {
  fetching: boolean;
  onClick: () => void;
}) {
  return (
    <Button size="sm" variant="ghost" onClick={onClick} disabled={fetching}>
      <RefreshCw
        className={cn(
          // Spins only while it is actually fetching, and not for anyone who asked for less
          // movement — the disabled button already says something is happening.
          fetching && "animate-spin motion-reduce:animate-none",
        )}
        aria-hidden="true"
      />
      {fetching ? "Checking…" : "Check again"}
    </Button>
  );
}

/**
 * The people a typed name can mean: the one with that slug, else everyone whose slug, Plex username or
 * display name matches it ignoring case. The checks take the slug.
 */
function matchPeople(typed: string, people: SupportSuggestions["people"]) {
  const exact = people.filter((u) => u.slug === typed);
  if (exact.length > 0) return exact;
  const wanted = typed.toLowerCase();
  return people.filter(
    (u) =>
      u.slug.toLowerCase() === wanted ||
      (typeof u.username === "string" && u.username.toLowerCase() === wanted) ||
      u.display_name.toLowerCase() === wanted,
  );
}

function Verdict({
  bad,
  children,
}: {
  bad: boolean;
  children: React.ReactNode;
}) {
  return (
    <p
      className={cn(
        "flex items-start gap-2 rounded-md p-3 text-sm",
        bad
          ? "bg-destructive/10 text-destructive-text"
          : "bg-success/10 text-foreground",
      )}
    >
      {bad ? (
        <AlertTriangle
          className="mt-0.5 h-4 w-4 flex-none"
          aria-hidden="true"
        />
      ) : (
        <Check className="mt-0.5 h-4 w-4 flex-none" aria-hidden="true" />
      )}
      <span>{children}</span>
    </p>
  );
}


/**
 * One check: collect what it needs, run it, show the verdict, then show the exact text that will be
 * copied. Showing the text rather than re-rendering it as a table is deliberate — what is on screen
 * is precisely what gets sent, so there is nothing to be surprised by after pasting.
 */
function CheckPanel({ check }: { check: Check }) {
  const [title, setTitle] = useState("");
  const [person, setPerson] = useState("");
  const [endpoint, setEndpoint] = useState("libraries");
  const [section, setSection] = useState("");

  const [args, setArgs] = useState<CheckArgs | null>(
    check.needs === "nothing"
      ? { title: "", person: "", endpoint: "", section: "" }
      : null,
  );

  const result = useQuery({
    queryKey: queryKeys.supportCheck(check.id, args),
    queryFn: () => check.run(args as CheckArgs),
    enabled: args !== null,
    retry: false,
  });

  const data = (result.data ?? null) as Record<string, unknown> | null;
  const verdict = data ? verdictFor(check.id, data) : null;
  const needsTitle = check.needs === "title" || check.needs === "person+title";
  // Offers a person field. `person?` is in here and NOT in `requiresPerson` below — the check takes
  // one but works without it, so the field appears and the button stays live either way.
  const needsPerson =
    check.needs === "person" ||
    check.needs === "person?" ||
    check.needs === "person+title" ||
    check.needs === "read-as";
  const requiresPerson = needsPerson && check.needs !== "person?";

  // Shared across every panel by react-query's cache, so opening ten checks fetches this once.
  const hints = useQuery({
    queryKey: queryKeys.supportSuggestions,
    queryFn: api.supportSuggestions,
    enabled: needsPerson || needsTitle,
    staleTime: 5 * 60_000,
  });
  const people = hints.data?.people ?? [];
  const titles = hints.data?.titles ?? [];
  const typedPerson = person.trim();
  const matches = matchPeople(typedPerson, people);
  // Caught before the request, and only once the roster is actually known — warning on an empty list
  // would flag every name while the fetch was still in flight.
  const unmatchedPerson =
    people.length > 0 && typedPerson.length > 0 && matches.length !== 1;

  // The library picker for "read as a user". Its own query so a broken Plex connection costs this
  // control and not the panel — the field falls back to free text below.
  const libraries = useQuery({
    queryKey: queryKeys.supportLibraries,
    queryFn: api.supportLibraries,
    enabled: check.needs === "read-as",
    staleTime: 5 * 60_000,
  });
  const sections = libraries.data?.libraries ?? [];
  const sectionType = endpoint === "watched-movies" ? "movie" : "show";
  const sectionOptions = sections.filter((lib) => lib.type === sectionType);
  // A library picked for the other kind of question is no longer offered, so it isn't asked about.
  // With no list to offer, the typed key stands.
  const chosenSection =
    sections.length === 0 ||
    sectionOptions.some((lib) => String(lib.key) === section)
      ? section
      : "";

  const ready =
    (!needsTitle || title.trim().length > 0) &&
    (!requiresPerson || typedPerson.length > 0) &&
    // The server refuses a watched-* read with no library (400), so don't let the click happen.
    (check.needs !== "read-as" ||
      !endpoint.startsWith("watched-") ||
      chosenSection.length > 0);

  const submit = () => {
    const [match] = matches;
    const asked: CheckArgs = {
      title: title.trim(),
      person: matches.length === 1 && match ? match.slug : typedPerson,
      endpoint,
      section: chosenSection,
    };
    // The same question keeps the same query key, so it has to be asked again by hand.
    if (JSON.stringify(asked) === JSON.stringify(args)) void result.refetch();
    else setArgs(asked);
  };

  return (
    <section
      id={panelId(check.id)}
      className="flex scroll-mt-6 flex-col gap-3 rounded-lg border border-border bg-card p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{check.label}</h2>
        <div className="flex flex-wrap items-center gap-2">
          {check.needs === "nothing" && data !== null ? (
            <CheckAgainButton
              fetching={result.isFetching}
              onClick={() => void result.refetch()}
            />
          ) : null}
          {typeof data?.text === "string" ? (
            <CopyButton text={data.text} label={SUPPORT_COPY_LABEL} failedLabel={SELECT_INSTEAD_LABEL} />
          ) : null}
        </div>
      </div>

      {/* Without these lists the fields still take typing, but a failed read has to say so. */}
      {hints.isError && (
        <MutationAlert error={hints.error} fallback="Couldn’t list names and titles. You can still type them." onRetry={() => void hints.refetch()} />
      )}
      {libraries.isError && (
        <MutationAlert error={libraries.error} fallback="Couldn’t list your libraries. You can type a library key." onRetry={() => void libraries.refetch()} />
      )}

      {check.needs !== "nothing" ? (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          {needsPerson ? (
            <div className="flex min-w-52 flex-1 flex-col gap-1.5">
              <Label htmlFor={`${check.id}-person`}>
                Plex username
                {!requiresPerson && (
                  <span className="ml-1 font-normal text-muted-foreground">
                    (optional, leave blank for the whole server)
                  </span>
                )}
              </Label>
              {/* A real `<datalist>`, not a bespoke dropdown: typing a couple of characters filters
                  it, the keyboard works, and there is no "did I spell it right" step. A username
                  typed from memory is the commonest way one of these checks returns nothing. */}
              <Input
                id={`${check.id}-person`}
                list={`${check.id}-person-options`}
                value={person}
                autoComplete="off"
                placeholder={
                  people[0] ? `e.g. ${people[0].slug}` : "start typing a name"
                }
                onChange={(event) => setPerson(event.target.value)}
              />
              <datalist id={`${check.id}-person-options`}>
                {people.map((u) => (
                  <option key={u.slug} value={u.slug}>
                    {u.display_name && u.display_name !== u.slug
                      ? `${u.display_name} (${u.slug})`
                      : u.slug}
                  </option>
                ))}
              </datalist>
              {unmatchedPerson ? (
                <p className="text-xs text-warning">
                  {matches.length === 0
                    ? `No one on this server is called “${typedPerson}”.`
                    : `More than one person is called “${typedPerson}”.`}{" "}
                  Pick from the list.
                </p>
              ) : null}
            </div>
          ) : null}
          {needsTitle ? (
            <div className="flex min-w-52 flex-1 flex-col gap-1.5">
              <Label htmlFor={`${check.id}-title`}>Title</Label>
              {/* Suggestions come from what has actually been recommended or watched, so the list is
                  the titles a question could plausibly be about. Still free text — the lookup is a
                  substring match, and a title nobody has touched yet is a legitimate thing to ask. */}
              <Input
                id={`${check.id}-title`}
                list={`${check.id}-title-options`}
                value={title}
                autoComplete="off"
                placeholder="type a few letters"
                onChange={(event) => setTitle(event.target.value)}
              />
              <datalist id={`${check.id}-title-options`}>
                {titles.map((t) => (
                  <option key={t} value={t} />
                ))}
              </datalist>
            </div>
          ) : null}
          {check.needs === "read-as" ? (
            <>
              <div className="flex min-w-40 flex-col gap-1.5">
                <Label htmlFor={`${check.id}-endpoint`}>What to ask</Label>
                <Select
                  id={`${check.id}-endpoint`}
                  value={endpoint}
                  onChange={(event) => setEndpoint(event.target.value)}
                >
                  <option value="libraries">Their libraries</option>
                  <option value="watched-movies">Movies they've watched</option>
                  <option value="watched-shows">Shows they've watched</option>
                  <option value="home-rows">Their Home screen</option>
                </Select>
              </div>
              {endpoint.startsWith("watched-") ? (
                <div className="flex min-w-44 flex-col gap-1.5">
                  <Label htmlFor={`${check.id}-section`}>Library</Label>
                  {/* Named libraries, not a key. Asking for "e.g. 1" required knowing a Plex section
                      key, which nobody does — and the server rejects a wrong one, so the field was a
                      guessing game. Filtered to the right KIND for the question too: asking for
                      watched films in a TV library returns an empty answer that reads like a finding. */}
                  {sections.length > 0 ? (
                    <Select
                      id={`${check.id}-section`}
                      value={chosenSection}
                      onChange={(event) => setSection(event.target.value)}
                    >
                      <option value="">Choose a library…</option>
                      {sectionOptions.map((lib) => (
                        <option key={lib.key} value={lib.key}>
                          {lib.title}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <Input
                      id={`${check.id}-section`}
                      value={section}
                      placeholder="library key, e.g. 1"
                      onChange={(event) => setSection(event.target.value)}
                    />
                  )}
                </div>
              ) : null}
            </>
          ) : null}
          <Button type="submit" disabled={!ready} loading={result.isFetching}>
            {!result.isFetching && (
              <Search aria-hidden="true" />
            )}
            Check
          </Button>
        </form>
      ) : null}

      {result.isLoading && args !== null ? (
        <Skeleton role="status" aria-label="Checking" className="h-20 bg-elevated" />
      ) : null}
      {/* A failure is a finding too, and until now it was the one thing on this page you could not
          copy: "Copy for support" hangs off `data.text`, which a failed check has none of — so the
          exact moment a maintainer most wants the message, there was nothing to put on a clipboard. */}
      {result.isError ? (
        <>
          <ErrorPanel
            error={result.error}
            fallback="Couldn’t run that check. Try again."
            onRetry={() => void result.refetch()}
          />
          <div>
            <CopyButton
              label="Copy this failure"
              failedLabel={SELECT_INSTEAD_LABEL}
              text={`${check.label}\n${apiErrorMessage(result.error, "Couldn’t run that check. Try again.")}`}
            />
          </div>
        </>
      ) : null}
      {verdict ? <Verdict bad={verdict.bad}>{verdict.text}</Verdict> : null}
      {typeof data?.text === "string" ? (
        <>
          <p className="text-xs text-muted-foreground">
            This is what “Copy for support” puts on your clipboard:
          </p>
          <pre className="max-h-96 overflow-auto rounded-md border border-border bg-elevated p-3 font-mono text-xs leading-relaxed">
            {data.text}
          </pre>
        </>
      ) : null}
    </section>
  );
}

function HealthStrip() {
  const health = useQuery<SupportHealth>({
    queryKey: queryKeys.supportHealth,
    queryFn: api.supportHealth,
    // It probes a live PMS and reads "last run" — both of which move while you sit here fixing
    // something. With no refetch at all, the first thing on the page froze at whatever was true
    // when it loaded, and there was no button to ask it again either.
    staleTime: 15_000,
  });

  if (health.isLoading) {
    return <Skeleton role="status" aria-label="Running checks" className="h-28" />;
  }
  if (health.isError) {
    return (
      <ErrorPanel
        error={health.error}
        fallback="Couldn’t run the checks. Try again."
        onRetry={() => void health.refetch()}
      />
    );
  }

  const checks = health.data?.checks ?? [];
  const bad = checks.filter((c) => !c.ok);

  return (
    <section className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Health</h2>
        <div className="flex flex-wrap items-center gap-2">
          <CheckAgainButton
            fetching={health.isFetching}
            onClick={() => void health.refetch()}
          />
          {health.data?.text ? (
            <CopyButton text={health.data.text} label={SUPPORT_COPY_LABEL} />
          ) : null}
        </div>
      </div>
      <Verdict bad={bad.length > 0}>
        {bad.length
          ? `${bad.length} of ${checks.length} checks need attention: ${bad.map((c) => c.name).join(", ")}.`
          : "Everything Shortlist depends on is working."}
      </Verdict>
      <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {checks.map((check) => (
          <li
            key={check.name}
            className={cn(
              "flex flex-col gap-0.5 rounded-md border p-2",
              check.ok ? "border-border bg-elevated" : "border-destructive/40",
            )}
          >
            <span className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              {check.ok ? (
                <Check className="h-3 w-3 text-success" aria-hidden="true" />
              ) : (
                <X
                  className="h-3 w-3 text-destructive-text"
                  aria-hidden="true"
                />
              )}
              {check.name}
            </span>
            <span className="text-sm">{check.detail}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The last step: turn what the checks found into a report someone can act on. The report names the
 *  people on the server and a GitHub issue is public, so the page says to review it before posting. */
function ReportSection({
  needChecks,
}: {
  /** Switches on the checks that the summary and the download read. Null when the server can't be reached. */
  needChecks: (() => Promise<void>) | null;
}) {
  const version = useVersion();

  return (
    <section className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4">
      <div className="flex flex-col gap-0.5">
        <h2 className="text-sm font-semibold">Still stuck?</h2>
        {/* Two doors, and the sentence has to sort people into the right one BEFORE they click. Everyone
            who reaches the bottom of this page is stuck, but only some of them are looking at a bug. The
            rest are looking at Shortlist working as designed, and would file that as a bug if it were the
            only button. The second one names GitHub, or it reads as Ask Shortlist. */}
        <p className="text-sm text-muted-foreground">
          Report a bug if something is broken, and paste the summary into it. Ask on GitHub if you're not sure.
        </p>
      </div>

      <div className="flex flex-wrap gap-2">
        <Button asChild variant="outline">
          <a
            href={newBugReportUrl(version.data)}
            target="_blank"
            rel="noopener noreferrer"
          >
            <Bug aria-hidden="true" />
            Report a bug on GitHub
          </a>
        </Button>
        {/* Switching on the checks, building the report (a 500) and the clipboard write can each fail.
            useCopy surfaces any of them as an error state rather than a silently dead button. */}
        {needChecks && (
          <>
            <CopyButton
              size="default"
              text={() => needChecks().then(api.getSupportBundle)}
              label="Copy the summary"
              copiedLabel="Copied. Paste it into the issue."
              pendingLabel="Building the report…"
              failedLabel="Couldn't copy. Use the download instead."
            />
            <DownloadButton
              url={api.supportReportZipUrl()}
              filename="shortlist-report.zip"
              before={needChecks}
            >
              Download everything (with logs)
            </DownloadButton>
          </>
        )}
        <Button asChild variant="outline">
          <a href={DISCUSSIONS_URL} target="_blank" rel="noopener noreferrer">
            <MessagesSquare aria-hidden="true" />
            Ask on GitHub
          </a>
        </Button>
      </div>

      <p className="text-xs text-muted-foreground">
        Can someone see a row or data that isn&rsquo;t theirs? Don&rsquo;t open a public issue.{" "}
        <PrivateReportLink />.
      </p>

      {/* Specific about what IS and ISN'T in there, and honest that it is best effort. "No passwords
          or tokens" was true and misleading — it sat next to a button that posts publicly, so someone
          reading it would reasonably conclude the whole thing was safe to publish and paste without
          looking. A promise this text cannot keep is worse than no promise: the machine id survived
          three rounds of exactly that confidence before an audit of a real report found it.

          Split into three, with the thing to DO first. It was one ~100-word paragraph doing four
          jobs, and the only instruction in it — skim before posting — sat in the middle where it
          read as background. */}
      {needChecks && (
        <div className="flex flex-col gap-1.5 text-xs text-muted-foreground">
          <p>
            <strong className="font-medium text-foreground">
              Review before posting publicly.
            </strong>{" "}
            Passwords, tokens, API keys, IP addresses and your server&rsquo;s
            machine id are masked in the report and the logs (a URL becomes{" "}
            <code className="font-mono">http://&lt;host&gt;:32400</code>). Logs are free text, so masking may miss something.
          </p>
          <p>
            It includes library names, titles and Plex usernames. Attach it as a file if a paste gets cut off. The download adds the full logs.
          </p>
        </div>
      )}
    </section>
  );
}

import { plural } from "@/lib/format";
import { emptyRowSentence, type EmptyReason } from "@/lib/people/empty-row";
import { resolveRowName } from "@/lib/runs/run-rows";

/** A check's finding: whether it is a fault, and the sentence that says so. */
export type Verdict = { bad: boolean; text: string };

type CheckData = Record<string, unknown>;

/** Typed readers over a check's untyped result: a list of strings, and a list's length. */
function readers(data: CheckData) {
  const list = (key: string): string[] => (Array.isArray(data[key]) ? (data[key] as string[]) : []);
  const count = (key: string): number => (Array.isArray(data[key]) ? (data[key] as unknown[]).length : 0);
  return { list, count };
}

function verdictTitle(data: CheckData): Verdict | null {
  const { list } = readers(data);
  // `flagged_detail` names the TITLE as well as the person. A search is a substring match, so it
  // can span a whole franchise — "was given this title" would be ambiguous about which.
  const detail = list("flagged_detail");
  const capped = data.capped
    ? " Only the first matches were read, so narrow the search to be sure."
    : "";
  return detail.length
    ? {
        bad: true,
        text: `Watched before it was delivered to a row set to show nothing they've watched: ${detail.join(", ")}.${capped}`,
      }
    : {
        bad: false,
        text: `Nothing unexpected. Everyone given a matching title is allowed to see it.${capped}`,
      };
}

/** Why a library never read is not stated as a fault: the server cannot tell an unshared library from a refused read. */
const UNSHARED_OR_FAILING = "That is expected if it isn't shared with them. If it is, reads are failing.";

function verdictPerson(data: CheckData): Verdict | null {
  const { list, count } = readers(data);
  // The library list comes from Plex, so without it "never read" can only under-report.
  if (data.error) {
    return { bad: true, text: `Couldn't read your libraries from Plex, so some may be missing here. ${String(data.error)}` };
  }
  const never = list("never_read").length;
  if (never === 0) return { bad: false, text: "Every library is readable for this person." };
  if (never === count("libraries")) {
    return {
      bad: true,
      text: "Shortlist has never been able to read any library for this person, so their watches are not counted.",
    };
  }
  return {
    bad: false,
    text: `Shortlist has never read ${never === 1 ? "one library" : `${never} libraries`} for this person. ${UNSHARED_OR_FAILING}`,
  };
}

function verdictConnection(data: CheckData): Verdict | null {
  // `error` is a failed read from plex.tv or from Plex, and either one leaves this check half done.
  if (data.error) {
    return { bad: true, text: `Couldn't check everyone's access. ${String(data.error)}` };
  }
  const { list } = readers(data);
  const users = (Array.isArray(data.users) ? data.users : []) as {
    user: string;
    libraries_read?: unknown[];
    never_read?: unknown[];
  }[];
  // `problems` is who has no share token. Someone with no library ever read is just as unreadable.
  const noToken = list("problems");
  const nothingRead = users
    .filter((u) => u.never_read?.length && !u.libraries_read?.length && !noToken.includes(u.user))
    .map((u) => u.user);
  const broken = [...noToken, ...nothingRead];
  if (broken.length) return { bad: true, text: `Not fully readable: ${broken.join(", ")}.` };
  const unread = list("unread");
  return unread.length
    ? { bad: false, text: `A library has never been read for: ${unread.join(", ")}. ${UNSHARED_OR_FAILING}` }
    : { bad: false, text: "Everyone's history is readable." };
}

function verdictDrift(data: CheckData): Verdict | null {
  const { count } = readers(data);
  if (data.error) return { bad: true, text: String(data.error) };
  // Ours by title marker but not by label: the rows are there and only their labels are gone, so the
  // "missing" count below would be wrong about them.
  const unlabelled = Number(data.marked_count ?? 0) - Number(data.plex_count ?? 0);
  if (unlabelled > 0) {
    return {
      bad: true,
      text: `${plural(unlabelled, "collection")} of ours ${unlabelled === 1 ? "has lost its" : "have lost their"} label, so Plex cannot hide ${unlabelled === 1 ? "it" : "them"}. The rows are still on Plex.`,
    };
  }
  const missing = count("missing_on_plex");
  const orphans = count("orphans_on_plex");
  return missing || orphans
    ? {
        bad: true,
        text: `${plural(missing, "row")} missing from Plex, ${plural(orphans, "unexpected collection")} on it.`,
      }
    : {
        bad: false,
        text: "Rows on Plex match what Shortlist recorded.",
      };
}

function verdictSettingsHistory(data: CheckData): Verdict | null {
  return data.change_after_last_build
    ? {
        bad: true,
        text: "A settings change has not reached every row yet.",
      }
    : {
        bad: false,
        text: "No setting changes are waiting for a build.",
      };
}

function verdictJobs(data: CheckData): Verdict | null {
  return Number(data.failed ?? 0) > 0
    ? {
        bad: true,
        text: `${plural(Number(data.failed), "background job")} failed.`,
      }
    : { bad: false, text: "No failed background work." };
}

function verdictDatabase(data: CheckData): Verdict | null {
  const { list } = readers(data);
  const missing = list("missing_tables");
  return missing.length
    ? { bad: true, text: `The database is missing: ${missing.join(", ")}.` }
    : {
        bad: false,
        text: `Database schema is up to date (${String(data.head)}).`,
      };
}

function verdictMissing(data: CheckData): Verdict | null {
  return data.verdict ? { bad: !data.in_row, text: String(data.verdict) } : null;
}

function verdictSharing(data: CheckData): Verdict | null {
  const { list } = readers(data);
  if (data.error) return { bad: true, text: String(data.error) };
  // Without the rows there is nothing to measure the filters against, so `missing_excludes_for` is empty
  // for every account. The same goes for an empty account list: neither is an all-clear.
  if (data.rows_error) {
    return {
      bad: true,
      text: `Couldn't read your rows from Plex, so the share filters can't be checked against them. ${String(data.rows_error)}`,
    };
  }
  const accounts = (Array.isArray(data.accounts) ? data.accounts : []) as {
    user?: string;
    manage_sharing?: boolean;
  }[];
  if (accounts.length === 0) {
    return { bad: true, text: "No Plex accounts came back from plex.tv, so nothing could be checked." };
  }
  if (Array.isArray(data.rows_on_plex) && data.rows_on_plex.length === 0) {
    return { bad: false, text: "No per-person rows exist on Plex yet, so there is nothing to hide." };
  }
  // The highest-stakes verdict on the page: someone can see a row that is not theirs.
  const leaking = list("missing_excludes_for");
  if (leaking.length) {
    return {
      bad: true,
      text: `${leaking.join(", ")} can see at least one row that isn't theirs. Run Shortlist again to re-apply the share filters, then check here again.`,
    };
  }
  const leftAlone = accounts.filter((account) => account.manage_sharing === false).map((account) => account.user);
  return {
    bad: false,
    text: leftAlone.length
      ? `Every account Shortlist manages hides every other person's row. Set to be left alone: ${leftAlone.join(", ")}. The text below says what that means for them.`
      : "Every row is hidden from everyone it does not belong to.",
  };
}

function verdictSurfaces(data: CheckData): Verdict | null {
  const { count } = readers(data);
  if (data.error) return { bad: true, text: String(data.error) };
  const home = count("on_owner_home");
  const shelf = count("on_owner_shelf");
  const unlabelled = count("unlabelled");
  // An UNLABELLED row of ours is the worst finding this check has, and it was being read past
  // entirely: no `label!=` exclude can hide a row that carries no label, so it is visible to
  // everyone, and `sweep_broken_rows` deletes it as an orphan. The server already calls it a
  // BUG in the copy text below — the banner above it must not say the opposite.
  const ours = count("rows");
  if (unlabelled) {
    // Rule 4's own lesson, applied to the reading rather than to a delete: if NOT ONE of our
    // rows reads as labelled, that is a label read that failed, not a server full of orphans.
    // Reporting it as N separate leaks would send someone hunting rows that are probably fine.
    return unlabelled === ours && ours > 1
      ? {
          bad: true,
          text: `None of your ${ours} rows reads as labelled. That is almost certainly a failed read from Plex. Check the connection and run this again.`,
        }
      : {
          bad: true,
          text: `${unlabelled} of your collections ${unlabelled === 1 ? "has" : "have"} no label, so Plex cannot hide ${unlabelled === 1 ? "it" : "them"} from anyone. A run relabels and re-hides ${unlabelled === 1 ? "it" : "them"}. The copy text below lists ${unlabelled === 1 ? "it" : "them"}.`,
        };
  }
  // An empty answer is not proof (plex-safety rule 4). `owned_row_surfaces` attaches an `error`
  // to a row whose hub read raised and emits NO surface flags for it, so a server where every
  // read failed produces exactly the same empty `on_owner_home` as a server where nothing is
  // wrong. Saying "everything is where it should be" off the back of reads that never happened
  // is the one thing this check must never do.
  const rows = (Array.isArray(data.rows) ? data.rows : []) as {
    error?: string;
  }[];
  const unread = rows.filter((row) => row.error).length;
  if (unread) {
    return {
      bad: true,
      text: `${unread} of ${plural(rows.length, "row")} could not be read from Plex, so this cannot say where they are showing. Fix the connection and check again.`,
    };
  }
  if (home) {
    return {
      bad: true,
      text: `${plural(home, "row")} belonging to someone else ${home === 1 ? "is" : "are"} on your own Home screen. That is wrong. The copy text below lists them.`,
    };
  }
  // A CONSEQUENCE, not a fault: the Recommended shelf is one flag per collection and the owner
  // has no filter, so a row shown on friends' library shelves lands on the owner's too. The fix
  // is a settings change, which is why this reads as an explanation.
  if (shelf) {
    return {
      bad: false,
      text: `Nothing on your Home screen that should not be there. ${plural(shelf, "row")} of other people's ${shelf === 1 ? "shows" : "show"} on your Recommended shelf. That is a Plex limitation. Turn off shelf placement to remove ${shelf === 1 ? "it" : "them"}.`,
    };
  }
  return {
    bad: false,
    text: "Every row shows where it should, including on your own Home screen.",
  };
}

function verdictLibraries(data: CheckData): Verdict | null {
  const { count } = readers(data);
  if (data.error) return { bad: true, text: String(data.error) };
  const found = count("libraries");
  return found
    ? {
        bad: false,
        text: `Shortlist can see ${plural(found, "library", "libraries")}.`,
      }
    : {
        bad: true,
        text: "Shortlist can see no libraries, so it has nothing to recommend from.",
      };
}

function verdictRows(data: CheckData): Verdict | null {
  const rows = (Array.isArray(data.rows) ? data.rows : []) as {
    enabled?: boolean;
  }[];
  const on = rows.filter((row) => row.enabled).length;
  return rows.length === 0
    ? {
        bad: true,
        text: "There are no rows at all, so nothing can be built.",
      }
    : on === 0
      ? {
          bad: true,
          text: `${rows.length === 1 ? "Your only row is" : `All ${rows.length} rows are`} switched off, so no run will build anything.`,
        }
      : {
          bad: false,
          text: `${on} of ${plural(rows.length, "row")} ${rows.length === 1 ? "is" : "are"} on. Each setting shows the value in use. "global" is inherited, "row" is an override.`,
        };
}

function verdictRowSchedule(data: CheckData): Verdict | null {
  // The single most common "it's broken" that isn't: the setting IS applied, the row simply has
  // not rebuilt since. Which is why this states the wait rather than just tabulating dates.
  const rows = (Array.isArray(data.rows) ? data.rows : []) as {
    slug?: string;
    enabled?: boolean;
    due?: boolean;
    never_built?: boolean;
    idle_hold_days?: number;
    rebuild_every_days?: number;
  }[];
  const live = rows.filter((row) => row.enabled);
  const never = live.filter((row) => row.never_built).map((r) => r.slug);
  const waiting = live.filter((row) => !row.never_built && !row.due);
  if (live.length === 0)
    return { bad: true, text: "No row is switched on." };
  if (never.length) {
    return {
      bad: true,
      text: `${never.join(", ")} ${never.length === 1 ? "has" : "have"} never been built, so nothing set on ${never.length === 1 ? "it" : "them"} has reached Plex. Run it from Rows.`,
    };
  }
  // "Due" stops meaning "will rebuild" once a hold is set: a due row belonging to someone who
  // has watched nothing waits anyway. Promising the change has landed would send the operator
  // away from the one thing actually holding their row.
  // The server's own `live_hold` predicate. `idle_hold_days > 0` alone is not enough: a hold at
  // or below the cadence, or on a frozen row, can never fire — and the block rendered directly
  // below this line says so, so claiming a row "may still be held" contradicts it on screen.
  const held = live.some(
    (row) =>
      (row.idle_hold_days ?? 0) > (row.rebuild_every_days ?? 0) &&
      (row.rebuild_every_days ?? 0) > 0,
  )
    ? " A row whose person has watched nothing since it was built may still be held. The hold column says which."
    : "";
  return waiting.length
    ? {
        bad: false,
        text: `${plural(waiting.length, "row is", "rows are")} not due to refresh yet. A change to which titles a row holds still rebuilds it on its next run; anything else waits. The table below gives each row’s next refresh.${held}`,
      }
    : {
        bad: false,
        text: `Every row is due to refresh, so the next run picks up your changes.${held}`,
      };
}

function verdictFunnel(data: CheckData): Verdict | null {
  const stages = (Array.isArray(data.stages) ? data.stages : []) as {
    pool?: string;
    pooled?: number;
    partial?: boolean;
  }[];
  const delivered = Number(data.delivered ?? 0);
  const emptyRows = (Array.isArray(data.empty_rows) ? data.empty_rows : []) as { name: string; reason: EmptyReason }[];
  const person = String(data.person ?? "this person");
  const nothing = emptyRows
    .map((row) => ` ${emptyRowSentence(resolveRowName(row.name, { user: String(data.row_user ?? person) }), row.reason, person)}`)
    .join("");
  if (!data.run_id) {
    return {
      bad: true,
      text: "This person has never had a row built, so there is no funnel to walk. Run a row for them first.",
    };
  }
  if (stages.length === 0) {
    return {
      bad: true,
      text: `Their last run recorded no candidates, so the row could only be empty. ${plural(delivered, "title")} ${delivered === 1 ? "was" : "were"} delivered.${nothing}`,
    };
  }
  // `pooled` counts the titles the run's trace kept, and `partial` says a source returned more than that.
  const recorded = plural(stages.reduce((n, s) => n + Number(s.pooled ?? 0), 0), "candidate");
  const sample = stages.some((s) => s.partial) ? " Only a sample is recorded, so sources returned more." : "";
  return {
    bad: delivered === 0 || emptyRows.length > 0,
    text:
      delivered === 0
        ? `${recorded} recorded, none reached the row. The counts below show where they dropped out.${sample}${nothing}`
        : `${recorded} recorded, ${delivered} delivered.${sample}${nothing}`,
  };
}

function verdictAi(data: CheckData): Verdict | null {
  if (data.error) return { bad: true, text: String(data.error) };
  const provider = String(data.provider ?? "none");
  if (provider === "none") {
    return {
      bad: false,
      text: "No AI curator is set. Picks come from ranking alone.",
    };
  }
  if (!data.run_id) {
    return {
      bad: true,
      text: `${provider} is set, but nothing has been built for this person yet, so it has not been asked anything.`,
    };
  }
  const tokens = Number(data.llm_tokens ?? 0);
  return tokens === 0
    ? {
        bad: true,
        text: `${provider} is set but spent no tokens on this person's last run, so it was never called.`,
      }
    : {
        bad: false,
        text: `${provider} ran for this person and spent ${plural(tokens, "token")}. The per-step breakdown is below.`,
      };
}

function verdictPick(data: CheckData): Verdict | null {
  const { count } = readers(data);
  const picks = count("picks");
  if (picks) {
    return {
      bad: false,
      text: `Found in ${plural(picks, "row")} for this person. The title it came from and the source are below.`,
    };
  }
  // Deliveries that have since left their row, newest first.
  const past = (Array.isArray(data.past) ? data.past : []) as { title: string; row: string; until: string }[];
  const last = past[0];
  return last
    ? { bad: false, text: `${last.title} was in ${last.row} until ${last.until}. It isn't in their rows now.` }
    : {
        bad: true,
        text: "This person was never given that title. Use “Why a title is not in a row” instead.",
      };
}

function verdictErrors(data: CheckData): Verdict | null {
  const lines = (Array.isArray(data.lines) ? data.lines : []) as {
    level?: string;
  }[];
  // WARNING is not a fault — a healthy server logs them. Only an ERROR earns the red panel, or
  // every install would open on a scary red box saying nothing is wrong.
  const errors = lines.filter((l) =>
    String(l.level ?? "").startsWith("ERROR"),
  ).length;
  const total = Number(data.total_matched ?? lines.length);
  if (total === 0) {
    return {
      bad: false,
      text: "No warnings or errors in the recent log.",
    };
  }
  return errors
    ? {
        bad: true,
        text: `${plural(errors, "error")} in the recent log, out of ${plural(total, "line")} at WARNING or above.`,
      }
    : {
        bad: false,
        text: `${plural(total, "warning")} and no errors.`,
      };
}

function verdictRuns(data: CheckData): Verdict | null {
  const runs = (Array.isArray(data.runs) ? data.runs : []) as {
    id?: number;
    status?: string;
    failed?: unknown[];
  }[];
  if (runs.length === 0) {
    return {
      bad: true,
      text: "Nothing has been built yet. Run all rows from Runs, then come back.",
    };
  }
  const broken = runs.filter((r) => r.status === "error");
  const people = runs.reduce((n, r) => n + (r.failed?.length ?? 0), 0);
  if (broken.length) {
    return {
      bad: true,
      text: `${broken.length} of the last ${plural(runs.length, "run")} failed outright.`,
    };
  }
  return people
    ? {
        bad: true,
        text: `Every recent run finished, but ${plural(people, "person was", "people were")} skipped with an error. They are named below.`,
      }
    : {
        bad: false,
        text: `The last ${plural(runs.length, "run")} finished with no failures.`,
      };
}

function verdictClocks(data: CheckData): Verdict | null {
  const { count } = readers(data);
  const offset = Number(data.offset_hours ?? 0);
  const tz = String(data.tz ?? "");
  const fires = count("scheduled");
  // Worth stating out loud whatever the answer: every timestamp in the database is UTC while
  // every line in the log is local, and reading one as the other inverts the order of events.
  const where = tz
    ? `${tz} (UTC${offset >= 0 ? "+" : ""}${offset})`
    : `UTC${offset >= 0 ? "+" : ""}${offset}`;
  return fires
    ? {
        bad: false,
        text: `This server runs on ${where}, and ${plural(fires, "scheduled job is", "scheduled jobs are")} due at the times below. The database stores UTC, so a log line and a database timestamp for the same event are ${plural(Math.abs(offset), "hour")} apart.`,
      }
    : {
        bad: true,
        text: `This server runs on ${where}, but nothing is scheduled, so nothing will run on its own.`,
      };
}

function verdictConfig(data: CheckData): Verdict | null {
  const settings = (Array.isArray(data.settings) ? data.settings : []) as {
    key?: string;
    env_set?: boolean;
    has_value?: boolean;
  }[];
  // The whole point of this check: an env var that no longer decides anything, still set, still
  // believed. Naming those is the finding; the rest of the table is reference.
  const ignored = settings
    .filter((s) => s.env_set && s.has_value)
    .map((s) => s.key);
  return ignored.length
    ? {
        bad: false,
        text: `${plural(ignored.length, "setting is", "settings are")} set by both an environment variable and the database. The database wins and the variable changes nothing: ${ignored.slice(0, 6).join(", ")}${ignored.length > 6 ? "…" : ""}.`,
      }
    : {
        bad: false,
        text: "Every setting comes from the database. No environment variable overrides one.",
      };
}

function verdictTimeline(data: CheckData): Verdict | null {
  const { count } = readers(data);
  const entries = count("entries");
  return entries
    ? {
        bad: false,
        text: `${plural(entries, "thing")} happened, newest first, in your local time.`,
      }
    : {
        bad: true,
        text: "Nothing is recorded: no runs, no jobs, no changes.",
      };
}

function verdictReadAs(data: CheckData): Verdict | null {
  const code = Number(data.status_code ?? 0);
  // The server sends 0 when the request got no reply, with the reason as the body.
  if (!code) return { bad: true, text: "Plex gave no answer to this person's own token. The reason is below." };
  return code >= 400
    ? {
        bad: true,
        text: `Plex answered HTTP ${code} to this person's own token. This is why their history may be missing.`,
      }
    : {
        bad: false,
        text: `Plex answered HTTP ${code} to this person's own token. Their raw reply is below.`,
      };
}

/**
 * The verdict sentence for a result, derived from the fields the server already flags.
 *
 * Each sentence is worked out here from the fields a check returns, separately from the copy text the
 * server renders. A branch added to one has to be added to the other, or the two disagree.
 */
const VERDICTS: Record<string, (data: CheckData) => Verdict | null> = {
  "title": verdictTitle,
  "person": verdictPerson,
  "connection": verdictConnection,
  "drift": verdictDrift,
  "settings-history": verdictSettingsHistory,
  "jobs": verdictJobs,
  "database": verdictDatabase,
  "missing": verdictMissing,
  "sharing": verdictSharing,
  "surfaces": verdictSurfaces,
  "libraries": verdictLibraries,
  "rows": verdictRows,
  "row-schedule": verdictRowSchedule,
  "funnel": verdictFunnel,
  "ai": verdictAi,
  "pick": verdictPick,
  "errors": verdictErrors,
  "runs": verdictRuns,
  "clocks": verdictClocks,
  "config": verdictConfig,
  "timeline": verdictTimeline,
  "read-as": verdictReadAs,
};

export const VERDICT_CHECKS = Object.keys(VERDICTS);

export function verdictFor(id: string, data: CheckData): Verdict | null {
  return VERDICTS[id]?.(data) ?? null;
}

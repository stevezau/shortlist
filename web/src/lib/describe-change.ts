/**
 * One audit event, said in a sentence: the Activity page's "Changes on Plex" and "Errors" tabs.
 *
 * Every write Shortlist makes to Plex or plex.tv leaves an `events` row whose `message` is the
 * writer's own structured diff (plex-safety rule 10). The keys differ per scope, so this file is the
 * one place that knows each shape — read from the emitter, named beside each case. A scope it does not
 * know still renders: its name, and a one-line summary of the message.
 *
 * Filter rules inside a sentence are wrapped in backticks (`label!=shortlist_kid`) so the table can set
 * them in the code face; everything else is plain text.
 */
import { capitalise, joinList, plural } from "@/lib/format";
import { PLACEHOLDER_SPLIT } from "@/lib/placeholders";
import { nameList } from "@/lib/runs/run-privacy";
import { resolveRowName } from "@/lib/runs/run-rows";
import type { AuditEvent } from "@/lib/types";

export interface ChangeDescription {
  /** The person, row or account the change was made to. */
  who: string;
  /** Which part of it: a collection title, a library, "Share filter". */
  what: string;
  /** What happened, or for a dry run what would have. */
  change: string;
}

/** Display names the page already has, so a sentence can say "Movie night" rather than its slug. */
export interface NameLookup {
  row?: (slug: string) => string | undefined;
  person?: (slug: string) => string | undefined;
  /** What `{user}` is in that person's row titles. */
  personOnRows?: (slug: string) => string | undefined;
  /** The theme events name their row and person by database id. */
  rowById?: (id: number) => string | undefined;
  personById?: (id: number) => string | undefined;
}

/**
 * real / dry run come from the message's own `dry_run`. "setting" is the one `collection.poster` shape
 * that changed only the stored setting. "unrecorded" is a scope that writes no `dry_run` at all
 * (renames, the restriction repair) — saying "Real" there would be a guess.
 */
export type ChangeMode = "real" | "dry" | "setting" | "unrecorded";

type Message = Record<string, unknown>;

const MAX_SUMMARY = 160;

/** What a `run.demote` entry's `reason` code means (pipeline.py `converge_phase`). */
const DEMOTE_REASONS: Record<string, string> = {
  paused: "its person is paused",
  shared_row_switched_off: "the shared row is switched off",
  unknown_owner: "nobody Shortlist knows owns it",
  on_owner_home: "it was on your own Home",
};

/** The row-edit scopes that remove collections (rows/changes.py `plan_row_changes`, api/collections.py), by cause. */
const REMOVAL_CAUSES: Record<string, string> = {
  "collection.build": "Changed how it's built",
  "collection.audience": "People taken out of its audience",
  "collection.disable": "Switched off",
  "collection.libraries": "Left some libraries",
  "collection.delete": "Row deleted",
  "collection.cleanup": "Removed from Plex now",
  "user.row_override.mute": "Muted for one person",
};

const RENAME_CAUSES: Record<string, string> = {
  "collection.rename": "Renamed",
  "settings.rename": "Name changed in Settings",
  "settings.language": "Language changed",
  "user.nickname": "Name changed",
};

/** `PosterOut.mode`, as the poster the owner chose. */
const POSTER_MODES: Record<string, string> = {
  "": "Plex's own artwork",
  ai: "an AI-made poster",
  generate: "a generated poster",
  text: "a text poster",
  upload: "an uploaded image",
};

const SHARED_PREFIX = "shared_";
const LABEL_PREFIX = "shortlist_";
const HELPER_PREFIX = "freed-name helper:";

// --- reading the open map --------------------------------------------------------------------------

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function num(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

function records(value: unknown): Message[] {
  return Array.isArray(value) ? value.filter((v): v is Message => typeof v === "object" && v !== null) : [];
}

function record(value: unknown): Message {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Message) : {};
}

// --- wording ---------------------------------------------------------------------------------------

function unique(items: string[]): string[] {
  return [...new Set(items.filter(Boolean))];
}

// --- one helper per message shape -----------------------------------------------------------------

/** `CollectionDiff.__dict__` (engine/models.py) — what delivery changed on one row. "" for none. */
function diffSentence(diff: Message, dry: boolean): string {
  const added = strings(diff.added).length;
  const removed = strings(diff.removed).length;
  const deleted = strings(diff.deleted);
  const duplicates = strings(diff.duplicates_removed).length;
  const created = diff.created === true;
  // A Plex-sorted row can change only what its rule filters, which adds and removes nothing.
  const filter = str(diff.filter_change);
  if (dry) {
    const parts = [
      added ? `add ${plural(added, "title")}` : "",
      removed ? `remove ${plural(removed, "title")}` : "",
      created ? "create the collection" : "",
      deleted.length ? `delete ${nameList(deleted)}` : "",
      duplicates ? `remove ${plural(duplicates, "leftover copy", "leftover copies")}` : "",
      filter ? `set the row to ${filter}` : "",
    ].filter(Boolean);
    return parts.length ? `Would ${joinList(parts)}` : "";
  }
  const parts = [
    added ? `+${plural(added, "title")}` : "",
    removed ? `−${plural(removed, "title")}` : "",
    created ? "collection created" : "",
    deleted.length ? `deleted ${nameList(deleted)}` : "",
    duplicates ? `${plural(duplicates, "leftover copy", "leftover copies")} removed` : "",
    filter ? `row set to ${filter}` : "",
  ].filter(Boolean);
  return capitalise(parts.join(", "));
}

function rowFailed(message: Message): boolean {
  return message.status === "error" || str(message.error) !== "";
}

/**
 * One share-filter string as a set of single rules, `label!=shortlist_kid` each.
 *
 * Conditions are joined by `&` (Plex Web) or `|` (plexapi), and a condition's values by `,` or plexapi's
 * `%2C` (tests/fixtures/plextv_combined_filters.json) — so splitting on all four is what lets a
 * before/after pair name only the rule that actually changed, whichever writer last touched the account.
 */
function filterRules(filter: string): Set<string> {
  const rules = new Set<string>();
  for (const condition of filter.split(/[&|]/)) {
    const match = /^\s*([A-Za-z.]+)\s*(!=|=)(.*)$/.exec(condition);
    if (!match) continue;
    const [, field, op, values = ""] = match;
    for (const raw of values.split(/,|%2C/i)) {
      let value = raw.trim();
      try {
        value = decodeURIComponent(value.replace(/\+/g, " "));
      } catch {
        // A stray `%` is the owner's literal text; show it as written.
      }
      if (value) rules.add(`${field}${op}${value}`);
    }
  }
  return rules;
}

const GROUP_RULE = /^label!?=shortlistgroup_/i;

/** The rules a pass added or removed, with the group labels pulled out: they come 7 at a time and read as a count. */
function filterDelta(fields: Message): { added: string[]; removed: string[]; groupsAdded: number; groupsRemoved: number } {
  const added: string[] = [];
  const removed: string[] = [];
  for (const pair of Object.values(fields)) {
    const { before, after } = record(pair);
    const was = filterRules(str(before));
    const now = filterRules(str(after));
    for (const rule of now) if (!was.has(rule)) added.push(rule);
    for (const rule of was) if (!now.has(rule)) removed.push(rule);
  }
  const people = (rules: string[]) => unique(rules).filter((rule) => !GROUP_RULE.test(rule));
  const groups = (rules: string[]) => unique(rules).filter((rule) => GROUP_RULE.test(rule)).length;
  return {
    added: people(added),
    removed: people(removed),
    groupsAdded: groups(added),
    groupsRemoved: groups(removed),
  };
}

const code = (rules: string[]) => joinList(rules.map((rule) => `\`${rule}\``));

const groupPhrase = (count: number) => plural(count, "group label");

/** One share filter write: a merge, or for `step` trim / trim_undo what a trim took out or put back. */
function shareFilterSentence(message: Message, dry: boolean): string {
  const { added, removed, groupsAdded, groupsRemoved } = filterDelta(record(message.fields));
  const step = str(message.step);
  const addedParts = [added.length ? code(added) : "", groupsAdded ? groupPhrase(groupsAdded) : ""].filter(Boolean);
  const removedParts = [removed.length ? code(removed) : "", groupsRemoved ? groupPhrase(groupsRemoved) : ""].filter(
    Boolean,
  );
  const addedText = joinList(addedParts);
  const removedText = joinList(removedParts);
  if (step === "trim") {
    if (dry) return `Would remove ${removedText || "nothing"} from the share filter, which the group labels already cover`;
    return `Share filter trimmed: ${removedText || "nothing"} removed, the group labels already cover ${removed.length === 1 ? "it" : "them"}`;
  }
  if (step === "trim_undo_failed") {
    return "A private row was still visible after the trim and the share filter could not be put back. Check this person's share filter on plex.tv, or run Shortlist again.";
  }
  if (step === "trim_undo") {
    const back = addedText || "the removed rules";
    return dry ? `Would put ${back} back in the share filter` : `Trim undone, a private row was still visible: ${back} put back`;
  }
  if (dry) {
    if (addedParts.length && removedParts.length) return `Would add ${addedText} and remove ${removedText}`;
    if (addedParts.length) return `Would merge ${addedText} into the share filter`;
    if (removedParts.length) return `Would remove ${removedText} from the share filter`;
    return "Would rewrite the share filter with the same rules";
  }
  const parts = [addedParts.length ? `${addedText} added` : "", removedParts.length ? `${removedText} removed` : ""].filter(
    Boolean,
  );
  return parts.length ? `Share filter merged: ${parts.join(", ")}` : "Share filter rewritten with the same rules";
}

/** `run.group_labels` (services/write_audit.py `audit_group_labels`): one label write on a batch of rows, or a code clash. */
function groupLabelsChange(message: Message, dry: boolean): ChangeDescription {
  const action = str(message.action);
  const library = str(message.section_key) ? `Library ${str(message.section_key)}` : "";
  const rows = plural(Array.isArray(message.rating_keys) ? message.rating_keys.length : 0, "row");
  const error = str(message.error);
  const label = str(message.label);
  let change: string;
  if (action === "conflict") {
    change = `${nameList(strings(message.slugs).map((slug) => slug.replace(/^shortlist_/, "")))} carry the same group code`;
    return { who: "Privacy labels", what: "All libraries", change };
  }
  if (action === "create_sentinel" || action === "delete_sentinel") {
    const created = action === "create_sentinel";
    change = error
      ? couldnt(
          `${created ? "create" : "remove"} the privacy check collection`,
          error,
          created ? RUN_AGAIN : "If it is still in Plex's Collections tab, delete it there.",
        )
      : `${dry ? (created ? "Would create the privacy check collection" : "Would remove the privacy check collection") : created ? "Privacy check collection created" : "Privacy check collection removed"}`;
    return { who: "Privacy labels", what: library, change };
  }
  const added = action === "add";
  if (error) change = couldnt(`${added ? "add" : "remove"} ${label} ${added ? "to" : "from"} ${rows}`, error, RUN_AGAIN);
  else if (dry) change = `Would ${added ? "add" : "remove"} ${label} ${added ? "to" : "from"} ${rows}`;
  else change = `${added ? "Added" : "Removed"} ${label} ${added ? "to" : "from"} ${rows}`;
  return { who: "Privacy labels", what: library, change };
}

const RUN_AGAIN = "Run Shortlist again, and check its logs if this keeps happening.";

/** A failed group-label step: what failed, the engine's error without its exception class, and what to do. */
function couldnt(what: string, error: string, advice: string): string {
  return `Couldn't ${what}: ${error.replace(/^\w+(Error|Exception): /, "").replace(/\.$/, "")}. ${advice}`;
}

/** `run.privacy_check`: what a run's privacy verification found. */
function privacyCheckChange(message: Message, dry: boolean): ChangeDescription {
  const verified = Object.keys(record(message.verified)).length;
  const cleared = Array.isArray(message.cleared) ? message.cleared.length : 0;
  const skipped = Object.keys(record(message.skipped)).length;
  const parts = [
    verified ? `${dry ? "Would confirm" : "Confirmed"} the group labels hide rows for ${plural(verified, "account")}` : "",
    cleared ? `${plural(cleared, "earlier confirmation")} reset` : "",
    skipped ? `${plural(skipped, "account")} ${skipped === 1 ? "keeps its" : "keep their"} per-person exclusions` : "",
    message.flushed === true && !dry ? "Plex was asked to reload the share filters" : "",
  ].filter(Boolean);
  return { who: "Privacy check", what: "Share filters", change: capitalise(parts.join("; ") || "Nothing to check") };
}

/** `run.hub_order` / `shelf.order` (services/write_audit.py `audit_hub_orderings`). */
function shelfOrder(message: Message, dry: boolean): ChangeDescription {
  const moved = strings(message.moved).length;
  const rows = plural(moved, "row");
  let change: string;
  if (dry) change = `Would place ${rows} on the shelf`;
  else if (message.verified === false) change = `Asked Plex to place ${rows}, but Plex did not apply that order`;
  else {
    // `repositioned` counts every hub the pass moved, ours and other tools'; more than ours means other
    // tools' rows were shifted to seat ours — keeping their order relative to each other (rule 4).
    const othersMoved = num(message.repositioned) > moved;
    change = `Shelf order set: ${rows} placed${othersMoved ? ", other tools' rows kept in their order" : ""}`;
  }
  return { who: "Recommended shelf", what: str(message.library), change };
}

function shelfUnplaced(message: Message): ChangeDescription {
  const anchor = str(message.anchor);
  const reason = str(message.reason) || "Plex refused the position";
  return {
    who: str(message.row) || "Recommended shelf",
    what: str(message.library),
    change: message.nothing_built
      ? "Nothing to place yet: the row hasn't been built in this library"
      : `Not placed on the shelf: ${reason}${anchor ? ` (${anchor})` : ""}`,
  };
}

function requestsSentence(message: Message, dry: boolean): string {
  const outcomes = records(message.outcomes);
  const titlesWith = (status: string) => outcomes.filter((o) => o.status === status).map((o) => str(o.title));
  // `waiting`, not `queued`: queued also counts titles already requested or already in the library,
  // which wait nowhere. An event from before `waiting` existed says nothing rather than guess.
  const waiting = num(message.waiting);
  // An add the app refused or never received failed too; it is only safe to send again.
  const failed = ["error", "skipped_not_sent", "skipped_refused"].flatMap(titlesWith).length;
  const asked = titlesWith(dry ? "would_request" : "requested");
  const askedCount = asked.length || num(message.sent);
  const parts = [
    askedCount ? `${dry ? "Would request" : "Requested"} ${asked.length ? nameList(asked) : plural(askedCount, "title")}` : "",
    waiting ? `${plural(waiting, "title")} waiting in Requests` : "",
    failed ? `${plural(failed, "request")} failed` : "",
  ].filter(Boolean);
  return parts.length ? capitalise(parts.join("; ")) : "Nothing requested";
}

function removalSentence(message: Message, dry: boolean): string {
  const removed = strings(message.removed);
  const error = str(message.error);
  if (error) return `Couldn't finish: ${error}${removed.length ? `. Removed first: ${nameList(removed)}` : ""}`;
  if (!removed.length) return "Nothing on Plex to remove";
  return `${dry ? "Would remove from Plex" : "Removed from Plex"}: ${nameList(removed)}`;
}

/** `rows.visibility` (jobs.py `_rows_visibility`): `scheduled` are the row slugs, `collections` what was re-promoted. */
function scheduleSentence(message: Message, dry: boolean): string {
  const error = str(message.error);
  const collections = num(message.collections);
  if (error) return `Couldn't finish: ${error}. Collections updated first: ${collections}`;
  if (dry) return `Would apply today's schedule to ${plural(strings(message.scheduled).length, "row")}`;
  return `Today's schedule applied to ${plural(collections, "collection")}`;
}

/** `TransferReport.as_dict()` (services/people/watching_account.py), with `error` added when the writes were interrupted. */
function watchHistorySentence(message: Message, dry: boolean): string {
  const planned = num(message.planned);
  if (dry) return `Would make ${plural(planned, "change")}`;
  const made = `${num(message.applied)} of ${plural(planned, "change")} made`;
  const error = str(message.error);
  if (error) return `Stopped partway (${error}): ${made}`;
  const shortfalls = [
    num(message.failed) ? `${num(message.failed)} failed` : "",
    num(message.unreachable) ? `${num(message.unreachable)} in libraries that account can't see` : "",
    num(message.verify_mismatched) ? `${num(message.verify_mismatched)} still different after checking` : "",
    strings(message.errors)[0] ?? "",
  ];
  return [made, ...shortfalls].filter(Boolean).join("; ");
}

/** A copy or undo that did not fully land logs no `error`, only these counts. */
function watchHistoryShort(message: Message): boolean {
  return num(message.failed) > 0 || num(message.verify_mismatched) > 0 || strings(message.errors).length > 0;
}

function renameSentence(message: Message): string {
  const renames = records(message.renames);
  const done = renames.filter((r) => r.next_run !== true);
  const later = renames.length - done.length;
  const error = str(message.error);
  const first = done[0];
  const arrow = first ? `“${str(first.old)}” → “${str(first.new)}”` : "";
  const parts: string[] = [];
  if (done.length === 1 && first) {
    const libraries = strings(first.libraries);
    parts.push(`${arrow}${libraries.length ? ` in ${joinList(libraries)}` : ""}`);
  } else if (done.length > 1) {
    parts.push(`Renamed ${done.length} collections, e.g. ${arrow}`);
  }
  if (later) parts.push(`${later} ${later === 1 ? "is" : "are"} retitled on ${later === 1 ? "its" : "their"} next run`);
  if (error) parts.push(`couldn't rename everything: ${error}`);
  return parts.length ? capitalise(parts.join("; ")) : "Nothing on Plex needed renaming";
}

function uninstallSummary(message: Message, dry: boolean): string {
  const restored = num(message.filters_restored);
  const deleted = strings(message.collections_deleted).length;
  const disabled = num(message.rows_disabled);
  const failed = records(message.filters_failed).length;
  // A delete that raised may still have reached Plex, so it is neither deleted nor kept.
  const unconfirmed = records(message.collections_unconfirmed).map((c) => str(c.title));
  const unreachable = records(message.filters_unreachable).length;
  const done = dry
    ? `Would ${joinList([
        `restore ${plural(restored, "share filter")}`,
        `delete ${plural(deleted, "collection")}`,
        `switch off ${plural(disabled, "row")}`,
      ])}`
    : `${joinList([
        `${plural(restored, "share filter")} restored`,
        `${plural(deleted, "collection")} deleted`,
        `${plural(disabled, "row")} switched off`,
      ])}`;
  const problems = [
    unconfirmed.length ? `may not have deleted ${joinList(unconfirmed)}` : "",
    failed ? `${plural(failed, "share filter")} couldn't be restored` : "",
    unreachable ? `${plural(unreachable, "account")} couldn't be reached` : "",
    str(message.stopped_by) ? `stopped partway: ${str(message.stopped_by)}` : "",
  ].filter(Boolean);
  return [done, ...problems].join("; ");
}

/** The fallback for a scope this file does not know: `key: value` pairs, one line. */
function summarise(message: Message): string {
  const parts = Object.entries(message)
    .filter(([key]) => key !== "run_id" && key !== "dry_run")
    .map(([key, value]) => {
      if (Array.isArray(value)) return `${key}: ${plural(value.length, "item")}`;
      if (typeof value === "object" && value !== null) return `${key}: {…}`;
      return `${key}: ${String(value)}`;
    });
  const text = parts.join(", ");
  return text.length > MAX_SUMMARY ? `${text.slice(0, MAX_SUMMARY - 1)}…` : text;
}

// --- the public functions --------------------------------------------------------------------------

/**
 * Who a change was made to, which part of them, and what changed — for one audit event.
 *
 * Args:
 *   event: One row of `GET /api/events/log`.
 *   names: Optional lookups for display names; without them rows and people show as their slugs.
 *
 * Returns:
 *   The three strings the table shows. `change` wraps filter rules in backticks.
 */
export function describeChange(event: AuditEvent, names: NameLookup = {}): ChangeDescription {
  const { who, what, change } = describeAsRecorded(event, names);
  const m = event.message;
  const person = str(m.user) || str(m.username);
  const known = { library: str(m.library), user: person ? (names.personOnRows?.(person) ?? names.person?.(person) ?? person) : "their" };
  // A writer can record a row by its name as configured, so any field may still hold a placeholder.
  const filled = (text: string) =>
    text.split(PLACEHOLDER_SPLIT).length > 1 ? resolveRowName(text, known) : text;
  return { who: filled(who), what: filled(what), change: filled(change) };
}

/** `describeChange` with the names exactly as the writer recorded them. */
function describeAsRecorded(event: AuditEvent, names: NameLookup): ChangeDescription {
  const m = event.message;
  const dry = m.dry_run === true;
  const rowName = (slug: string) => names.row?.(slug) ?? slug;
  const personName = (slug: string) => names.person?.(slug) ?? slug;
  const rowById = (id: number) => names.rowById?.(id) ?? "An AI row";

  switch (event.scope) {
    case "run.user": {
      // runs/persistence.py `_persist_user_report` — one per person per run.
      const diff = record(m.diff);
      const change = rowFailed(m)
        ? `Failed: ${str(m.error) || "the run reported an error"}`
        : diffSentence(diff, dry) || "Nothing changed on Plex";
      return { who: personName(str(m.user)), what: str(diff.collection_title) || "Their row", change };
    }
    case "run.shared": {
      // runs/persistence.py `_emit_shared_row_event` — `row` is the report slug, `shared_<row slug>`.
      const diff = record(m.diff);
      const slug = str(m.row).startsWith(SHARED_PREFIX) ? str(m.row).slice(SHARED_PREFIX.length) : str(m.row);
      const reason = str(m.reason);
      const change = rowFailed(m)
        ? `Failed: ${str(m.error) || "the run reported an error"}`
        : diffSentence(diff, dry) || (reason ? `Built nothing: ${reason}` : "Nothing changed on Plex");
      return { who: str(diff.collection_title) || rowName(slug), what: "Shared row", change };
    }
    case "run.sweep": {
      // services/write_audit.py `_write_audit` — `deleted` is {user slug: [titles]}; helper keys are not rows.
      const deleted = record(m.deleted);
      const people = Object.keys(deleted).filter((key) => !key.startsWith(HELPER_PREFIX));
      const helpers = Object.keys(deleted)
        .filter((key) => key.startsWith(HELPER_PREFIX))
        .flatMap((key) => strings(deleted[key])).length;
      const titles = people.flatMap((key) => strings(deleted[key]));
      const rows = titles.length
        ? `${plural(titles.length, "row")} no share filter could hide: ${nameList(titles)}`
        : "";
      const helperText = helpers ? `${plural(helpers, "leftover helper collection")}` : "";
      const what = [rows, helperText].filter(Boolean).join(", and ");
      return {
        who: people.length ? nameList(people.map(personName)) : "Leftover helpers",
        what: "Swept before delivery",
        change: `${dry ? "Would delete" : "Deleted"} ${what}`,
      };
    }
    case "run.orphan_delete": {
      // services/write_audit.py `_write_audit` — collections whose label names nobody Shortlist knows.
      const deleted = records(m.deleted);
      return {
        who: "Rows nobody owns",
        what: joinList(unique(deleted.map((d) => str(d.library)))),
        change: `${dry ? "Would delete" : "Deleted"} ${plural(deleted.length, "collection")} whose person is no longer on the server: ${nameList(deleted.map((d) => str(d.title)))}`,
      };
    }
    case "run.demote": {
      // services/write_audit.py `_write_audit` — each entry names its row by label, `shortlist_<slug>`.
      const demoted = records(m.demoted);
      const people = unique(
        demoted.map((d) => str(d.label)).map((label) => (label.startsWith(LABEL_PREFIX) ? label.slice(LABEL_PREFIX.length) : label)),
      );
      const reasons = unique(demoted.map((d) => str(d.reason)));
      const why = reasons.length === 1 && reasons[0] ? DEMOTE_REASONS[reasons[0]] : undefined;
      return {
        who: nameList(people.map(personName)),
        what: joinList(unique(demoted.map((d) => str(d.library)))),
        change: `${dry ? "Would take off Home" : "Taken off Home"}: ${nameList(demoted.map((d) => str(d.title)))}${why ? ` (${why})` : ""}`,
      };
    }
    case "run.group_labels":
      return groupLabelsChange(m, dry);
    case "run.privacy_check":
      return privacyCheckChange(m, dry);
    case "run.privacy_sync":
      // services/write_audit.py `_write_audit` — one per account whose filter was written; before/after per field.
      // Trims and their undos arrive on the same scope from `audit_group_labels`, with a `step`.
      return { who: str(m.username), what: "Share filter", change: shareFilterSentence(m, dry) };
    case "run.hub_order":
    case "shelf.order":
      return shelfOrder(m, dry);
    case "run.hub_unplaced":
    case "shelf.unplaced":
      return shelfUnplaced(m);
    case "run.requests":
      // runs/persistence.py `_emit_request_events` — one per run that queued or sent anything.
      return { who: "Requests", what: `${plural(num(m.considered), "title")} considered`, change: requestsSentence(m, dry) };
    case "collection.poster": {
      const who = rowName(str(m.slug));
      if (!("poster_reset" in m)) {
        // api/collections.py `upload_poster_image`, rows/editing.py `apply_row_patch` — only the stored setting changed.
        const poster = POSTER_MODES[str(m.mode)] ?? str(m.mode);
        return { who, what: "Poster setting", change: `Poster setting saved as ${poster}` };
      }
      // collection_reconcile.py `run_poster_reset` — the custom poster dropped, so Plex's own artwork goes back on.
      const reset = strings(m.poster_reset);
      const error = str(m.error);
      const change = error
        ? `Couldn't reset the poster: ${error}`
        : reset.length
          ? `${dry ? "Would reset the poster" : "Poster reset"} to Plex's own artwork in ${joinList(reset)}`
          : "No collection on Plex needed its poster reset";
      return { who, what: "Poster", change };
    }
    case "collection.build":
    case "collection.audience":
    case "collection.disable":
    case "collection.libraries":
    case "collection.delete":
    case "collection.cleanup":
    case "user.row_override.mute":
      // collection_reconcile.py `run_reconcile`, jobs.py `_row_reconcile` — the scope is the cause the caller passed in.
      return { who: rowName(str(m.slug)), what: REMOVAL_CAUSES[event.scope] ?? "", change: removalSentence(m, dry) };
    case "collection.rename":
    case "settings.rename":
    case "settings.language":
    case "user.nickname": {
      // collection_reconcile.py `run_row_rename_from_plex` — for a name change the person is the subject, not the row.
      const first = records(m.renames)[0];
      const who =
        event.scope === "user.nickname" && first
          ? str(first.display_name) || personName(str(first.user))
          : rowName(str(m.slug));
      return { who, what: RENAME_CAUSES[event.scope] ?? "", change: renameSentence(m) };
    }
    case "trailers.turn_on": {
      // services/trailers/setup.py `turn_on`, also how the libraries are changed. `libraries` is names by media.
      const names = Object.values(record(m.libraries)).map(str).filter(Boolean);
      return { who: "Titles to ask for", what: "", change: names.length ? `On, in ${names.join(" and ")}` : "Turned on" };
    }
    case "trailers.turn_off":
      return { who: "Titles to ask for", what: "", change: "Turned off" };
    case "trailers.folder": {
      // trailers/prepare.py `_ready_libraries` (added) and removal.py `leave_libraries` (removed).
      const folder = `\`${str(m.added) || str(m.removed)}\``;
      const [done, tried] = m.added ? ["added", "add"] : ["removed", "remove"];
      const change = dry
        ? `Clips folder would be ${done}: ${folder}`
        : m.verified === false
          ? `Tried to ${tried} the clips folder ${folder}, but Plex didn’t confirm it`
          : `Clips folder ${done}: ${folder}`;
      return { who: str(m.library), what: "Library", change };
    }
    case "trailers.overseerr":
      // services/trailers/overseerr.py `put_right`.
      return {
        who: str(m.title),
        what: "Overseerr",
        change: dry
          ? "Would be put back to not available: Overseerr counted its clip as a film you have"
          : "Overseerr counted its clip as a film you have, so it was put back to not available",
      };
    case "trailers.release":
      // trailers/removal.py `settle`: Plex merged the clip into the real title, which gets its details back.
      return {
        who: str(m.title),
        what: "Clip",
        change:
          m.verified === false
            ? "Tried to remove the clip’s dates from the title in its place, but Plex didn’t confirm it"
            : "The title in the clip’s place got its own dates back",
      };
    case "trailers.add":
      return {
        who: str(m.title),
        what: "Clip",
        change: dry
          ? "Would be added"
          : m.verified === false
            ? "Tried to set the clip’s dates and label, but Plex didn’t confirm it"
            : "Added",
      };
    case "trailers.remove":
      return { who: str(m.title), what: "Clip", change: dry ? "Would be removed" : "Removed" };
    case "trailers.reword":
      return { who: str(m.title), what: "Clip", change: dry ? "Clip wording would change" : "Clip wording changed" };
    case "trailers.unwatch":
      return {
        who: str(m.username),
        what: str(m.title),
        change: dry
          ? "Clip would be marked unwatched"
          : m.verified === false
            ? "Tried to mark the clip unwatched, but Plex didn’t confirm it"
            : "Clip marked unwatched",
      };
    case "rows.visibility":
      return {
        who: nameList(strings(m.scheduled).map(rowName)),
        what: "Day and season schedule",
        change: scheduleSentence(m, dry),
      };
    case "watching_account.transfer":
      return { who: "Watching account", what: "Watch history copied", change: watchHistorySentence(m, dry) };
    case "watching_account.undo":
      return { who: "Watching account", what: "Copy undone", change: watchHistorySentence(m, dry) };
    case "user.disable.cleanup": {
      // jobs.py `_user_cleanup` — a person switched off: their rows come down.
      const removed = strings(m.removed);
      const change = removed.length
        ? `${dry ? "Would remove from Plex" : "Rows removed from Plex"}: ${nameList(removed)}`
        : "No rows on Plex to remove";
      return { who: personName(str(m.user)), what: "Turned off", change };
    }
    case "user.pause.hide": {
      // jobs.py `_user_hide` — pausing demotes every surface; the collections and labels stay.
      const hidden = num(m.hidden);
      const change = !hidden
        ? "Nothing was showing"
        : dry
          ? `Would take ${plural(hidden, "row")} off Home and Recommended`
          : `${plural(hidden, "row")} taken off Home and Recommended; the collections stay on Plex`;
      return { who: personName(str(m.user)), what: "Paused", change };
    }
    case "user.unpause.restore": {
      // jobs.py `_user_restore` — `restored` counts the rows put back.
      const restored = num(m.restored);
      const change = !restored
        ? "No rows to put back"
        : dry
          ? `Would put ${plural(restored, "row")} back`
          : `${plural(restored, "row")} put back`;
      return { who: personName(str(m.user)), what: "Resumed", change };
    }
    case "uninstall.user": {
      // api/system.py `uninstall` — `user` is the Plex username. Two shapes: written, or written but unverified.
      const change =
        m.verified === false
          ? `Restore not confirmed: ${str(m.error) || "plex.tv did not read back the new filter"}`
          : dry
            ? "Would take Shortlist's entries out of the share filter"
            : "Shortlist's entries taken out of the share filter";
      return { who: str(m.user), what: "Uninstall", change };
    }
    case "system.uninstall":
      // api/system.py `uninstall` — the whole-server summary of an uninstall.
      return { who: "Whole server", what: "Uninstall", change: uninstallSummary(m, dry) };
    case "privacy.restriction_restored":
      // audit.py `audit_restored_restrictions` (#116) — a `|` the pre-#116 merge wrote had switched the owner's own restriction off.
      return { who: str(m.username), what: "Share filter", change: "Repaired: the restriction you set in Plex applies again" };
    case "user.departed.refused": {
      // user_sync.py `_refusal_event` — `half` is which of the two things it declined to do.
      const declined = str(m.half) === "disable" ? "switch anyone off" : "mark anyone as gone";
      return {
        who: "People sync",
        what: plural(strings(m.users).length, "person", "people"),
        change: `plex.tv listed far fewer accounts than usual, so Shortlist did not ${declined}. Remove anyone who has really left on the Users page.`,
      };
    }
    case "theme.rotate": {
      // theme_rotation.py — `failed` could not write a theme; `discarded` dropped a written one whose title clashed.
      const what = m.action === "discarded" ? "The next theme was discarded" : "A theme change failed";
      return {
        who: rowById(num(m.collection_id)),
        what: names.personById?.(num(m.user_id)) ?? "",
        change: str(m.detail) ? `${what}: ${str(m.detail)}` : what,
      };
    }
    case "agent.list": {
      // services/agents/lists.py `_audit` — only a failed or capped list is an error; `had_list` is what is left.
      const forOne = typeof m.user_id === "number";
      const person = forOne ? names.personById?.(num(m.user_id)) : undefined;
      const had = m.had_list !== false;
      const left = forOne
        ? had ? "They keep the list they had." : "They have no list for this row yet."
        : had ? "The row keeps the list it had." : "The row has no list yet.";
      return {
        who: rowById(num(m.collection_id)),
        what: person ? `for ${person}` : "",
        change: `${str(m.detail) || "The list could not be made."} ${left}`,
      };
    }
    case "theme.topped_up":
      // theme_rotation.py `_top_up` — the one extra ask when a theme's list runs low.
      return { who: rowById(num(m.collection_id)), what: "Theme top-up", change: "Adding titles to the theme failed" };
    case "backup.restore_failed": {
      // main.py `_RESTORE_AUDIT`
      const backup = str(m.backup);
      return {
        who: "Backup restore",
        what: backup,
        change: "Restoring the backup failed, so the previous database is still in use",
      };
    }
    case "requests.failed": {
      // runs/persistence.py — the request pass raised.
      const detail = str(m.detail);
      const failed = "The request pass failed, so nothing was sent to your download apps";
      return { who: "Requests", what: "", change: detail ? `${failed}: ${detail}` : failed };
    }
    case "run.promote_after_restart": {
      // jobs.py `_run_promote` — `users` are the people whose rows a restart left hidden.
      const restored = num(m.restored);
      const shown = dry ? `Would show ${plural(restored, "row")}` : `${plural(restored, "row")} shown`;
      return {
        who: nameList(strings(m.users).map(personName)),
        what: "Shown after a restart",
        change: restored ? shown : "No rows to show",
      };
    }
    default:
      return { who: event.scope, what: "", change: summarise(m) };
  }
}

/** Whether the change was real, a dry run, a setting only, or does not say. */
export function changeMode(event: AuditEvent): ChangeMode {
  const m = event.message;
  if (m.dry_run === true) return "dry";
  if (m.dry_run === false) return "real";
  if (event.scope === "collection.poster" && !("poster_reset" in m)) return "setting";
  return "unrecorded";
}

/**
 * Whether the change failed, or did not take: an error level or message, or a write Plex did not keep.
 * A dry run wrote nothing, so there is nothing for it to have verified.
 */
export function changeFailed(event: AuditEvent): boolean {
  const m = event.message;
  return (
    event.level === "error" ||
    str(m.error) !== "" ||
    (m.verified === false && m.dry_run !== true) ||
    records(m.filters_failed).length > 0 ||
    (event.scope.startsWith("watching_account.") && m.dry_run !== true && watchHistoryShort(m))
  );
}

/** The run this change was part of; null for a job's pass or an edit made in the app. */
export function changeRunId(event: AuditEvent): number | null {
  const runId = event.message.run_id;
  return typeof runId === "number" ? runId : null;
}

/**
 * A person's or shared row's run record that wrote nothing to Plex. Every person gets a `run.user`
 * event every run, so on a server of forty people most nights are mostly these; the table counts them
 * rather than listing them. A failure is never one of these.
 */
export function isNoOpChange(event: AuditEvent): boolean {
  if (event.scope !== "run.user" && event.scope !== "run.shared") return false;
  if (changeFailed(event)) return false;
  return diffSentence(record(event.message.diff), false) === "";
}

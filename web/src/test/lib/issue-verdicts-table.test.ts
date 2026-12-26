/**
 * One row per check and outcome: the sentence the page states must be good or bad as the server's
 * result says. The results are untyped, so field names here are copied from the routes in
 * `shortlist/server/api/support.py`.
 */

import { describe, expect, it } from "vitest";

import { VERDICT_CHECKS, verdictFor } from "@/lib/issue-verdicts";

type Case = [name: string, check: string, data: Record<string, unknown>, bad: boolean, says: RegExp];

const sharing = {
  accounts: [{ user: "sam_test", slug: "sam_test", missing: [], manage_sharing: true }],
  missing_excludes_for: [],
  rows_on_plex: ["shortlist_sam_test"],
  rows_error: null,
  error: null,
};
const drift = { plex_count: 3, marked_count: 3, missing_on_plex: [], orphans_on_plex: [], error: null };
const surfaces = { rows: [], on_owner_home: [], on_owner_shelf: [], unlabelled: [], error: null };
const row = { slug: "picked", enabled: true, never_built: false, due: true, idle_hold_days: 0, rebuild_every_days: 7 };
const ai = { provider: "anthropic", run_id: 4, llm_tokens: 1200 };
const run = { id: 4, status: "ok", failed: [] };

const CASES: Case[] = [
  ["a flagged title", "title", { flagged_detail: ["sam_test (Teacup)"], capped: false }, true, /sam_test \(Teacup\)/],
  ["no flagged title", "title", { flagged_detail: [], capped: false }, false, /Nothing unexpected/],
  ["a capped title search", "title", { flagged_detail: [], capped: true }, false, /Only the first matches/],
  ["no library read", "person", { libraries: [{}], never_read: ["Films"] }, true, /never been able to read any library/],
  ["one of two libraries unread", "person", { libraries: [{}, {}], never_read: ["Films"] }, false, /never read one library/],
  ["every library read", "person", { never_read: [] }, false, /readable/],
  ["a person unreadable", "connection", { users: [{ user: "sam_test", has_token: false }], problems: ["sam_test"] }, true, /^Not fully readable: sam_test/],
  [
    "a person with one library unread",
    "connection",
    { users: [{ user: "sam_test", has_token: true, libraries_read: ["TV"], never_read: ["Films"] }], unread: ["sam_test"] },
    false,
    /never been read for: sam_test/,
  ],
  ["everyone readable", "connection", { users: [] }, false, /readable/],
  ["Plex unreachable for drift", "drift", { ...drift, error: "Plex isn't connected." }, true, /isn't connected/],
  ["a row missing from Plex", "drift", { ...drift, missing_on_plex: [{}, {}] }, true, /2 row.*missing/],
  ["an extra collection", "drift", { ...drift, orphans_on_plex: [{}] }, true, /1 unexpected/],
  ["no drift", "drift", drift, false, /match/],
  ["a change not yet built", "settings-history", { change_after_last_build: true }, true, /not reached every row/],
  ["no change waiting", "settings-history", { change_after_last_build: false }, false, /No setting changes/],
  ["failed jobs", "jobs", { failed: 2 }, true, /^2 /],
  ["no failed jobs", "jobs", { failed: 0 }, false, /No failed/],
  ["a missing table", "database", { head: "0059", missing_tables: ["picks"] }, true, /picks/],
  ["a whole database", "database", { head: "0059", missing_tables: [] }, false, /0059/],
  ["why a title is missing", "missing", { verdict: "Never built." }, true, /Never built/],
  ["sharing unreadable", "sharing", { ...sharing, error: "plex.tv said no" }, true, /plex.tv said no/],
  ["a leaking account", "sharing", { ...sharing, missing_excludes_for: ["sam_test"] }, true, /sam_test can see/],
  ["every row hidden", "sharing", sharing, false, /hidden from/],
  ["surfaces unreadable", "surfaces", { ...surfaces, error: "Plex isn't connected." }, true, /isn't connected/],
  ["an unlabelled row", "surfaces", { ...surfaces, rows: [{}, {}], unlabelled: [{}] }, true, /no label/],
  ["every row unlabelled", "surfaces", { ...surfaces, rows: [{}, {}], unlabelled: [{}, {}] }, true, /failed read/],
  ["an unread row", "surfaces", { ...surfaces, rows: [{ error: "500" }, {}] }, true, /1 of 2 rows could not be read/],
  ["another's row on Home", "surfaces", { ...surfaces, on_owner_home: [{}] }, true, /your own Home screen/],
  ["another's row on the shelf", "surfaces", { ...surfaces, on_owner_shelf: [{}] }, false, /Recommended shelf/],
  ["rows where they belong", "surfaces", surfaces, false, /where it should/],
  ["libraries unreadable", "libraries", { libraries: [], error: "Plex isn't connected." }, true, /isn't connected/],
  ["libraries seen", "libraries", { libraries: [{}, {}], error: null }, false, /2 libraries/],
  ["no library", "libraries", { libraries: [], error: null }, true, /no libraries/],
  ["no rows", "rows", { rows: [] }, true, /no rows at all/],
  ["every row off", "rows", { rows: [{ enabled: false }, { enabled: false }] }, true, /^All 2 rows are switched off/],
  ["the only row off", "rows", { rows: [{ enabled: false }] }, true, /^Your only row is switched off/],
  ["one unread row of one", "surfaces", { ...surfaces, rows: [{ error: "500" }] }, true, /1 of 1 row could not be read/],
  ["a failed only run", "runs", { runs: [{ ...run, status: "error" }] }, true, /1 of the last 1 run failed/],
  ["some rows on", "rows", { rows: [{ enabled: true }, { enabled: false }] }, false, /1 of 2/],
  ["no row switched on", "row-schedule", { rows: [{ ...row, enabled: false }] }, true, /No row is switched on/],
  ["a row never built", "row-schedule", { rows: [{ ...row, never_built: true }] }, true, /picked .*never been built/],
  ["a row not due", "row-schedule", { rows: [{ ...row, due: false }] }, false, /not due/],
  ["every row due", "row-schedule", { rows: [row] }, false, /next run picks up/],
  ["a person never built", "funnel", { run_id: null, stages: [] }, true, /never had a row built/],
  ["a run with no candidates", "funnel", { run_id: 4, delivered: 0, stages: [] }, true, /no candidates/],
  ["nothing delivered", "funnel", { run_id: 4, delivered: 0, stages: [{ pooled: 40 }] }, true, /40 .*none/],
  ["titles delivered", "funnel", { run_id: 4, delivered: 12, stages: [{ pooled: 40 }] }, false, /40 .*12 delivered/],
  ["the AI check failed", "ai", { error: "bad key" }, true, /bad key/],
  ["no AI provider", "ai", { ...ai, provider: "none" }, false, /No AI curator/],
  ["AI never asked", "ai", { ...ai, run_id: null }, true, /has not been asked/],
  ["AI spent nothing", "ai", { ...ai, llm_tokens: 0 }, true, /never called/],
  ["AI ran", "ai", ai, false, /1,200 tokens/],
  ["a pick that has left its row", "pick", { picks: [], past: [{ title: "Teacup", row: "picked", until: "run #7" }] }, false, /until run #7/],
  ["a pick found", "pick", { picks: [{}], past: [] }, false, /Found in 1 row /],
  ["a title never given", "pick", { picks: [], past: [] }, true, /never given/],
  ["a quiet log", "errors", { lines: [], total_matched: 0 }, false, /No warnings or errors/],
  ["errors logged", "errors", { lines: [{ level: "ERROR" }, { level: "WARNING" }], total_matched: 2 }, true, /^1 error /],
  ["warnings only", "errors", { lines: [{ level: "WARNING" }], total_matched: 1 }, false, /1 warning and no errors/],
  ["no runs", "runs", { runs: [] }, true, /Nothing has been built/],
  ["a failed run", "runs", { runs: [{ ...run, status: "error" }, run] }, true, /1 of the last 2 runs failed/],
  ["people skipped", "runs", { runs: [{ ...run, failed: [{}] }] }, true, /1 person was skipped/],
  ["clean runs", "runs", { runs: [run, run] }, false, /2 runs finished with no failures/],
  ["jobs scheduled", "clocks", { tz: "UTC", offset_hours: 0, scheduled: [{}] }, false, /1 scheduled job is due/],
  ["a server one hour ahead", "clocks", { tz: "Europe/Paris", offset_hours: 1, scheduled: [{}] }, false, /\(UTC\+1\).* are 1 hour apart/],
  ["a server west of UTC", "clocks", { tz: "America/New_York", offset_hours: -5, scheduled: [{}] }, false, /\(UTC-5\).* are 5 hours apart/],
  ["nothing scheduled", "clocks", { tz: "UTC", offset_hours: 0, scheduled: [] }, true, /nothing is scheduled/],
  ["a variable that does nothing", "config", { settings: [{ key: "plex.url", env_set: true, has_value: true }] }, false, /plex\.url/],
  ["no variable in the way", "config", { settings: [{ key: "plex.url", env_set: false, has_value: true }] }, false, /No environment variable/],
  ["history recorded", "timeline", { entries: [{}, {}] }, false, /^2 things happened/],
  ["nothing recorded", "timeline", { entries: [] }, true, /Nothing is recorded/],
  ["Plex refusing the person", "read-as", { status_code: 401 }, true, /HTTP 401/],
  ["Plex answering the person", "read-as", { status_code: 200 }, false, /HTTP 200/],
];

describe("verdictFor", () => {
  it.each(CASES)("%s", (_name, check, data, bad, says) => {
    const verdict = verdictFor(check, data);

    expect(verdict?.bad).toBe(bad);
    expect(verdict?.text).toMatch(says);
  });

  it("has a case for every check it knows", () => {
    expect(new Set(CASES.map(([, check]) => check))).toEqual(new Set(VERDICT_CHECKS));
  });
});

/** One typed builder per report payload, so a row in a test carries every field the server sends. */
import type { DeletedRowHistory, EffectivenessReport, Job, JobResult, VersionInfo } from "@/lib/types";

export function reportPerson(patch: Partial<EffectivenessReport["per_user"][number]> = {}): EffectivenessReport["per_user"][number] {
  return {
    id: 1,
    username: "sarah",
    display_name: "Sarah",
    slug: "sarah",
    enabled: true,
    delivered: 0,
    watched: 0,
    finished: 0,
    ...patch,
  };
}

export function reportRow(patch: Partial<EffectivenessReport["per_row"][number]> = {}): EffectivenessReport["per_row"][number] {
  return {
    slug: "picked",
    section_key: "10",
    library: "Movies",
    name: "Picked for You",
    deleted: false,
    delivered: 0,
    watched: 0,
    finished: 0,
    ...patch,
  };
}

export function recentWatch(patch: Partial<EffectivenessReport["recent"][number]> = {}): EffectivenessReport["recent"][number] {
  return {
    user_id: 1,
    username: "sarah",
    display_name: "Sarah",
    title: "Dune",
    media_type: "movie",
    tmdb_id: 438631,
    rating_key: 7001,
    year: 2021,
    row: "✨ Picked for You",
    library: "Movies",
    seed_title: "Arrival",
    watched_at: "2026-09-01T10:00:00Z",
    finished_at: null,
    ...patch,
  };
}

export function deletedRow(patch: Partial<DeletedRowHistory> = {}): DeletedRowHistory {
  return { slug: "zz-claude-test", picks: 5, first_seen: null, last_seen: null, ...patch };
}

export function versionInfo(patch: Partial<VersionInfo> = {}): VersionInfo {
  return {
    current_version: "1.9.3",
    latest_version: null,
    update_available: false,
    install_type: "docker",
    git_branch: "",
    git_sha: "",
    ...patch,
  };
}

export function reportCoverage(patch: Partial<EffectivenessReport["coverage"]> = {}): EffectivenessReport["coverage"] {
  return {
    users_enabled: 10,
    users_total: 10,
    users_with_picks: 10,
    users_watched: 4,
    users_idle: 6,
    users_watched_delta: 0,
    rows_enabled: 1,
    ...patch,
  };
}

export function reportOverall(patch: Partial<EffectivenessReport["overall"]> = {}): EffectivenessReport["overall"] {
  return {
    delivered: 0,
    watched: 0,
    watched_prev: null,
    watched_delta: null,
    finished: 0,
    bounced: 0,
    dropped: 0,
    avg_days_to_watch: null,
    avg_days_to_watch_delta: null,
    // Matured, with nothing landed: a `rate` of null would mean "too early to say".
    landing: { delivered: 0, watched: 0, finished: 0, finished_rate: null, rate: 0, cohort_from: null, cohort_to: null, matured_days: 30 },
    viewing_share: { watched: 0, from_rows: 0, rate: null },
    ...patch,
  };
}

export function effectivenessReport(patch: Partial<EffectivenessReport> = {}): EffectivenessReport {
  return {
    window: "30",
    window_days: 30,
    since: null,
    first_pick: null,
    ever_watched: false,
    trend_unit: "day",
    watch_sync: { last: null, next: null, live_since: null, live_down_since: null },
    coverage: reportCoverage(),
    overall: reportOverall(),
    runs: { total: 0, in_window: 0, in_window_delta: null, last_finished: null, last_status: null, errors_last: 0 },
    requests: { sent: 0, pending: 0, watched_after_sent: 0, old_unwatched: 0 },
    top_titles: [],
    trend: [],
    per_user: [],
    per_row: [],
    recent: [],
    ...patch,
  };
}

export function jobRecord(patch: Partial<Job> = {}): Job {
  return {
    id: 1,
    kind: "sync.users",
    status: "done",
    attempts: 1,
    max_attempts: 3,
    detail: "",
    error: null,
    payload: {},
    result: {},
    created_at: "2026-07-28T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...patch,
  };
}

/** POST /api/system/jobs: the job as it stood after the inline drain. */
export function jobResult(patch: Partial<JobResult> = {}): JobResult {
  return { id: 1, kind: "sync.check", status: "done", detail: "", error: null, fixed: [], orphans: [], ...patch };
}

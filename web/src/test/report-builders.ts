/** One typed builder per report payload, so a row in a test carries every field the server sends. */
import type { DeletedRowHistory, EffectivenessReport, VersionInfo } from "@/lib/types";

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

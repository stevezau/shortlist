/**
 * `describeChange` turns one audit event into the sentence the Activity page's "Changes on Plex" tab
 * shows. One example per Plex-write scope, each built from the `message` its emitter
 * actually writes — the emitting function is named beside every example, so
 * when an emitter changes shape the example that has to change with it is easy to find.
 * `tests/unit/server/services/test_describe_change_scopes.py` checks every server scope has a sentence.
 */
import { describe, expect, it } from "vitest";

import {
  changeFailed,
  changeMode,
  changeRunId,
  describeChange,
  isNoOpChange,
} from "@/lib/describe-change";
import type { AuditEvent } from "@/lib/types";

function event(scope: string, message: Record<string, unknown>, level = "info"): AuditEvent {
  return { id: 1, ts: "2026-10-03T02:31:30+00:00", level, scope, message };
}

const EXAMPLES: {
  scope: string;
  source: string;
  event: AuditEvent;
  who: string;
  what: string;
  change: string;
}[] = [
  {
    scope: "run.user",
    source: "runs/persistence.py:_persist_user_report",
    event: event("run.user", {
      run_id: 12,
      dry_run: false,
      user: "kid",
      status: "ok",
      diff: {
        added: ["Arrival", "Dune", "Heat", "Up", "Coco", "Big", "Jaws", "Alien", "Rocky", "Fargo"],
        removed: [],
        kept: [],
        deleted: [],
        duplicates_removed: [],
        collection_title: "Movies Picked for You",
        created: true,
        rating_key: 9123,
      },
      privacy_synced: true,
      llm_tokens: 0,
      exa_searches: 0,
      error: null,
    }),
    who: "kid",
    what: "Movies Picked for You",
    change: "+10 titles, collection created",
  },
  {
    scope: "run.shared",
    source: "runs/persistence.py:_emit_shared_row_event",
    event: event("run.shared", {
      run_id: 12,
      dry_run: false,
      row: "shared_trending",
      status: "ok",
      picks: 20,
      error: null,
      reason: null,
      diff: {
        added: ["Severance", "Andor"],
        removed: ["Lost"],
        kept: [],
        deleted: [],
        duplicates_removed: [],
        collection_title: "Trending on Home Server",
        created: false,
        rating_key: 777,
      },
    }),
    who: "Trending on Home Server",
    what: "Shared row",
    change: "+2 titles, −1 title",
  },
  {
    scope: "run.sweep",
    source: "services/write_audit.py:_write_audit",
    event: event(
      "run.sweep",
      {
        run_id: 12,
        dry_run: false,
        reason: "row was broken beyond repair-in-place — no share filter could hide it",
        deleted: {
          sarah: ["TV Shows Picked for You"],
          "freed-name helper:Movies": ["Shortlist rename helper"],
        },
      },
      "warning",
    ),
    who: "sarah",
    what: "Swept before delivery",
    change: "Deleted 1 row no share filter could hide: TV Shows Picked for You, and 1 leftover helper collection",
  },
  {
    scope: "run.orphan_delete",
    source: "services/write_audit.py:_write_audit",
    event: event(
      "run.orphan_delete",
      {
        run_id: null,
        dry_run: false,
        job: "sync.check",
        reason: "its label names no one Shortlist knows",
        deleted: [
          {
            label: "shortlist_oldfriend",
            title: "Movies Picked for You",
            rating_key: 55,
            library_key: "1",
            library: "Movies",
          },
        ],
      },
      "warning",
    ),
    who: "Rows nobody owns",
    what: "Movies",
    change: "Deleted 1 collection whose person is no longer on the server: Movies Picked for You",
  },
  {
    scope: "run.privacy_sync",
    source: "services/write_audit.py:_write_audit",
    event: event("run.privacy_sync", {
      run_id: 12,
      dry_run: false,
      plex_account_id: 501,
      username: "mike",
      fields: {
        filterMovies: { before: "label!=shortlist_sarah", after: "label!=shortlist_sarah,shortlist_kid" },
        filterTelevision: { before: "", after: "label!=shortlist_kid" },
      },
    }),
    who: "mike",
    what: "Share filter",
    change: "Share filter merged: `label!=shortlist_kid` added",
  },
  {
    scope: "run.demote",
    source: "services/write_audit.py:_write_audit",
    event: event("run.demote", {
      run_id: 12,
      dry_run: false,
      demoted: [
        {
          label: "shortlist_jess",
          title: "Movies Picked for You",
          rating_key: 88,
          library_key: "1",
          library: "Movies",
          reason: "paused",
        },
      ],
    }),
    who: "jess",
    what: "Movies",
    change: "Taken off Home: Movies Picked for You (its person is paused)",
  },
  {
    scope: "run.hub_order",
    source: "services/write_audit.py:audit_hub_orderings",
    event: event("run.hub_order", {
      run_id: 12,
      dry_run: false,
      library: "Movies",
      anchor: "Recently Added Movies",
      moved: ["sarah", "mike", "jess", "kid", "Trending", "Movie night"],
      repositioned: 14,
      verified: true,
      reason: null,
      row: null,
    }),
    who: "Recommended shelf",
    what: "Movies",
    change: "Shelf order set: 6 rows placed, other tools' rows kept in their order",
  },
  {
    scope: "run.hub_unplaced",
    source: "services/write_audit.py:audit_hub_orderings",
    event: event(
      "run.hub_unplaced",
      {
        run_id: 12,
        dry_run: false,
        library: "TV Shows",
        anchor: "Continue Watching",
        moved: [],
        repositioned: null,
        verified: null,
        reason: "anchor not found",
        row: "Movie night",
      },
      "warning",
    ),
    who: "Movie night",
    what: "TV Shows",
    change: "Not placed on the shelf: anchor not found (Continue Watching)",
  },
  {
    scope: "run.hub_unplaced",
    source: "services/write_audit.py:audit_hub_orderings (nothing built in the library yet)",
    event: event("run.hub_unplaced", {
      run_id: 12,
      dry_run: false,
      library: "TV Shows",
      anchor: "",
      moved: [],
      row: "Movie night",
      nothing_built: true,
    }),
    who: "Movie night",
    what: "TV Shows",
    change: "Nothing to place yet: the row hasn't been built in this library",
  },
  {
    // Queued titles that were already requested or already in the library wait nowhere, and an event
    // from before `waiting` existed cannot say either way: neither may claim anything is waiting.
    scope: "run.requests",
    source: "runs/persistence.py (nothing waiting, and an older event with no `waiting`)",
    event: event("run.requests", { run_id: 12, dry_run: false, considered: 12, queued: 32, waiting: 0, sent: 0, outcomes: [] }),
    who: "Requests",
    what: "12 titles considered",
    change: "Nothing requested",
  },
  {
    scope: "run.requests",
    source: "runs/persistence.py (an event recorded before `waiting` existed)",
    event: event("run.requests", { run_id: 12, dry_run: false, considered: 12, queued: 32, sent: 0, outcomes: [] }),
    who: "Requests",
    what: "12 titles considered",
    change: "Nothing requested",
  },
  {
    scope: "run.requests",
    source: "runs/persistence.py:_emit_request_events",
    event: event("run.requests", {
      run_id: 12,
      dry_run: false,
      considered: 12,
      queued: 3,
      waiting: 2,
      sent: 2,
      outcomes: [
        { tmdb_id: 1, title: "Dune: Part Two", media_type: "movie", status: "requested", detail: "Added to Radarr" },
        { tmdb_id: 2, title: "Shogun", media_type: "tv", status: "requested", detail: "Added to Sonarr" },
        { tmdb_id: 3, title: "Heat", media_type: "movie", status: "skipped_present", detail: "Already in Radarr" },
      ],
    }),
    who: "Requests",
    what: "12 titles considered",
    change: "Requested Dune: Part Two and Shogun; 2 titles waiting in Requests",
  },
  {
    scope: "run.requests",
    source: "runs/persistence.py:_emit_request_events (adds the app never got or refused)",
    event: event("run.requests", {
      run_id: 12,
      dry_run: false,
      considered: 2,
      queued: 2,
      waiting: 0,
      sent: 0,
      outcomes: [
        { tmdb_id: 1, title: "Heat", media_type: "movie", status: "skipped_refused", detail: "Radarr refused" },
        { tmdb_id: 2, title: "Jaws", media_type: "movie", status: "skipped_not_sent", detail: "unreachable" },
      ],
    }),
    who: "Requests",
    what: "2 titles considered",
    change: "2 requests failed",
  },
  {
    scope: "collection.poster",
    source: "collection_reconcile.py:run_poster_reset (a real reset)",
    event: event("collection.poster", {
      slug: "movie-night",
      poster_reset: ["Movies", "TV Shows"],
      dry_run: false,
      error: null,
    }),
    who: "movie-night",
    what: "Poster",
    change: "Poster reset to Plex's own artwork in Movies and TV Shows",
  },
  {
    scope: "collection.build",
    source: "collection_reconcile.py:run_reconcile via rows/changes.py:plan_row_changes",
    event: event(
      "collection.build",
      { slug: "movie-night", removed: ["sarah's Movie night", "mike's Movie night"], dry_run: false, error: null },
      "warning",
    ),
    who: "movie-night",
    what: "Changed how it's built",
    change: "Removed from Plex: sarah's Movie night and mike's Movie night",
  },
  {
    scope: "collection.audience",
    source: "collection_reconcile.py:run_reconcile via rows/changes.py:plan_row_changes",
    event: event(
      "collection.audience",
      { slug: "movie-night", removed: ["Movie night"], dry_run: true, error: null },
      "warning",
    ),
    who: "movie-night",
    what: "People taken out of its audience",
    change: "Would remove from Plex: Movie night",
  },
  {
    scope: "collection.disable",
    source: "collection_reconcile.py:run_reconcile via rows/changes.py:plan_row_changes",
    event: event("collection.disable", { slug: "movie-night", removed: [], dry_run: false, error: null }, "warning"),
    who: "movie-night",
    what: "Switched off",
    change: "Nothing on Plex to remove",
  },
  {
    scope: "collection.libraries",
    source: "collection_reconcile.py:run_reconcile via rows/changes.py:plan_row_changes",
    event: event(
      "collection.libraries",
      { slug: "movie-night", removed: ["TV Shows Movie night"], dry_run: false, error: null },
      "warning",
    ),
    who: "movie-night",
    what: "Left some libraries",
    change: "Removed from Plex: TV Shows Movie night",
  },
  {
    scope: "collection.delete",
    source: "collection_reconcile.py:run_reconcile via api/collections.py:delete_collection",
    event: event(
      "collection.delete",
      { slug: "movie-night", removed: ["Movie night"], dry_run: false, error: "ReadTimeout: PMS took too long" },
      "warning",
    ),
    who: "movie-night",
    what: "Row deleted",
    change: "Couldn't finish: ReadTimeout: PMS took too long. Removed first: Movie night",
  },
  {
    scope: "collection.cleanup",
    source: "collection_reconcile.py:run_reconcile via api/collections.py:cleanup_collection",
    event: event("collection.cleanup", { slug: "movie-night", removed: ["Movie night"], dry_run: false, error: null }, "warning"),
    who: "movie-night",
    what: "Removed from Plex now",
    change: "Removed from Plex: Movie night",
  },
  {
    scope: "collection.rename",
    source: "collection_reconcile.py:run_row_rename_from_plex via rows/changes.py:plan_row_changes",
    event: event("collection.rename", {
      slug: "movie-night",
      new_template: "Friday films",
      error: null,
      renames: [
        { user: "sarah", display_name: "Sarah", old: "Movie night", new: "Friday films", libraries: ["Movies"] },
      ],
    }),
    who: "movie-night",
    what: "Renamed",
    change: "“Movie night” → “Friday films” in Movies",
  },
  {
    scope: "settings.rename",
    source: "collection_reconcile.py:run_row_rename_from_plex via settings/mutations.py:plan_settings_in_session",
    event: event("settings.rename", {
      slug: "picked",
      new_template: "{library_name} for You",
      error: null,
      renames: [
        { user: "sarah", display_name: "Sarah", old: "Movies Picked for You", new: "Movies for You", libraries: ["Movies"] },
        { user: "mike", display_name: "Mike", old: "Movies Picked for You", new: "Movies for You", libraries: ["Movies"] },
        { user: "kid", display_name: "Kid", old: "Movies Picked for You", new: "Movies for You", libraries: ["Movies"], next_run: true },
      ],
    }),
    who: "picked",
    what: "Name changed in Settings",
    change: "Renamed 2 collections, e.g. “Movies Picked for You” → “Movies for You”; 1 is retitled on its next run",
  },
  {
    scope: "settings.language",
    source: "collection_reconcile.py:run_row_rename_from_plex via settings/mutations.py:plan_settings_in_session",
    event: event("settings.language", {
      slug: "hidden-gems",
      new_template: "Skjulte perler",
      error: null,
      renames: [
        { user: "sarah", display_name: "Sarah", old: "Hidden gems", new: "Skjulte perler", libraries: ["Movies"] },
      ],
    }),
    who: "hidden-gems",
    what: "Language changed",
    change: "“Hidden gems” → “Skjulte perler” in Movies",
  },
  {
    scope: "user.nickname",
    source: "collection_reconcile.py:run_row_rename_from_plex via user_sync.py:rename_after_nickname",
    event: event("user.nickname", {
      slug: "picked",
      new_template: "{library_name} Picked for {user}",
      error: null,
      renames: [
        {
          user: "sarah",
          display_name: "Sare",
          old: "Movies Picked for Sarah",
          new: "Movies Picked for Sare",
          libraries: ["Movies"],
        },
      ],
    }),
    who: "Sare",
    what: "Name changed",
    change: "“Movies Picked for Sarah” → “Movies Picked for Sare” in Movies",
  },
  {
    scope: "user.disable.cleanup",
    source: "jobs.py:_user_cleanup",
    event: event(
      "user.disable.cleanup",
      { user: "sarah", removed: ["Movies Picked for You", "TV Shows Picked for You"], dry_run: false },
      "warning",
    ),
    who: "sarah",
    what: "Turned off",
    change: "Rows removed from Plex: Movies Picked for You and TV Shows Picked for You",
  },
  {
    scope: "user.pause.hide",
    source: "jobs.py:_user_hide",
    event: event("user.pause.hide", { user: "jess", hidden: 2, dry_run: false }),
    who: "jess",
    what: "Paused",
    change: "2 rows taken off Home and Recommended; the collections stay on Plex",
  },
  {
    scope: "user.unpause.restore",
    source: "jobs.py:_user_restore",
    event: event("user.unpause.restore", { user: "jess", restored: 2, dry_run: false }),
    who: "jess",
    what: "Resumed",
    change: "2 rows put back",
  },
  {
    scope: "run.promote_after_restart",
    source: "jobs.py:_run_promote",
    event: event("run.promote_after_restart", { users: ["jess"], restored: 2, dry_run: false }),
    who: "jess",
    what: "Shown after a restart",
    change: "2 rows shown",
  },
  {
    scope: "uninstall.user",
    source: "api/system.py:uninstall (restored)",
    event: event(
      "uninstall.user",
      {
        user: "mike",
        restored_to: { filterMovies: "contentRating!=R", filterTelevision: "" },
        dry_run: false,
      },
      "warning",
    ),
    who: "mike",
    what: "Uninstall",
    change: "Shortlist's entries taken out of the share filter",
  },
  {
    scope: "system.uninstall",
    source: "api/system.py:uninstall",
    event: event(
      "system.uninstall",
      {
        filters_restored: 12,
        filters_skipped: [],
        filters_unreachable: [],
        filters_failed: [],
        collections_deleted: ["Movies Picked for You", "TV Shows Picked for You", "Trending"],
        rows_disabled: 4,
        dry_run: true,
        accounts_listed: 14,
        at: "2026-10-03T05:00:00+00:00",
      },
      "warning",
    ),
    who: "Whole server",
    what: "Uninstall",
    change: "Would restore 12 share filters, delete 3 collections and switch off 4 rows",
  },
  {
    scope: "privacy.restriction_restored",
    source: "audit.py:audit_restored_restrictions",
    event: event("privacy.restriction_restored", { account_id: 501, username: "kid" }),
    who: "kid",
    what: "Share filter",
    change: "Repaired: the restriction you set in Plex applies again",
  },
];

describe("describeChange — one recorded example per Plex-write scope", () => {
  it.each(EXAMPLES)("$scope ($source)", ({ event: e, who, what, change }) => {
    expect(describeChange(e)).toEqual({ who, what, change });
  });
});

describe("describeChange — the variants inside a scope", () => {
  it("says a settings-only poster change wrote nothing to Plex", () => {
    // api/collections.py `upload_poster_image` writes `collection.poster` when only the stored setting changed:
    // it carries `mode`, not `poster_reset`, and nothing reached Plex.
    const e = event("collection.poster", { slug: "movie-night", mode: "upload", at: "2026-10-03T01:00:00+00:00" });

    expect(describeChange(e)).toEqual({
      who: "movie-night",
      what: "Poster setting",
      change: "Poster setting saved as an uploaded image",
    });
    expect(changeMode(e)).toBe("setting");
  });

  it("says what a dry run of a person's row would have done, in the conditional", () => {
    const e = event("run.user", {
      run_id: 13,
      dry_run: true,
      user: "sarah",
      status: "ok",
      diff: { added: Array.from({ length: 10 }, (_, i) => `T${i}`), removed: [], deleted: [], duplicates_removed: [], collection_title: "Movies Picked for You", created: true },
      error: null,
    });

    expect(describeChange(e).change).toBe("Would add 10 titles and create the collection");
  });

  it("says when only the watched filter changed", () => {
    const diff = { added: [], removed: [], deleted: [], filter_change: "hide watched titles", collection_title: "Gems" };
    const change = (dry_run: boolean) =>
      describeChange(event("run.user", { run_id: 13, dry_run, user: "sarah", status: "ok", diff, error: null })).change;

    expect(change(false)).toBe("Row set to hide watched titles");
    expect(change(true)).toBe("Would set the row to hide watched titles");
  });

  it("names the failure instead of a diff when a person's row errored", () => {
    const e = event(
      "run.user",
      { run_id: 13, dry_run: false, user: "sarah", status: "error", diff: {}, error: "TMDB timed out" },
      "error",
    );

    expect(describeChange(e).change).toBe("Failed: TMDB timed out");
    expect(changeFailed(e)).toBe(true);
  });

  it("sums group labels into one phrase instead of listing each", () => {
    const after = Array.from({ length: 7 }, (_, bit) => `ShortlistGroup_${bit}_1`).join(",");
    const e = event("run.privacy_sync", {
      run_id: 20,
      dry_run: false,
      plex_account_id: 7,
      username: "jess",
      fields: { filterMovies: { before: "label!=shortlist_sarah", after: `label!=shortlist_sarah,${after}` } },
    });

    expect(describeChange(e).change).toBe("Share filter merged: 7 group labels added");
    expect(
      describeChange(event("run.privacy_sync", { ...e.message, dry_run: true })).change,
    ).toBe("Would merge 7 group labels into the share filter");
  });

  it.each([
    [false, "Clip wording changed"],
    [true, "Clip wording would change"],
  ])("names the trailer whose clip got new words (dry run %s)", (dry_run, change) => {
    const reword = event("trailers.reword", { title: "Heat", dry_run });
    expect(describeChange(reword)).toEqual({ who: "Heat", what: "Clip", change });
  });

  it.each([
    ["trailers.turn_on", { libraries: { movie: "Movies", show: "TV Shows" } }, "Titles to ask for", "", "On, in Movies and TV Shows"],
    ["trailers.turn_off", {}, "Titles to ask for", "", "Turned off"],
    ["trailers.folder", { added: "/m/films", library: "Movies" }, "Movies", "Library", "Clips folder added: `/m/films`"],
    ["trailers.folder", { removed: "/m/films", library: "Movies" }, "Movies", "Library", "Clips folder removed: `/m/films`"],
    ["trailers.release", { title: "Heat", dry_run: false }, "Heat", "Clip", "The title in the clip’s place got its own dates back"],
    ["trailers.folder", { added: "/m/films", library: "Movies", dry_run: true }, "Movies", "Library", "Clips folder would be added: `/m/films`"],
    ["trailers.folder", { removed: "/m/films", library: "Movies", verified: false }, "Movies", "Library", "Tried to remove the clips folder `/m/films`, but Plex didn’t confirm it"],
    ["trailers.release", { title: "Heat", verified: false }, "Heat", "Clip", "Tried to remove the clip’s dates from the title in its place, but Plex didn’t confirm it"],
    ["trailers.add", { title: "Heat", verified: false }, "Heat", "Clip", "Tried to set the clip’s dates and label, but Plex didn’t confirm it"],
  ])("describes %s %j", (scope, message, who, what, change) => {
    expect(describeChange(event(scope, message))).toEqual({ who, what, change });
  });

  it.each([
    [false, "Clip marked unwatched"],
    [true, "Clip would be marked unwatched"],
  ])("names the person and the title when a played trailer is reset (dry run %s)", (dry_run, change) => {
    const reset = event("trailers.unwatch", { username: "sarah", title: "Heat", dry_run });
    expect(describeChange(reset)).toEqual({ who: "sarah", what: "Heat", change });
  });

  it.each([
    [false, "Overseerr counted its clip as a film you have, so it was put back to not available"],
    [true, "Would be put back to not available: Overseerr counted its clip as a film you have"],
  ])("names the film when a clip Overseerr counted is put right (dry run %s)", (dry_run, change) => {
    const putRight = event("trailers.overseerr", { title: "Heat", tmdb_id: 949, dry_run });
    expect(describeChange(putRight)).toEqual({ who: "Heat", what: "Overseerr", change });
  });

  it("says so when Plex never confirmed a trailer's reset", () => {
    const reset = event("trailers.unwatch", { username: "sarah", title: "Heat", dry_run: false, verified: false });
    expect(describeChange(reset).change).toBe("Tried to mark the clip unwatched, but Plex didn’t confirm it");
    expect(changeFailed(reset)).toBe(true);
  });

  it("describes a trim and an undone trim", () => {
    const fields = { filterMovies: { before: "label!=shortlist_sarah,shortlist_kid", after: "label!=shortlist_sarah" } };
    const trim = event("run.privacy_sync", { step: "trim", dry_run: false, username: "jess", fields });
    expect(describeChange(trim).change).toBe(
      "Share filter trimmed: `label!=shortlist_kid` removed, the group labels already cover it",
    );
    const undo = event("run.privacy_sync", {
      step: "trim_undo",
      dry_run: false,
      username: "jess",
      fields: { filterMovies: { before: fields.filterMovies.after, after: fields.filterMovies.before } },
    }, "error");
    expect(describeChange(undo).change).toBe(
      "Trim undone, a private row was still visible: `label!=shortlist_kid` put back",
    );
  });

  it("describes group label writes, privacy check collections and the check result", () => {
    const add = event("run.group_labels", {
      action: "add", section_key: "1", label: "shortlistgroup_0_1", rating_keys: [1, 2, 3], applied: true, dry_run: false,
    });
    expect(describeChange(add)).toEqual({
      who: "Privacy labels",
      what: "Library 1",
      change: "Added shortlistgroup_0_1 to 3 rows",
    });
    expect(describeChange(event("run.group_labels", { ...add.message, action: "remove", dry_run: true })).change).toBe(
      "Would remove shortlistgroup_0_1 from 3 rows",
    );
    expect(
      describeChange(event("run.group_labels", { action: "create_sentinel", section_key: "2", dry_run: false })).change,
    ).toBe("Privacy check collection created");
    expect(
      describeChange(event("run.group_labels", { action: "delete_sentinel", section_key: "2", dry_run: false })).change,
    ).toBe("Privacy check collection removed");
    expect(
      describeChange(event("run.group_labels", { action: "create_sentinel", section_key: "2", dry_run: true })).change,
    ).toBe("Would create the privacy check collection");
    expect(
      describeChange(event("run.group_labels", { action: "delete_sentinel", section_key: "2", dry_run: true })).change,
    ).toBe("Would remove the privacy check collection");
    expect(
      describeChange(
        event("run.group_labels", { action: "create_sentinel", section_key: "2", dry_run: false, error: "Plex timed out." }),
      ).change,
    ).toBe("Couldn't create the privacy check collection: Plex timed out. Run Shortlist again, and check its logs if this keeps happening.");
    expect(
      describeChange(
        event("run.group_labels", {
          action: "delete_sentinel", section_key: "2", dry_run: false, error: "PermissionError: not provably ours.",
        }),
      ).change,
    ).toBe("Couldn't remove the privacy check collection: not provably ours. If it is still in Plex's Collections tab, delete it there.");
    expect(describeChange(event("run.group_labels", { ...add.message, error: "Plex refused the write" })).change).toBe(
      "Couldn't add shortlistgroup_0_1 to 3 rows: Plex refused the write. Run Shortlist again, and check its logs if this keeps happening.",
    );
    expect(
      describeChange(event("run.group_labels", { action: "conflict", code: 5, slugs: ["shortlist_a", "shortlist_b"] })).change,
    ).toBe("a and b carry the same group code");
    expect(
      describeChange(
        event("run.privacy_check", { verified: { "7": 5 }, cleared: [], skipped: { jess: "no_token" }, flushed: true, dry_run: false }),
      ).change,
    ).toBe("Confirmed the group labels hide rows for 1 account; 1 account keeps its per-person exclusions; Plex was asked to reload the share filters");
  });

  it("counts earlier confirmations reset and accounts that keep their per-person exclusions", () => {
    expect(
      describeChange(
        event("run.privacy_check", { verified: {}, cleared: [4, 5], skipped: { jess: "no_token", ana: "no_library" }, dry_run: false }),
      ).change,
    ).toBe("2 earlier confirmations reset; 2 accounts keep their per-person exclusions");
  });

  it("says a trim that could not be put back is still in place", () => {
    const change = describeChange(
      event("run.privacy_sync", {
        step: "trim_undo_failed",
        username: "erin",
        fields: { filterMovies: { before: "label!=shortlist_a", after: "" } },
        undo_error: "RuntimeError: plex.tv 503",
        dry_run: false,
      }),
    ).change;
    expect(change).toContain("could not be put back");
    expect(change).toContain("Check this person's share filter on plex.tv, or run Shortlist again.");
    expect(change).not.toContain("RuntimeError");
  });

  it("phrases a dry-run share-filter merge as what it would do", () => {
    const e = event("run.privacy_sync", {
      run_id: 14,
      dry_run: true,
      plex_account_id: 7,
      username: "jess",
      fields: { filterMovies: { before: "", after: "label!=shortlist_sarah" } },
    });

    expect(describeChange(e).change).toBe("Would merge `label!=shortlist_sarah` into the share filter");
  });

  it("reads plexapi's %2C-joined values as separate rules, so only the new one is named", () => {
    const e = event("run.privacy_sync", {
      run_id: 14,
      dry_run: false,
      plex_account_id: 7,
      username: "jess",
      fields: {
        filterMovies: {
          before: "contentRating!=R|label!=shortlist_sarah",
          after: "contentRating!=R&label!=shortlist_sarah%2Cshortlist_kid",
        },
      },
    });

    expect(describeChange(e).change).toBe("Share filter merged: `label!=shortlist_kid` added");
  });

  it("names a removed exclude too (leaving an account's sharing alone takes ours out)", () => {
    const e = event("run.privacy_sync", {
      run_id: 15,
      dry_run: false,
      plex_account_id: 7,
      username: "jess",
      fields: { filterMovies: { before: "label!=shortlist_sarah,Kids", after: "label!=Kids" } },
    });

    expect(describeChange(e).change).toBe("Share filter merged: `label!=shortlist_sarah` removed");
  });

  it("says when the shelf did not read back in the order Shortlist asked for", () => {
    const e = event(
      "run.hub_order",
      { run_id: 12, dry_run: false, library: "Movies", anchor: "", moved: ["a", "b"], repositioned: 2, verified: false, reason: null, row: null },
      "warning",
    );

    expect(describeChange(e).change).toBe("Asked Plex to place 2 rows, but Plex did not apply that order");
    expect(changeFailed(e)).toBe(true);
  });

  it("says an uninstall restore that could not be confirmed", () => {
    const e = event(
      "uninstall.user",
      { user: "mike", attempted: { filterMovies: "" }, verified: false, error: "plex.tv answered 500", dry_run: false },
      "warning",
    );

    expect(describeChange(e).change).toBe("Restore not confirmed: plex.tv answered 500");
    expect(changeFailed(e)).toBe(true);
  });

  it("names a collection an uninstall may not have deleted", () => {
    const e = event(
      "system.uninstall",
      {
        filters_restored: 0,
        collections_deleted: [],
        collections_unconfirmed: [{ library: "Movies", person: "mike", title: "Picked for mike" }],
        rows_disabled: 1,
        stopped_by: "TimeoutError: read timed out",
        dry_run: false,
      },
      "warning",
    );

    expect(describeChange(e).change).toContain("may not have deleted Picked for mike");
  });

  it("uses row and person names when the page can supply them", () => {
    const names = {
      row: (slug: string) => (slug === "movie-night" ? "Movie night" : undefined),
      person: (slug: string) => (slug === "sarah" ? "Sarah" : undefined),
    };

    expect(describeChange(EXAMPLES.find((x) => x.scope === "collection.cleanup")!.event, names).who).toBe("Movie night");
    expect(describeChange(EXAMPLES.find((x) => x.scope === "run.sweep")!.event, names).who).toBe("Sarah");
  });

  it("fills a recorded {user} with the name their rows show", () => {
    const names = { person: () => "Sarah H", personOnRows: () => "Sal" };
    const e = event("run.user", { user: "sarah", dry_run: false, diff: { collection_title: "{user}'s picks" } });

    const { who, what } = describeChange(e, names);

    expect([who, what]).toEqual(["Sarah H", "Sal's picks"]);
  });

  it("treats the run-less shelf scopes like their run twins", () => {
    // jobs.py `_audit_hub_orderings` — the same keys as `run.hub_order`, written by a job, with no run_id.
    const e = event("shelf.order", { dry_run: false, library: "Movies", anchor: "", moved: ["a"], repositioned: 1, verified: true, reason: null, row: null });

    expect(describeChange(e)).toEqual({ who: "Recommended shelf", what: "Movies", change: "Shelf order set: 1 row placed" });
  });
});

describe("describeChange — resuming a person", () => {
  it("says what a dry run would put back, and when there was nothing to", () => {
    expect(describeChange(event("user.unpause.restore", { user: "jess", restored: 1, dry_run: true })).change).toBe(
      "Would put 1 row back",
    );
    expect(describeChange(event("user.unpause.restore", { user: "jess", restored: 0, dry_run: false })).change).toBe(
      "No rows to put back",
    );
  });
});

describe("describeChange — the day schedule, a muted row and the watching account", () => {
  const rows = { row: (slug: string) => (slug === "kids" ? "Kids night" : undefined) };
  const report = { planned: 12, applied: 12, unreachable: 0, failed: 0, verify_mismatched: 0, errors: [] as string[] };

  it("names the rows a day schedule turned over (jobs.py:_rows_visibility)", () => {
    const message = { scheduled: ["kids"], row: null, collections: 3, dry_run: false };

    expect(describeChange(event("rows.visibility", message), rows)).toEqual({
      who: "Kids night",
      what: "Day and season schedule",
      change: "Today's schedule applied to 3 collections",
    });
  });

  it("says what a day schedule preview would do, and where a failed pass stopped", () => {
    const preview = { scheduled: ["kids"], row: "kids", collections: 0, dry_run: true };
    const broken = { scheduled: ["kids"], row: null, collections: 1, dry_run: false, error: "Timeout: slow" };

    expect(describeChange(event("rows.visibility", preview), rows).change).toBe("Would apply today's schedule to 1 row");
    expect(describeChange(event("rows.visibility", broken, "warning"), rows).change).toBe(
      "Couldn't finish: Timeout: slow. Collections updated first: 1",
    );
  });

  it("says a muted row was removed for one person (person_row_overrides.py)", () => {
    const message = { slug: "kids", removed: ["Kids night"], dry_run: false, error: null };

    expect(describeChange(event("user.row_override.mute", message), rows)).toEqual({
      who: "Kids night",
      what: "Muted for one person",
      change: "Removed from Plex: Kids night",
    });
  });

  it("counts a copy of watch history, and marks a short one as failed (jobs.py:_watching_account_transfer)", () => {
    const done = event("watching_account.transfer", { ...report, marks: 12, dry_run: false });
    const short = event("watching_account.transfer", { ...report, applied: 9, failed: 3, dry_run: false }, "warning");

    expect(describeChange(done)).toEqual({
      who: "Watching account",
      what: "Watch history copied",
      change: "12 of 12 changes made",
    });
    expect(changeFailed(done)).toBe(false);
    expect(describeChange(short).change).toBe("9 of 12 changes made; 3 failed");
    expect(changeFailed(short)).toBe(true);
  });

  it("says where an interrupted copy stopped (watching_account.py:_audit_interrupted)", () => {
    const stopped = event("watching_account.transfer", { ...report, applied: 4, error: "TimeoutError" }, "error");

    expect(describeChange(stopped).change).toBe("Stopped partway (TimeoutError): 4 of 12 changes made");
  });

  it("says what an undo restored, or would, and why one did not finish (jobs.py:_watching_account_undo)", () => {
    const preview = event("watching_account.undo", { ...report, applied: 0, dry_run: true });
    const incomplete = event("watching_account.undo", {
      ...report,
      errors: ["the restore did not complete, so this transfer can still be undone"],
      dry_run: false,
    });

    expect(describeChange(preview)).toEqual({
      who: "Watching account",
      what: "Copy undone",
      change: "Would make 12 changes",
    });
    expect(changeFailed(preview)).toBe(false);
    expect(describeChange(incomplete).change).toBe(
      "12 of 12 changes made; the restore did not complete, so this transfer can still be undone",
    );
    expect(changeFailed(incomplete)).toBe(true);
  });
});

describe("changeFailed on a share-filter trim", () => {
  // The fields `audit_group_labels` sends for a trim.
  const trim = (over: Record<string, unknown>, level = "info") =>
    event(
      "run.privacy_sync",
      {
        step: "trim",
        dry_run: false,
        plex_account_id: 501,
        username: "jess",
        fields: { filterMovies: { before: "label!=shortlist_sarah,shortlist_kid", after: "label!=shortlist_sarah" } },
        removed: ["shortlist_kid"],
        verified: true,
        ...over,
      },
      level,
    );

  it("does not call a preview failed: nothing was written, so there is nothing to verify", () => {
    expect(changeFailed(trim({ dry_run: true, verified: false }))).toBe(false);
  });

  it("passes a trim that was verified", () => {
    expect(changeFailed(trim({}))).toBe(false);
  });

  it("fails a real trim that was never verified", () => {
    expect(changeFailed(trim({ verified: false }))).toBe(true);
  });

  it("fails an undone trim and one that could not be undone", () => {
    expect(changeFailed(trim({ step: "trim_undo", verified: false }, "error"))).toBe(true);
    expect(
      changeFailed(trim({ step: "trim_undo_failed", verified: false, undo_error: "RuntimeError: plex.tv 503" }, "error")),
    ).toBe(true);
  });
});

describe("describeChange — a scope it does not know", () => {
  it("falls back to the scope name and a short summary of the message", () => {
    const e = event("row.new_thing", { run_id: 3, slug: "picked", count: 4, titles: ["a", "b"], nested: { x: 1 } });

    expect(describeChange(e)).toEqual({
      who: "row.new_thing",
      what: "",
      change: "slug: picked, count: 4, titles: 2 items, nested: {…}",
    });
  });

  it("keeps a long summary to one line", () => {
    const e = event("row.new_thing", { note: "x".repeat(400) });

    expect(describeChange(e).change.length).toBeLessThanOrEqual(160);
    expect(describeChange(e).change.endsWith("…")).toBe(true);
  });
});

describe("the facts the table needs beside the sentence", () => {
  it("reads real, dry run, or not recorded from the message", () => {
    expect(changeMode(event("run.user", { dry_run: false }))).toBe("real");
    expect(changeMode(event("run.user", { dry_run: true }))).toBe("dry");
    // Renames and the restriction repair record no dry_run at all; claiming "Real" would be a guess.
    expect(changeMode(event("collection.rename", { slug: "x", renames: [] }))).toBe("unrecorded");
  });

  it("finds the run an event belongs to, and none for a job or an edit", () => {
    expect(changeRunId(event("run.user", { run_id: 12 }))).toBe(12);
    expect(changeRunId(event("run.privacy_sync", { run_id: null, job: "privacy.sync" }))).toBeNull();
    expect(changeRunId(event("collection.cleanup", { slug: "x" }))).toBeNull();
  });

  it("knows a person's row that changed nothing on Plex", () => {
    const unchanged = event("run.user", {
      run_id: 12,
      dry_run: false,
      user: "mike",
      status: "ok",
      diff: { added: [], removed: [], kept: ["a", "b"], deleted: [], duplicates_removed: [], collection_title: "Movies Picked for You", created: false },
      error: null,
    });

    expect(isNoOpChange(unchanged)).toBe(true);
    expect(isNoOpChange(EXAMPLES[0]!.event)).toBe(false);
    // A failure is never folded away, even when it changed nothing.
    expect(isNoOpChange(event("run.user", { run_id: 12, status: "error", diff: {}, error: "boom" }, "error"))).toBe(false);
  });
});

describe("a list an AI agent row could not make", () => {
  const names = { rowById: () => "Quiet weekend", personById: () => "jess" };
  const failed = (message: Record<string, unknown>) =>
    describeChange(
      event("agent.list", { collection_id: 2, action: "failed", detail: "The AI declined this request.", ...message }, "error"),
      names,
    );

  it("names the row and person, and says what they still have", () => {
    expect(failed({ user_id: 3, had_list: true })).toEqual({
      who: "Quiet weekend",
      what: "for jess",
      change: "The AI declined this request. They keep the list they had.",
    });
    expect(failed({ user_id: 3, had_list: false }).change).toBe(
      "The AI declined this request. They have no list for this row yet.",
    );
    expect(failed({ user_id: null })).toMatchObject({
      what: "",
      change: "The AI declined this request. The row keeps the list it had.",
    });
  });
});

describe("a row recorded by its configured name", () => {
  it.each([
    [{}, "👥 Popular on this server"],
    [{ library: "Movies" }, "👥 Popular Movies on this server"],
  ])("never shows a placeholder (%o)", (extra, who) => {
    const described = describeChange(event("shelf.unplaced", { row: "👥 Popular {library_name} on this server", ...extra }));

    expect(described.who).toBe(who);
  });
});

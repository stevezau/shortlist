/**
 * The seam between the generated OpenAPI types and the UI.
 *
 * `.claude/rules/frontend.md`: request/response types are GENERATED, never hand-written. "Generated"
 * below derives every request body AND every declared response from `api-schema.d.ts` (built by
 * `pnpm -C web gen:api` from `openapi.snapshot.json`, itself guarded against drift by
 * `tests/unit/server/test_openapi_snapshot.py`). That includes the SSE event payloads (`RunFinishedEvent`,
 * `UninstallProgressEvent`, `SyncProgressEvent`, `SyncFinishedEvent`) and the
 * `/api/setup` shapes (`ProbeResult`, `ProbeCheck`, `PlexServer`), even though
 * `text/event-stream` itself has no OpenAPI content type.
 *
 * What is left hand-written is under "Hand-written", or beside its page's other types, and is of two kinds:
 *
 *   - Engine-owned JSON blobs the server deliberately declares as an open map (`Run.stats`, a run
 *     user's `diff`/`breakdown`, the whole trace). Their keys vary by DATA, not by branch, they have
 *     changed repeatedly, and they are thinner on legacy rows — so a model would either invent the
 *     absent keys or go stale, and the UI's own account of them is the more useful one.
 *   - `SupportResult`, the one shape every support check shares: the panel that shows it is generic.
 *
 *   `RunUserStageEvent` sits among them but isn't really an exception: it's `RunLogEntry`
 *   (already generated) under its SSE-facing name, not a second declaration of it.
 *
 * Each carries a one-line reason. Treat every one as an ASSUMPTION about the API, not a guarantee
 * from it; a Pydantic response model on the Python side is what retires it.
 *
 * Third group: "Frontend-only" — unions the UI narrows on top of a server field typed bare `str`,
 * and the aliases components import. A value outside one of these is a UI bug, not an API change,
 * and the real fix for each is a `Literal[...]` on the Python side.
 */

import type { components, paths } from "./api-schema";

type Schemas = components["schemas"];

// ---------------------------------------------------------------------------
// Generated — derived from api-schema.d.ts. Do not hand-edit these shapes;
// change the Pydantic model and re-run `pnpm -C web gen:api`.
// ---------------------------------------------------------------------------

/*
 * Two conventions run through the derivations below.
 *
 * `Partial<>` / `Required<>`, on a REQUEST body. `gen:api` runs openapi-typescript with its default
 * `--default-non-nullable`, which marks any field carrying a default as REQUIRED — right for a
 * response (the server always sends it), wrong for a request body (the client never has to). Where
 * that matters the wrapper restores what the schema's own `required` list says.
 *
 * `{ narrowed } & Schemas[…]`, narrow side FIRST, on a RESPONSE. Every response model is
 * `extra="allow"`, so its generated type ends in `& { [key: string]: unknown }` — which makes
 * `keyof` collapse to `string`, and therefore makes `Omit<>` return the index signature ALONE,
 * silently dropping every declared field. Intersecting is the only override that survives it. The
 * order matters for array fields: on `A[] & B[]`, `.map()` resolves to the FIRST constituent's
 * signature, so the narrowed type has to lead or the callback parameter comes back as `unknown`.
 */

// --- Settings / connections ---

/** GET /api/settings — the settings store is genuinely free-form on the server, so this is the
 *  endpoint's declared shape (`SettingsOut`, an open map) rather than a stand-in for one. */
export type Settings =
  paths["/api/settings"]["get"]["responses"][200]["content"]["application/json"];

/** POST /api/settings/test/{service} response. */
export type ConnectionTestResult = Schemas["ConnectionTestOut"];

/** GET /api/settings/arr/{service}/options — dropdown data for a connected Sonarr/Radarr. */
export type ArrOptions = Schemas["ArrOptionsOut"];
export type SeerrOptions = Schemas["SeerrOptionsOut"];
/** GET /api/requests/row-sources — whether a "Your requests" row can know who asked for what. */
export type RowSources = Schemas["RowSourcesOut"];

// --- Rows / collections ---

/** Where a row sits in a library's Recommended shelf, keyed by library (section) key. A `top` entry
 *  means the very top; otherwise `anchor` places it after/before that collection.
 *
 *  The EDITOR's working shape: `Partial<>` because the control builds an entry a field at a time and
 *  every field is optional server-side (`HubAnchorIn` has no `required` list). What a saved row
 *  carries back is {@link Collection.hub_anchor}, whose values are the fully-defaulted
 *  `HubAnchorOut`. */
export type HubAnchorMap = Record<string, Partial<Schemas["HubAnchorIn"]>>;

/** Poster fields sent on save (no image bytes — those go through the upload endpoint). */
export type PosterInput = Schemas["PosterIn"];

/** A row's custom collection poster as the API returns it — never the image bytes. */
export type Poster = Schemas["PosterOut"];

/**
 * Which of Plex's two surfaces one side of a row claims: the Home screen, the library's Recommended
 * shelf, both, or neither. Held once per audience (`placement` / `placement_friends`) because every
 * person gets their own Plex collection, so each flag is set per collection.
 */
export type Placement = NonNullable<Schemas["CollectionIn"]["placement"]>;

/**
 * The row editor's working state. `Required<>` because `blankInput()`/`toInput()` fill every field,
 * so the editor never has to reason about `undefined` — the API itself only requires `name`, which
 * is what {@link CollectionBody} expresses.
 *
 * The closed-set fields (`build`, `audience`, `media`, `placement`, `placement_friends`) carry their
 * unions FROM the schema — the server advertises each set's members, so these are a contract rather
 * than an assumption the UI restates.
 */
export type CollectionInput = Omit<
  Required<Schemas["CollectionIn"]>,
  "hub_anchor" | "dry_run"
> & {
  hub_anchor: HubAnchorMap;
};

/** POST /api/collections and PATCH /api/collections/{id} body. Only `name` is required; every other
 *  field falls back to the row's stored value (PATCH) or the server default (POST).
 *
 *  `dry_run` rides here rather than in {@link CollectionInput}: it is a mode for ONE request — preview
 *  this edit and write nothing — not a field of the row the editor holds, so `toInput()` has nothing
 *  to fill it from and a saved row has nowhere to put it back. */
export type CollectionBody = Partial<CollectionInput> & {
  name: string;
  dry_run?: boolean;
};

/** A curated-row definition (GET/POST/PATCH /api/collections).
 *
 *  `hub_anchor` needs no override: its dynamic keys are Plex section keys, which the schema already
 *  expresses as an index signature, and its VALUES are modelled (`HubAnchorOut`). */
export type Collection = Schemas["CollectionOut"];
/** GET /api/collections/wizard-facts. */
export type WizardFacts = Schemas["WizardFactsOut"];
/** What AI web search should look for on a row (#138): the default, added to, or replaced. */
export type AiInstructions = Collection["ai_instructions"];
/** POST /api/ai/web-prompt-preview: a row's instructions and/or unsaved server-wide text to preview. */
export type WebPromptPreviewInput = Schemas["WebPromptPreviewIn"];
/** The system prompt AI web search would send, the built-in wording, and whether instructions apply. */
export type WebPromptPreview = Schemas["WebPromptPreviewOut"];
/** A season a row can follow (GET /api/seasons): a built-in, or one of the owner's own (#137). */
export type Season = Schemas["SeasonOut"];
/** Where a seasonal row is today. */
export type SeasonStatus = Schemas["SeasonStatusOut"];
/** One finished-watch trigger of a row, and one refresh it caused. */
export type RowTrigger = Schemas["RowTriggerIn"];
export type RowRefresh = Schemas["RowRefreshOut"];
/** A ready-made season not added yet (GET /api/seasons/presets). */
export type SeasonPreset = Schemas["PresetOut"];
/** A season to save (POST /api/seasons, PUT /api/seasons/{slug}). Refuses any field it doesn't name. */
export type SeasonInput = Schemas["SeasonIn"];
/** A built-in season's name and emoji (PUT /api/seasons/{slug}/name). */
export type SeasonName = Schemas["SeasonNameIn"];
/** A draft season to count (POST /api/seasons/preview), and what the count found. */
export type SeasonPreviewInput = Schemas["SeasonPreviewIn"];
export type SeasonPreview = Schemas["SeasonPreviewOut"];
/** When a draft date rule next falls, or why it can't be used (POST /api/seasons/next-date). */
export type SeasonDate = Schemas["SeasonDateOut"];
/** When a season falls: a fixed day, the nth weekday of a month, or days from Easter. Monday is 0. */
export type DateRule = Schemas["DateRuleIO"];
export type SeasonTag = Schemas["TagIO"];
export type SeasonCollection = Schemas["CollectionIO"];
export type SeasonPick = Schemas["PickIO"];
/** The editor's three searches: TMDB tags, Plex collections, and titles in the libraries. */
export type TmdbTag = Schemas["TagOut"];
/** Which waiting inbox movies or shows draft "don't request automatically" picks would hold, and which
 *  an exception sends anyway (POST /api/requests/hold-preview). */
export type HoldPreviewInput = Schemas["HoldPreviewIn"];
export type HoldPreview = Schemas["HoldPreviewOut"];
/** A TMDB production company, for the holds' "From a studio" exception (GET /api/requests/tmdb-companies). */
export type TmdbCompany = Schemas["CompanyOut"];
export type PlexCollectionMatch = Schemas["PlexCollectionOut"];
export type LibraryTitle = Schemas["LibraryTitleOut"];
export type RowEffectiveness = Schemas["RowEffectivenessOut"];

/** GET /api/themes/capabilities: whether an AI provider is set, so the AI row editor can offer its AI half. */
/** One attempt by an AI agent row: the list, what was looked up and what it cost (GET /api/agent-rows/runs/{id}). */
export type AgentRun = Schemas["AgentRunOut"];
export type AgentStep = Schemas["AgentStepOut"];
export type AgentStatus = Schemas["AgentStatusOut"];
export type AgentInstructions = Schemas["AgentInstructionsOut"];
/** POST /api/movie-nights/preview: what a movie night would hold. */
export type MovieNightPreview = Schemas["MovieNightPreviewOut"];
export type MovieNightTitle = Schemas["MovieNightTitleOut"];
export type MovieNightPreviewInput = Partial<Schemas["MovieNightPreviewRequest"]> & { user_ids: number[] };
export type MovieNightInput = Partial<Schemas["MovieNightRequest"]> & { user_ids: number[] };
export type MovieNightEndsInput = Schemas["MovieNightEndsRequest"];
export type MovieNight = Schemas["MovieNightOut"];
/** GET /api/row-ideas: the newest search for ideas for new rows, and the ideas found last. */
export type RowIdeas = Schemas["RowIdeasOut"];
export type RowIdea = Schemas["RowIdeaOut"];
/** GET /api/suggestions: the open suggested changes to the rows. */
export type Suggestions = Schemas["SuggestionsOut"];
export type Suggestion = Schemas["SuggestionOut"];
export type AcceptedSuggestion = Schemas["AcceptedOut"];
export type AgentTryInput = Partial<Schemas["AgentTryRequest"]> & { prompt: string };
export type ThemeCapabilities = Schemas["CapabilitiesOut"];
/** GET /api/themes/prompts: the guidance "Write the list" starts from, and the mechanics no one may edit. */
export type ThemePrompts = Schemas["PromptsOut"];
/** A theme as the API returns it, saved (`id` set) or an unsaved draft from a preview (`id` null). */
export type Theme = Schemas["ThemeOut"];
export type ThemeRules = Schemas["RulesIO"];
/** POST /api/themes/preview body: only the brief is required. */
export type ThemePreviewInput = Partial<Schemas["PreviewIn"]>;
/** What one AI call wrote: the draft, how it fared, what it spent, and (when refining) what it changed. */
export type ThemePreview = Schemas["PreviewOut"];
export type ThemeStats = Schemas["ThemeStatsOut"];
export type ThemeDiff = Schemas["ThemeDiffOut"];
/** POST /api/themes and PUT /api/themes/{id} body. */
export type ThemeSaveInput = Partial<Schemas["ThemeSaveIn"]> & { draft: Schemas["ThemeIn"] };

/** GET /api/collections/{id}/theme-rotation: each person's current theme, the one queued next, and what came before. */
export type ThemeRotation = Schemas["ThemeRotationOut"];
export type RotationTarget = Schemas["RotationTargetOut"];
/** A theme as one person's rotation holds it: which one, when it started, and when it hands over. */
export type ThemeRef = Schemas["ThemeRefOut"];

/** A Plex library on the server (GET /api/system/libraries). */
export type PlexLibrary = Schemas["LibraryOut"];

/** One shortlist-labelled collection found on Plex by the cleanup audit. */
export type OwnedCollection = Schemas["OwnedCollectionOut"];

/** GET /api/system/owned-collections — the cleanup audit result. */
export type OwnedCollectionsAudit = Schemas["OwnedCollectionsOut"];

/** POST /api/collections/{id}/cleanup — remove a row's collections from Plex. */
export type CleanupResult = Schemas["CleanupOut"];

/** Whether the configured AI provider can generate images (GET /api/system/image-provider). */
export type ImageProviderStatus = Schemas["ImageProviderOut"];

// --- Users ---

/**
 * PATCH /api/users/{id} — per-user overrides.
 *
 * Bare ints in `blocked_seeds` are the original storage shape and stay valid for ever; dict entries
 * carry the title so the UI can show a name instead of "tmdb 346648". Read it with
 * {@link blockedSeeds}.
 */
export type UserPrefs = Schemas["UserPrefs"];

export type UserPatch = Omit<Schemas["OwnerUserPatch"], "prefs"> & {
  prefs?: UserPrefs | null;
};

/** One blocked seed: a title that must never shape this person's recommendations. Both the list and
 *  the block/unblock endpoints return it normalised to a record, whichever way prefs are stored. */
export type BlockedSeed = Schemas["BlockedSeedOut"];

/** GET /api/users/search/titles — TMDB's own best guess for a title search. NOT a {@link BlockedSeed}:
 *  TMDB can answer without an id, so `tmdb_id` is nullable and such a match cannot be blocked. */
export type TitleMatch = Schemas["TitleMatchOut"];

/** GET /api/users — one row per Plex user Shortlist knows about.
 *
 *  `prefs` is narrowed to what a client may WRITE; what is STORED is an open map, so read
 *  `blocked_seeds` through {@link blockedSeeds} rather than trusting its declared shape. */
export type User = {
  prefs: UserPrefs;
} & Schemas["UserOut"];

/** GET /api/users/{id}/rows — one row this user gets, with their override and latest picks. */
export type UserRow = Schemas["UserRowOut"];

/** GET /api/users/{id}/history-mix — the titles one row's AI web search draws from a person this week. */
export type HistoryMixOut = Schemas["HistoryMixOut"];
export type HistoryMixItem = Schemas["HistoryMixItemOut"];

/** PUT /api/users/{id}/rows/{collection_id} body. */
export type RowOverridePatch = Schemas["RowOverridePatch"];

/** GET /api/users/{id}/history — one recent watch. */
export type WatchItem = Schemas["WatchItemOut"];

/** One title from the cached watched set (GET /api/users/{id}/watched) — the set recommendations
 *  are filtered against, which is a DIFFERENT source from `WatchItem`'s live Plex read. */
export type WatchedTitle = Schemas["WatchedTitleOut"];
export type WatchedPage = Schemas["WatchedPageOut"];

/** DELETE /api/users/{id} */
export type UserRemoved = Schemas["RemovedOut"];
/** PATCH /api/users/{id}. `queued`: the change still has to reach Plex. */
export type PatchedUser = User & Schemas["UserPatchOut"];
/** POST /api/users/set-enabled. `queued`: the Plex changes are still waiting. */
export type BulkEnabledResult = Schemas["BulkEnabledOut"];
/** POST /api/users/sync. `queued`: nothing was read yet, so the counts are zeros. */
export type UserSyncResult = Schemas["UserSyncOut"];
export type BlockedSeedsResult = Schemas["BlockedSeedsOut"];
export type RowOverrideSaved = Schemas["RowOverrideSavedOut"];
export type RunsDeleted = Schemas["RunsDeletedOut"];
export type RunCancelled = Schemas["RunCancelledOut"];
export type CuratorModels = Schemas["CuratorModelsOut"];
export type Dismissed = Schemas["DismissedOut"];
export type ClearedErrors = Schemas["ClearedErrorsOut"];
export type ClearedErrorsStatus = Schemas["ClearedErrorsStatusOut"];
export type ClearedDeletedRows = Schemas["ClearedDeletedRowsOut"];
export type SyncStarted = Schemas["SyncStartedOut"];
export type LibraryCollection = Schemas["LibraryCollectionOut"];
export type PosterUploaded = Schemas["PosterUploadOut"];
export type RequestsRejected = Schemas["RejectedOut"];
export type RequestsRestored = Schemas["RestoredOut"];
export type RequestsDeleted = Schemas["DeletedOut"];
export type RequestsCleared = Schemas["ClearedOut"];
export type RequestSentAgain = Schemas["RequestAgainOut"];
export type ClaimReleased = Schemas["ReleasedClaimOut"];
export type BackupCreated = Schemas["BackupCreatedOut"];
export type BackupRestored = Schemas["BackupRestoredOut"];
export type AssistantGrantRevoked = Schemas["GrantRevokedOut"];
export type AssistantConsentDecided = Schemas["ConsentDecisionOut"];

/** A Plex Home user the owner could move their watching to (GET /api/watching-account/candidates). */
export type HomeUserCandidate = Schemas["HomeUserOut"];
export type TransferResult = Schemas["TransferOut"];

/** A transfer that can still be undone (GET /api/watching-account/snapshots). */
export type WatchSnapshot = Schemas["SnapshotOut"];

/** What the watch-history panel is filtering by. "" = every type, and every library. */
export type WatchedFilters = {
  q: string;
  mediaType: "" | "movie" | "show";
  /** A Plex library's display name. Selects which titles show; a shown row still names every
   *  library it lives in, so filtering to "4K Movies" can return a row marked "Movies · 4K Movies". */
  library: string;
  limit: number;
};

/** `prefs.blocked_seeds` as records, whatever shape it is stored in. Mirrors the server's
 *  `blocked_entries` — an old install's bare-int list is valid data and keeps working. */
/** Whether a block covers this title. A movie and a show can share a TMDB number; a block stored
 *  without a type covers both. */
export function isSeedBlocked(blocked: BlockedSeed[], tmdbId: number, mediaType: string): boolean {
  return blocked.some((seed) => seed.tmdb_id === tmdbId && (!seed.media_type || seed.media_type === mediaType));
}

export function blockedSeeds(prefs: UserPrefs | undefined): BlockedSeed[] {
  return (prefs?.blocked_seeds ?? []).map((entry) =>
    typeof entry === "number"
      ? { tmdb_id: entry, title: "", media_type: "", year: null }
      : // `year` is optional on the wire but always present here, so a caller never has to tell
        // "no year recorded" apart from "field absent" — they mean the same thing.
        { ...entry, year: entry.year ?? null },
  );
}

// --- Runs ---

/**
 * One delivered recommendation.
 *
 * Two server models feed this one renderer: the run detail sends `PickOut`, while the USER pages
 * send `UserPickOut`, which adds four placement fields. They are optional here so `PickList` and the
 * run panel can render either. NB: this name shadows TypeScript's built-in `Pick<T, K>` inside this
 * module — use an explicit object literal here rather than the utility type.
 */
export type Pick = Schemas["PickOut"] & {
  /** Present on breakdown picks (delivery stamps it); absent on the flat `picks` list. Used for the
   *  look-it-up links, which are omitted rather than broken when it is missing. */
  tmdb_id?: number;
  /** Which row this pick belongs to (Collection slug). */
  collection_slug?: Schemas["UserPickOut"]["collection_slug"];
  library?: Schemas["UserPickOut"]["library"];
  media_type?: Schemas["UserPickOut"]["media_type"];
  section_key?: Schemas["UserPickOut"]["section_key"];
};

/** POST /api/runs body — every field is optional (`RunRequest` has no `required` list). */
export type RunRequest = Partial<Schemas["RunRequest"]>;

/** GET /api/runs — one row per pipeline run. */
export type Run = {
  stats: RunStats;
} & Schemas["RunSummaryOut"];

/** Per-user slice of GET /api/runs/{id}. `duration_ms` is null while a user is still pending. */
export type RunUserResult = {
  diff: RunDiff;
  breakdown: RunLibraryBreakdown[];
} & Schemas["RunUserOut"];

/** One SHARED row's slice of GET /api/runs/{id}.
 *
 *  A shared row is built once for the whole server from pooled watching, so it belongs to nobody and
 *  never appears in `users` — it is carried alongside them, not among them. */
export type RunSharedRowResult = {
  diff: RunDiff;
  breakdown: RunLibraryBreakdown[];
} & Schemas["RunSharedRowOut"];

/** GET /api/runs/{id} — the run, its per-user results, and every shared row it built. */
export type RunDetail = {
  stats: RunStats;
  users: RunUserResult[];
  shared_rows: RunSharedRowResult[];
} & Schemas["RunDetailOut"];

/** POST /api/runs — the queued run's id. */
export type RunCreated = Schemas["RunCreatedOut"];

/** GET /api/runs/summary — totals for the Runs page header. */
export type RunsSummary = Schemas["RunsSummaryOut"];

/** GET /api/users/{id}/runs — one of this user's recent run results. */
export type UserRunSummary = { diff: RunDiff } & Schemas["UserRunOut"];

/** GET /api/users/{id}/runs/summary — how many runs included this person, of how many exist. */
export type UserRunsCount = Schemas["UserRunsSummaryOut"];

/** One line of a run's activity log (GET /api/runs/{id}/log + the SSE stage stream).
 *
 *  `counts` is an engine-owned tally the server declares as an open map — see {@link RunStats} for
 *  why those stay described here. `seq` is the dedup key: several lines land in the same
 *  millisecond, so a timestamp alone collapsed "1/5" and "2/5" into one entry. */
export type RunLogEntry = {
  counts?: Record<string, number | string>;
} & Schemas["RunLogLineOut"];

/** What the request subsystem did with a wanted-but-missing title (Sonarr/Radarr). Overlaid onto a
 *  "not in your libraries" fate so a drop reads "→ requested from Radarr" instead of a dead end.
 *  pending = queued for the owner's approval; sent = asked of Sonarr/Radarr; rejected = dismissed. */
export type TraceRequestOutcome = Schemas["TraceRequestOut"];

/** GET /api/runs/{id}/users/{uid}/trace response. */
export type RunUserTraceResponse = {
  trace: RunUserTrace;
  breakdown: RunLibraryBreakdown[];
  /** Keyed "<tmdb_id>:<media_type>" — the trace overlays it onto "not in your libraries" drops. */
  requests: Record<string, TraceRequestOutcome>;
} & Schemas["RunUserTraceOut"];

// --- Requests inbox (Sonarr/Radarr) ---

/** GET /api/requests — one wanted-but-missing title in the Sonarr/Radarr approval inbox. */
export type RequestCandidate = Schemas["RequestCandidateOut"];

/** One person whose Plex Watchlist holds a title in the inbox. */
export type OnWatchlist = Schemas["OnWatchlistOut"];

/** GET /api/requests/watchlists — whose Watchlist the last read couldn't see. */
export type WatchlistStatus = Schemas["WatchlistsOut"];
export type RequestsAsked = Schemas["AskedOut"];

/** GET /api/requests: one page of one tab, plus the counts the filter controls need. */
// Key by key rather than `Omit`, which loses every named field of a schema that allows extra ones.
type PageFields = {
  [K in keyof Schemas["RequestPageOut"] as K extends "items" | "on_watchlist" ? never : K]: Schemas["RequestPageOut"][K];
};
export type RequestPage = { items: RequestCandidate[]; on_watchlist?: number } & PageFields;

/** GET /api/requests and /api/requests/ids query parameters, as the server names them. */
export type RequestListParams = NonNullable<
  paths["/api/requests"]["get"]["parameters"]["query"]
>;

/** POST /api/requests/send response. */
export type RequestSendResult = Schemas["SendOut"];

/** A durable acquisition claim that needs owner review after an uncertain external send. */
export type AcquisitionClaim = Schemas["AcquisitionClaimOut"];

export type AcquisitionClaimsPage = Schemas["AcquisitionClaimsOut"];

/**
 * GET /api/requests/status — live Arr state for the inbox's badges.
 *
 * `statuses` is keyed by request id (JSON object keys are strings), and `radarr`/`sonarr` say
 * whether that app answered at all: "off" is not configured, "unreachable" is configured and down.
 * Without the second half an all-empty `statuses` is ambiguous between "nothing is tracked" and
 * "the app never replied", and the inbox drew the same nothing for both.
 */
export type ArrStatus = Schemas["ArrStatusOut"];

// --- Setup wizard / auth ---

/** GET /api/setup/servers — a server plex.tv says this account can reach, with every advertised
 *  address already tried from where Shortlist actually runs — only the owner's network knows which
 *  one works. `machine_id` is null only if plex.tv ever omits `clientIdentifier` on the resource. */
export type PlexServer = Schemas["PlexServerOut"];

/** POST /api/setup/replace: connecting a replacement Plex server, and what it costs (`dry_run`) or cost. */
export type ReplaceRequest = Schemas["ReplaceRequest"];
export type ReplaceResult = Schemas["ReplaceOut"];

/** POST /api/setup/probe body. */
export type ProbeRequest = Schemas["ProbeRequest"];

/** One line of the wizard's step-1 checklist (`ProbeResult.checks`): did it pass, and what to say
 *  about it. */
export type ProbeCheck = Schemas["ProbeCheckOut"];

/** POST /api/setup/probe response. */
export type ProbeResult = Schemas["ProbeResultOut"];

/** POST /api/setup/link body. */
export type LinkRequest = Schemas["LinkRequest"];

/** GET/PUT /api/setup/state — wizard progress, persisted per step change. */
export type SetupState = Schemas["WizardState"];

/** POST /api/auth/pin. */
export type PinCreated = Schemas["PinOut"];

/**
 * GET /api/auth/pin/{id}. The Plex token is deliberately NOT here: the backend holds it
 * server-side for the setup session, so an XSS anywhere in this UI cannot steal it.
 */
export type PinStatus = Schemas["PinStatusOut"];

/** GET /api/auth/session. `login_required` answers "does this instance have anything worth
 *  protecting yet" — if not, the wizard opens without a login and connecting Plex claims it. */
export type Session = Schemas["SessionOut"];

/** The saved single sign-on provider. The client secret is never sent back, only `has_secret`. */
export type SsoSettings = Schemas["SsoSettingsOut"];

export type SsoSettingsInput = Schemas["SsoSettingsIn"];

/** Where to send the browser to sign in at the provider. */
export type SsoStart = Schemas["SsoStartOut"];

/** Owner API-token status. The token is revealable (stored encrypted at rest), so the owner-gated
 *  endpoint returns it in plaintext for the owner to unhide/copy — like Sonarr/Radarr's key. */
export type ApiTokenStatus = Schemas["ApiTokenStatusOut"];

/** The response to generating a token. */
export type ApiTokenCreated = Schemas["ApiTokenCreatedOut"];

// --- Assistant access ---

/** GET /assistant/grants: each connection with its activity. */
export type AssistantGrant = Schemas["GrantSummaryOut"];

/** What POST and PATCH /assistant/grants answer with: the authority alone, without the activity fields. */
export type AssistantGrantSaved = Schemas["GrantOut"];

export type AssistantStatus = Schemas["AssistantStatusOut"];

/** POST /assistant/grants, without the fields the app never sends. */
export type AssistantGrantCreate = Omit<Schemas["GrantCreateIn"], "expires_in_days">;

/** PATCH /assistant/grants/{grant_id}: a connection's role is all that changes. */
export type AssistantGrantUpdate = Schemas["GrantAccessPatchIn"];

export type AssistantCredentialCreated = Schemas["CredentialOut"];

export type AssistantConsentFlow = Schemas["ConsentFlowOut"];

export type AssistantChangeReview = Schemas["ChangeReviewOut"];

export type AssistantChangeApproved = Schemas["ApprovedChangeOut"];
export type AskAvailability = Schemas["AskStatusOut"];
export type AskApplied = Schemas["AskApplyOut"];

// --- AI plans ---
export type Plans = Schemas["PlansOut"];
export type Plan = Schemas["PlanOut"];
export type PlanChoice = Schemas["PlanChoiceOut"];
export type PlanSignIn = Schemas["PlanSignInOut"];
export type PlanModel = Schemas["PlanModelOut"];

// --- Dashboard / report ---

/** One alert in the bell menu (GET /api/notifications). */
export type AppNotification = Schemas["NotificationOut"];

/** `GET /api/notifications` — the firing alerts, plus every id already dismissed. The second list
 *  exists because the owner-shelf warning also renders inline on the Users page: both surfaces
 *  report one fact, so they dismiss as one. */
export type NotificationsPage = Schemas["NotificationsOut"];

/** `GET /api/notifications/whats-new` — the release notes the owner has not read since upgrading.
 *  `version` is the running build; `releases` is newest first and empty when nothing is unread. */
export type WhatsNew = Schemas["WhatsNewOut"];

/** Report windows, in days. "all" is lifetime. */
export type ReportWindow = Schemas["EffectivenessReportOut"]["window"];

/**
 * The dashboard effectiveness report — did delivered picks get watched?
 *
 * `overall.watched` counts picks WATCHED in the window, which is deliberately not the same set as
 * `overall.delivered`: a pick delivered last month and watched this week is a watch this week. The
 * one surviving ratio is `overall.landing`, measured over a MATURED cohort so its numerator and
 * denominator describe the same picks. `per_user` carries counts and no rate — at these sample sizes
 * a percentage is noise dressed as precision, and sorting by it put 1/31 above 3/103.
 */
export type EffectivenessReport = Schemas["EffectivenessReportOut"];

/** GET /api/report/deleted-rows — pick history left behind by a row that no longer exists. */
export type DeletedRowHistory = Schemas["DeletedRowOut"];

// --- System (logs, backups, jobs, schedule) ---

/** One parsed line from the rotating log file (GET /api/system/logs). A traceback is folded into
 *  the entry it belongs to, so `message` can span several lines. */
export type LogLine = Schemas["LogLineOut"];

export type LogPage = Schemas["LogsOut"];

export type Backup = Schemas["BackupOut"];
/** The restore waiting for the next start, if any (it is applied at boot, see `backups.apply_pending_restore`). */
export type PendingRestore = Schemas["PendingRestoreOut"];

export type VersionInfo = Schemas["VersionOut"];

/** A job's lifecycle state, shared by `JobOut` and `JobRunOut` (`JobStatus` on the server — a
 *  Python-side `Literal` alias, not itself a named schema component, so this derives from whichever
 *  of the two fields it happens to read). */
export type JobStatus = Schemas["JobOut"]["status"];

/** One background maintenance job (GET /api/system/jobs). Runs are NOT jobs — they have their own
 *  page. `queued` after a failure means it will be retried. */
export type Job = Schemas["JobOut"];

/** GET /api/system/jobs/catalog — one entry per job kind Shortlist knows how to run.
 *
 *  The Jobs page is organised by JOB, not by chronology: "is the roster sync healthy?" can't be
 *  answered from a flat list of the last 25 rows with every kind mixed together. */
export type JobCatalogEntry = {
  last: Job | null;
} & Schemas["JobCatalogEntryOut"];

/** POST /api/system/jobs — the job as it stood after the inline drain. `fixed`/`orphans` are the
 *  sync.check preview lists (and empty for every other kind); `orphans` is kept apart from `fixed`
 *  because deleting a departed user's collection is the one action that cannot be undone. */
export type JobResult = Schemas["JobRunOut"];

export type ScheduleResponse = Schemas["ScheduleOut"];

/** POST /api/system/uninstall response (also returned for dry-run previews). `rows_disabled` counts
 *  rows switched off so the next scheduled run can't rebuild what uninstall removed. */
export type UninstallResult = Schemas["UninstallOut"];

// --- Live events (GET /api/events, text/event-stream) ---
//
// The stream itself has no OpenAPI content type, but each event's payload is still a modelled
// schema (`RunUserStageEvent` aside — see the file header — it reuses RunLogEntry/RunLogLineOut).

/** Event `run.finished` — a run reached a terminal state. `aborted` is a cancel that still completed
 *  its privacy merge and promotion, so it is an outcome, not a failure — a consumer that folds it
 *  into "failed" (as `status !== "ok"`) is telling the owner their cancelled run broke. */
export type RunProgressEvent = Schemas["RunProgressEvent"];
export type RunFinishedEvent = Schemas["RunFinishedEvent"];

/** One live step streamed while a real uninstall runs (SSE `uninstall.progress`). */
export type UninstallProgressEvent = Schemas["UninstallProgressEvent"];

/**
 * Live progress for a Tools-page sync (SSE `sync.progress`).
 *
 * The watched sync is one determinate loop (`done`/`total` users). The users sync has two phases:
 * an indeterminate `fetch` (the opaque plex.tv round-trip), then a determinate `save` bar.
 */
export type SyncProgressEvent = Schemas["SyncProgressEvent"];

/** A Tools-page sync finished (SSE `sync.finished`). */
export type SyncFinishedEvent = Schemas["SyncFinishedEvent"];
/** One title this person was recommended and then played (`/api/users/{id}/outcomes`). */
export type UserPickOutcome = Schemas["UserPickOutcomeOut"];

/** GET /api/privacy/status — every account's share filter as plex.tv reports it right now. */
export type PrivacyStatus = Schemas["PrivacyStatusOut"];

/** One account on that screen. `state` is decided server-side so the copy lives in one place. */
export type AccountPrivacy = Schemas["AccountPrivacyOut"];

/** GET /api/events/log — one audit row. `message` is the writer's own diff; its keys depend on `scope`. */
export type AuditEvent = Schemas["EventOut"];

// ---------------------------------------------------------------------------
// Hand-written — the shapes the schema genuinely cannot describe.
//
// Engine-owned blobs and responses with no server model (see the file header). `RunUserStageEvent`
// below is an alias to a Generated type under its SSE-facing name.
// ---------------------------------------------------------------------------

// --- Engine-owned blobs (declared `dict` server-side, on purpose) ---

/** `Run.stats`. An open map on the server: which keys exist varies by DATA (Exa counts only when
 *  web search ran) and by AGE (legacy runs predate the token totals), so a model would either
 *  invent the absent ones or go stale. */
export interface RunStats {
  /** What the run was asked to cover, null meaning everything. Absent on older and assistant runs. */
  requested?: { user_ids: number[] | null; collection_ids: number[] | null; dry_run: boolean };
  users_ok: number;
  users_error: number;
  /** Built nothing, but nothing went wrong (no row was due for them). Absent on legacy runs. */
  users_skipped?: number;
  /** Shared rows, which the three counts of people leave out. Absent on legacy runs. */
  shared_ok?: number;
  shared_error?: number;
  shared_skipped?: number;
  /** Titles added to rows across all users this run. */
  titles_added?: number;
  /** Titles rotated out of rows across all users this run. */
  titles_removed?: number;
  /** Titles requested from Sonarr/Radarr this run (0 when requests are off). */
  titles_requested?: number;
  /** Warnings about incomplete Arr config (e.g. missing quality profile or root folder). */
  requests_warnings?: string[];
  /** How "0 requested" was arrived at. A bare zero reads the same whether nothing was missing, the
   *  floors emptied the pool, the rating gate ran out of lookups, or titles simply went to the inbox
   *  for approval — and only some of those are a problem. Absent on runs before 2026-08-18. */
  requests_wanted?: number;
  /** Titles that cleared the base floors (demand, year) — what the rating gate was handed. */
  requests_pool?: number;
  /** Of those, how many the rating gate actually rated. */
  requests_examined?: number;
  /** Live rating-API calls that cost quota; cached ratings are free and not counted. */
  requests_lookups?: number;
  /** MDBList stopped answering, so titles it had not already rated were not requested. */
  requests_ratings_unavailable?: boolean;
  /** Titles the pass held back instead of auto-sending. Includes ones already requested or already
   *  in the library, which wait nowhere; `requests_waiting` is the inbox count. */
  requests_queued?: number;
  /** Of those, the titles this run filed in the Requests inbox. Absent on runs recorded before it existed. */
  requests_waiting?: number;
  /** The same figures per row, which is what answers "why did THAT row send nothing". Absent when
   *  requests are off or the run never reached the request phase. */
  requests_by_row?: Record<
    string,
    {
      pool: number;
      examined: number;
      considered: number;
      /** What the caps allocated to this row — the figure that answers "did my row limit bind". */
      claimed: number;
      /** Of those, how many the Arr accepted; a claim can still fail at the send (the Arr refused it). */
      sent: number;
    }
  >;
  /** Total AI tokens this run cost (curate + the AI candidate sources). Absent on legacy runs. */
  llm_tokens?: number;
  /** The output share of `llm_tokens`, billed at a higher rate than input. Absent on runs before it was
   *  measured. */
  llm_output_tokens?: number;
  /** That total split by where it went: { curate, llm_web, llm_library }. */
  llm_tokens_by_step?: Record<string, number>;
  /** AI poster images drawn this run, and asked for and not got. */
  ai_posters_made?: number;
  ai_posters_failed?: number;
  /** External web searches run this run, whichever backend ran them (Exa or SearXNG). Counted per
   *  REQUEST rather than per token — that is what Exa bills and what SearXNG rate-limits — so it is
   *  shown separately. The key keeps its original `exa_` name so historic runs stay readable. */
  exa_searches?: number;
  /** Searches served from the shared cache (`WEB_SEARCH_CACHE_TTL_S`) instead of billed — "1 searched · N from cache". */
  exa_cache_hits?: number;
  /** Candidate source id to how many people it failed for. Absent when the run searched for nobody. */
  failed_sources?: Record<string, number>;
  /** Why the AI stopped answering partway, such as a plan at its limit. */
  ai_stopped?: string;
  /** Smart collections in a big TV library whose rule makes every row change slow. Absent when the run did
   *  not look; empty when it looked and found none. */
  slow_smart_collections?: {
    section_key: string;
    section_title: string;
    rating_key: string;
    title: string;
  }[];
  /** Set the moment a cancel is accepted, so ANY client — including a freshly loaded page, which has
   *  no mutation state — can show "Stopping…" instead of a live-looking Cancel that can only fail. */
  cancel_requested?: boolean;
}

/**
 * A user's collection diff (`RunUserOut.diff` / `UserRunOut.diff`, an open map server-side).
 *
 * Every field is optional: the API returns `{}` for a user the run left alone (no picks produced, so
 * no row was touched), not a diff of three empty lists.
 */
export interface RunDiff {
  added?: string[];
  removed?: string[];
  kept?: string[];
  /** Rows deleted because Plex could not hide them (wrong type for their library). */
  deleted?: string[];
  /** Leftover copies of a shared row removed beside it; the row itself is still live. Absent on older runs. */
  duplicates_removed?: string[];
}

/** One (row, library) slice of a user's run result: what changed in that library + its own picks.
 *  An element of `RunUserOut.breakdown`, which the server declares as a list of open maps — the
 *  engine owns the blob and it is empty on legacy runs. */
export interface RunLibraryBreakdown {
  row_slug: string;
  row_title: string;
  library_key: string;
  library_title: string;
  added: string[];
  /** Rating keys of the titles in `added`, which tell two same-named titles apart. Absent on runs
   *  recorded without them. */
  added_keys?: number[];
  removed: string[];
  kept: string[];
  deleted: string[];
  /** Leftover copies of a shared row removed from this library; the row itself is still live. Absent on
   *  older runs. */
  duplicates_removed?: string[];
  created: boolean;
  picks: Pick[];
  /** AI tokens the curate call for this (row, library) cost. Absent on legacy runs. */
  llm_tokens?: number;
}

/** One recent watch shown in a trace. */
export interface TraceWatch {
  title: string;
  media: string;
  /** Display name of the Plex library it lives in ("" when unknown — fall back to a media label). */
  library: string;
  year: number | null;
  watched_at: string | null;
  /** What they rated it in Plex, 0..10, or null/absent (a run before ratings were read). */
  rating?: number | null;
  /** Whether that rating is why it isn't a seed — narrower than `rating`, which is just shown. */
  rating_blocked?: boolean;
}

/** The rating policy one run used, as recorded at run time — not what Settings says today. */
export interface TraceRatings {
  /** "Respect Plex ratings" was on for this run. */
  enabled: boolean;
  /** Rating (0..10) at or below which a title stopped seeding; null when the feature was off. */
  threshold: number | null;
  /** False when the account's ratings look tool-written, so every one of them was ignored. */
  trusted: boolean;
  /** How many titles the rating actually dropped, across their whole history. */
  blocked: number;
  /** How many of their watches carry any rating at all — tells "on but never rated" from "on but fine". */
  rated: number;
  /** ...of which look typed by a person. Lower than `rated` on an account a tool has PARTLY written:
   *  the account stays trusted while the fractional values are skipped one by one, so any "none of
   *  their N are low" sentence has to count off this, not `rated`, or it speaks for uncounted values. */
  rated_human: number;
}

/** A seed derived from history — a history title used to find candidates. */
export interface TraceSeed {
  title: string;
  media: string;
  /** Display name of the Plex library it lives in ("" when unknown — fall back to a media label). */
  library: string;
  tmdb_id: number;
  weight: number;
  /** Read beside `weight` as "watched 4×, 3 days ago". `weight` is the decay of `recency_days` alone;
   *  `watch_count` is shown, never scored. */
  watch_count?: number;
  recency_days?: number;
  /** Days between their last watch of it and the run. Null when nothing dates the watch; absent on
   *  runs recorded before it existed, which fall back to `recency_days`. */
  days_ago?: number | null;
}

/** One title a source returned for a seed, tagged with its fate through selection. */
export interface TraceReturn {
  tmdb_id: number;
  title: string;
  /** Kept/dropped verdict (absent on legacy runs recorded before disposition tracking). */
  fate?: TraceFate;
  /** The numbers this title was judged on. Absent on runs recorded before they were stamped, and
   *  `year` is legitimately null for a title TMDB has no date for. */
  year?: number | null;
  rating?: number | null;
  /** The release-date multiplier applied to it: 1 when the setting was off or the year unknown. */
  age_weight?: number;
}

/** One seed's query against a source: what it searched for and a sample of what came back. */
export interface TraceSeedQuery {
  seed: string;
  media: string;
  returned: TraceReturn[];
  /** Total returned before the `returned` sample was capped — so the UI can say "+N more". */
  total: number;
}

/** What a cold-start row is drawn from, instead of searching. */
export type ColdOrigin = "popular" | "season" | "theme";

/** One candidate source's contribution in a gather. */
export interface TraceSource {
  source: string;
  /** "unavailable" = it is missing its setup, so it was not asked; `detail` says what is missing. */
  status: "ok" | "failed" | "unavailable";
  contributed: number;
  detail: string;
  /** `cold_start` only: what the cold rows were drawn from. Absent on runs that predate it. */
  drawn_from?: ColdOrigin[];
  /** Per-seed query sample (seeded TMDB/Trakt sources only; empty for discover/llm_web). */
  queries?: TraceSeedQuery[];
  /** Fate tally across this source's returned sample: {kept, already_watched, ...} counts. */
  disposition?: Record<string, number>;
  /** How many searches this source REALLY ran, per media. `queries` above is a capped display
   *  sample, so counting it and calling that the number of searches understates the run. */
  searched?: Record<string, number>;
}

/** One Exa search: the query sent for a seed and the titles it returned. */
export interface TraceWebSearch {
  seed: string;
  query: string;
  cached: boolean;
  returned: string[];
  /** Which group of their history this search was for. Absent on runs recorded before the history mix,
   *  which were all recent watches. */
  kind?: "recent" | "favourite" | "older";
}

/** One title the AI proposed from the web search, resolved to a real TMDB id, tagged with whether it
 *  made the library's shortlist (kept) or the reason it fell out — the same fate a TMDB/Trakt return
 *  carries. Hallucinations (no TMDB match) never reach here; they stay in `unresolved`. */
export interface TraceWebProposal {
  title: string;
  tmdb_id: number;
  media: string;
  fate?: TraceFate;
}

/** The web-search (llm_web) detail of a gather: what was searched and what the LLM proposed. */
export interface TraceWeb {
  mode: string;
  /** Which external backend actually ran ("exa" | "searxng" | "keenable"). Absent when the native tool did the
   *  searching, and on runs recorded before the trace carried it. Under `mode: "auto"` this is the
   *  only thing that says which of the two externals was used. */
  provider?: string;
  searches?: TraceWebSearch[];
  /** How many picks the AI was asked for from each group; present only when it was asked to split them. */
  shares?: { recent: number; favourite: number; older: number };
  rag_system?: string;
  rag_user?: string;
  proposed?: string[];
  native_proposed?: string[];
  resolved?: string[];
  unresolved?: string[];
  /** Resolved proposals with their fate through selection — kept into the row, or why they dropped. */
  proposals?: TraceWebProposal[];
  /** Titles whose search failed this gather (timeout, HTTP error). Absent when every search worked. */
  failed_seeds?: string[];
  /** Why the AI's reply was unusable, when the likely cause is known (a local model's too-small context window). */
  hint?: string;
  /** Set when the model chose nothing and `proposed` is the web search's own titles, saying why. */
  unpicked?: string;
}

/** One candidate pool a user's rows gathered (usually one, shared across rows). */
export interface TraceGather {
  pool: string;
  sources?: TraceSource[];
  discover_genres?: Record<string, string[]>;
  web?: TraceWeb;
}

/** The full pipeline trace for one user in one run (`RunUserTraceOut.trace`, an open map).
 *
 *  The engine owns this blob outright: stages have been added several times and every field is
 *  absent on runs recorded before it existed, which is exactly why the server does not model it. */
export interface RunUserTrace {
  history?: {
    total: number;
    recent: TraceWatch[];
    watched_movies: number;
    watched_shows: number;
    /** True distinct-title watched totals per library NAME, split by media type — exact per library
     *  even when several libraries share a media type. Absent on runs recorded before this was added. */
    watched_by_library?: Record<string, { movie: number; show: number }>;
    /** What Plex ratings did to this person's seeds on THIS run — recorded because the outcome can't
     *  be read back from the watch list: no dropped titles means the setting was off, or nothing was
     *  rated low, or the account's ratings were tool-written and disbelieved. Absent on older runs. */
    ratings?: TraceRatings;
  };
  seeds?: TraceSeed[];
  gathers?: TraceGather[];
  /** What happened to each (row, library) tonight and the settings that decided it. Absent on runs
   *  recorded before this was added, which the UI renders as nothing rather than as "rebuilt". */
  selection?: TraceSelection[];
  /** Slugs of rows whose don't-repeat and keep-out rules were set aside. Absent when none were, and on
   *  older runs. */
  exclusions_skipped?: string[];
}

/** One row+library's outcome for a run: which branch the engine took, and the settings behind it. */
export interface TraceSelection {
  row: string;
  library: string;
  /** `rebuilt` (built fresh) · `carried_forward` (redelivered untouched — not its refresh night) ·
   *  `refreshed` (kept the strongest two-thirds, swapped the rest) · `settings_changed` (rebuilt
   *  early because a setting that decides contents was edited) · `seed_moved` (a row named after a
   *  watch, rebuilt because that watch changed) · `held_idle` (it WAS its refresh night, but the
   *  person has watched nothing since the row was built) · `cold_start` · `requests` · `watchlist` ·
   *  `sources_unreadable` (a requests row left alone because a request source could not be read). */
  decision:
    | "rebuilt"
    | "carried_forward"
    | "refreshed"
    | "settings_changed"
    | "seed_moved"
    | "held_idle"
    | "cold_start"
    | "requests"
    | "watchlist"
    | "sources_unreadable";
  size: number;
  delivered: number;
  candidates?: number;
  cut_cap?: number;
  carried?: number;
  new?: number;
  /** What the CADENCE said, not what happened — a `held_idle` row is `true` here. */
  refresh_night?: boolean;
  /** The row was not shown in this library: fewer titles fit (`found`) than its minimum (`needed`). */
  below_min?: { found: number; needed: number };
  rebuild_every_days?: number | null;
  /** This row's idle ceiling in days; null when the hold is off for it. */
  idle_hold_days?: number | null;
  recency?: number;
  watched_pct?: number;
  pick_order?: string;
  rewatch?: boolean;
  /** Rewatch rows only: finished titles this library could offer tonight, and how many of those the
   *  cooldown held back because they were finished within `rewatch_cooldown_days`. */
  rewatches?: number;
  cooling?: number;
  rewatch_cooldown_days?: number;
  /** `cold_start` only: what this row was drawn from. Absent on runs that predate it. */
  drawn_from?: ColdOrigin[];
  unstarted_only?: boolean;
  /** `requests` rows only: every request of theirs the run looked at for this library, and what
   *  became of each. Nothing is searched for a requests row, so this is the whole story. */
  requests?: TraceRequest[];
  /** `requests` rows only: the row's `requests_window_days` on the night, behind any `too_old`. */
  requests_window_days?: number;
  /** `watchlist` rows only: every saved title the run looked at for this library. */
  watchlist?: TraceWatchlistTitle[];
}

/** One saved title a watchlist row considered (`engine/rows/watchlist.py`). */
export interface TraceWatchlistTitle {
  tmdb_id: number;
  media_type: "movie" | "show";
  title: string;
  /** A requests row's vocabulary (`TraceRequest.result`). */
  result: string;
}

/** One request a Your requests row considered (`engine/rows/requested.py`). */
export interface TraceRequest {
  tmdb_id: number;
  media_type: "movie" | "show";
  title: string;
  /** When they asked (ISO), null for a title found only by its tag. */
  asked_at: string | null;
  /** When it reached the server (ISO), null if it has not. */
  landed_at: string | null;
  found_in: ("overseerr" | "tag")[];
  /** `in_row` · `not_on_plex` · `season_not_landed` · `watched` · `too_old` · `hidden` ·
   *  `over_size` — see {@link requestResultLabel} in `lib/trace.ts`. */
  result: string;
}

// --- SSE payloads (GET /api/events) ---

/** Event `run.user.stage` — the SAME object the activity log carries. The buffer's sink stamps `seq`
 *  on the entry in place before the bus publishes it, so this is that type rather than a second,
 *  drifting declaration of it. */
export type RunUserStageEvent = RunLogEntry;

// ---------------------------------------------------------------------------
// Frontend-only — unions and aliases the UI invents.
//
// The server types every one of these fields as a bare `str`, so the schema cannot narrow them:
// these are the UI's own vocabulary for the values it knows the engine produces, and a value
// outside a union here is a UI bug, not an API change. Each could be retired by a `Literal[...]`
// on the Python side.
// ---------------------------------------------------------------------------

/** What happened to a candidate a source returned: kept into the pool, or dropped and why. */
export type TraceFate =
  | "kept"
  | "already_watched"
  | "not_in_your_libraries"
  | "excluded_genre"
  | "lost_ranking_cutoff"
  | "hidden_by_their_restrictions"
  | "not_in_season"
  | "outside_row_limits"
  | "not_returned";

/** The services POST /api/settings/test/{service} accepts (a path parameter typed `str`). */
export type TestableService =
  | "plex"
  | "tautulli"
  | "tmdb"
  | "llm"
  | "radarr"
  | "sonarr"
  | "overseerr"
  | "mdblist"
  | "trakt"
  | "exa"
  | "searxng"
  | "keenable"
  | "native_search"
  // Not a ping like the rest: it really posts a test message to the owner's webhook, deliberately, so
  // the button exercises the same path a failed run does.
  | "notify";

// --- Support Mode -------------------------------------------------------------------------
//
// Every tool response carries `text`: the fixed-width block the "Copy for support" button puts on
// the clipboard. It is rendered by the SERVER, not assembled here, so the format a maintainer reads
// is decided and unit-tested in one place and cannot drift between the API and the UI.

export type SupportStatus = Schemas["StatusOut"];

export type SupportHealthCheck = Schemas["SupportHealthCheckOut"];

export type SupportHealth = Schemas["SupportHealthOut"];

export type SupportTitleDelivery = Schemas["SupportTitleDeliveryOut"];

export type SupportTitleRow = Schemas["SupportTitleRowOut"];

export type SupportTitleLookup = Schemas["SupportTitleLookupOut"];

export type SupportPersonLibrary = Schemas["SupportPersonLibraryOut"];

export type SupportPerson = Schemas["SupportPersonOut"];

export type SupportLibrary = Schemas["SupportLibraryOut"];

export type SupportLibraries = Schemas["SupportLibrariesOut"];

export type SupportRowSetting = Schemas["SupportRowSettingOut"];

export type SupportRows = Schemas["SupportRowSettingsOut"];

/**
 * Any support check's response.
 *
 * Every check returns its own fields PLUS `text` — the fixed-width block the copy button puts on
 * the clipboard, rendered server-side. The page reads them all through one generic panel and only
 * ever touches `text` and a handful of per-check flags (`flagged`, `never_read`, `problems`, …),
 * which `verdictFor()` looks up by id. Declaring a near-identical interface per check would add no
 * safety over that, since the panel is generic by design.
 */
export interface SupportResult {
  text: string;
  [key: string]: unknown;
}

/** Type-ahead data for the "Have an issue?" checks that take a person or a title. */
export type SupportSuggestions = Schemas["SupportSuggestionsOut"];

/** GET /api/email. Addresses are masked. */
export type EmailStatus = Schemas["EmailStatusOut"];
export type EmailProvider = Schemas["EmailProviderOut"];
export type EmailConnect = Schemas["EmailConnectIn"];
export type MailServerLookup = Schemas["EmailServerOut"];
export type MicrosoftCode = Schemas["MicrosoftStartOut"];
export type MicrosoftCheck = Schemas["MicrosoftCheckOut"];
export type LibraryStatus = Schemas["LibraryStatusOut"];
export type LibraryFound = Schemas["LibraryFoundOut"];
export type LibraryMatch = Schemas["LibraryMatchOut"];
export type LibraryRead = Schemas["LibraryReadOut"];
export type LibraryReadRequest = Schemas["LibraryReadIn"];
export type LibraryFilterOptions = Schemas["LibraryFiltersOut"];
export type LibrarySort = "best" | "imdb" | "newest" | "added" | "shortest";
/** What a library search is narrowed and ordered by. Anything left out is not applied. */
export type LibraryFilters = {
  min_rating?: number;
  genre?: string;
  age_rating?: string;
  country?: string;
  year_from?: number;
  year_to?: number;
  max_minutes?: number;
  sort?: LibrarySort;
};
export type EmailPreview = Schemas["EmailPreviewOut"];
export type EmailPreviewTitle = Schemas["EmailTitleOut"];
/** The email as its form stands, before anything is saved. */
export type EmailDraft = Required<{
  [K in Exclude<keyof Schemas["EmailPreviewIn"], "user_id">]: NonNullable<Schemas["EmailPreviewIn"][K]>;
}>;
export type EmailRequestDraft = Omit<Schemas["EmailRequestPreviewIn"], "user_id">;
export type RequestEmailKind = EmailRequestDraft["email"];
export type EmailRequestPreview = Schemas["EmailRequestPreviewOut"];
export type EmailTestResult = Schemas["EmailTestOut"];
/** The look a template starts with. */
export type EmailLook = {
  [K in "style" | "button_color" | "request_button_color" | "image_position" | "descriptions"]: EmailDraft[K];
};
/** GET /api/email/template: the starter, what a template can show, and earlier saved ones. */
export type EmailTemplate = Schemas["EmailTemplateOut"];
export type EmailTemplateValue = Schemas["EmailTemplateValueOut"];
export type EmailTemplateProblem = Schemas["EmailTemplateProblemOut"];
export type EmailTemplateAnswer = Schemas["EmailTemplateAskOut"];
export type EmailImageSaved = Schemas["EmailImageOut"];
export type EmailSendStarted = Schemas["EmailSendOut"];

/** GET /api/trailers, and the answer to turning Row in Plex on or off. */
export type TrailerStatus = Schemas["TrailerStatusOut"];
export type TrailerLook = Schemas["TrailerLookOut"];
export type TrailerOn = Schemas["TrailerOnIn"];

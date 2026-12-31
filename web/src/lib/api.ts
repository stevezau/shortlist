import type { components } from "./api-schema";
import type {
  EmailImageSaved,
  EmailSendStarted,
  EmailConnect,
  EmailDraft,
  EmailLook,
  EmailPreview,
  EmailRequestDraft,
  EmailRequestPreview,
  RequestEmailKind,
  EmailStatus,
  EmailTemplate,
  EmailTemplateAnswer,
  EmailTestResult,
  LibraryFilterOptions,
  LibraryFilters,
  LibraryFound,
  LibraryRead,
  LibraryReadRequest,
  LibraryStatus,
  MailServerLookup,
  MicrosoftCheck,
  MicrosoftCode,
  TrailerLook,
  TrailerOn,
  TrailerStatus,
  AcceptedSuggestion,
  RowRefresh,
  AgentInstructions,
  AgentRun,
  MovieNight,
  MovieNightEndsInput,
  MovieNightInput,
  MovieNightPreview,
  MovieNightPreviewInput,
  AgentStatus,
  AgentTryInput,
  AssistantConsentDecided,
  AssistantGrantRevoked,
  BackupCreated,
  BackupRestored,
  BlockedSeedsResult,
  BulkEnabledResult,
  ClearedDeletedRows,
  CuratorModels,
  ClearedErrors,
  ClearedErrorsStatus,
  Dismissed,
  LibraryCollection,
  PatchedUser,
  PosterUploaded,
  RequestsCleared,
  RequestSentAgain,
  ClaimReleased,
  RequestsDeleted,
  RequestsRejected,
  RequestsRestored,
  RowOverrideSaved,
  RunCancelled,
  RunsDeleted,
  SyncStarted,
  UserRemoved,
  UserSyncResult,
  Job,
  PrivacyStatus,
  AuditEvent,
  UserPickOutcome,
  RowEffectiveness,
  JobCatalogEntry,
  JobResult,
  JobStatus,
  ApiTokenCreated,
  ApiTokenStatus,
  AssistantConsentFlow,
  AskApplied,
  AskAvailability,
  Plans,
  PlanModel,
  PlanSignIn,
  AssistantChangeApproved,
  AssistantChangeReview,
  AssistantCredentialCreated,
  AssistantGrant,
  AssistantGrantCreate,
  AssistantGrantSaved,
  AssistantGrantUpdate,
  AssistantStatus,
  NotificationsPage,
  WhatsNew,
  ArrOptions,
  RowSources,
  RequestListParams,
  RequestPage,
  WatchlistStatus,
  SeerrOptions,
  Backup,
  PendingRestore,
  DeletedRowHistory,
  EffectivenessReport,
  OwnedCollectionsAudit,
  PlexLibrary,
  PlexCollectionMatch,
  LibraryTitle,
  Season,
  SeasonDate,
  SeasonInput,
  SeasonName,
  SeasonPreset,
  WebPromptPreview,
  WebPromptPreviewInput,
  SeasonPreview,
  SeasonPreviewInput,
  HoldPreview,
  HoldPreviewInput,
  TmdbCompany,
  TmdbTag,
  Theme,
  ThemeCapabilities,
  ThemeRef,
  ThemeRotation,
  ThemePreview,
  ThemePreviewInput,
  ThemePrompts,
  ThemeSaveInput,
  ConnectionTestResult,
  DateRule,
  LinkRequest,
  PinCreated,
  CleanupResult,
  Collection,
  CollectionBody,
  ImageProviderStatus,
  PosterInput,
  PinStatus,
  PlexServer,
  ReplaceRequest,
  ReplaceResult,
  ProbeRequest,
  ProbeResult,
  ArrStatus,
  RequestsAsked,
  RequestSendResult,
  AcquisitionClaimsPage,
  Run,
  RunCreated,
  RunDetail,
  RunLogEntry,
  LogPage,
  RunRequest,
  ReportWindow,
  RunsSummary,
  ScheduleResponse,
  RunUserTraceResponse,
  HistoryMixOut,
  RowOverridePatch,
  SupportHealth,
  SupportLibraries,
  SupportPerson,
  SupportResult,
  SupportSuggestions,
  SupportRows,
  SupportStatus,
  SupportTitleLookup,
  Session,
  Settings,
  SetupState,
  SsoSettings,
  SsoSettingsInput,
  SsoStart,
  TestableService,
  TitleMatch,
  UninstallResult,
  User,
  WizardFacts,
  VersionInfo,
  UserPatch,
  UserRow,
  UserRunsCount,
  UserRunSummary,
  HomeUserCandidate,
  TransferResult,
  WatchItem,
  WatchSnapshot,
  WatchedFilters,
  WatchedPage,
  RowIdeas,
  Suggestions,
} from "./types";

import { basePath } from "./base-path";

/**
 * Error thrown for any failed API call, normalized so the UI can always show
 * a plain-English message. `status` is 0 when the server was unreachable.
 */
/** The refusals the pages treat differently from any other (`server/coded_error.py`). */
export const ERROR_CODE = {
  plexNotConnected: "plex_not_connected",
  tmdbKeyMissing: "tmdb_key_missing",
  seasonNameTaken: "season_name_taken",
} as const;

export class ApiError extends Error {
  readonly status: number;
  /** The server accepted the work and will finish it later, so this is not a failure. */
  readonly queued: boolean;
  /** One of {@link ERROR_CODE} when the server sent one. */
  readonly code: string | null;

  constructor(
    status: number,
    message: string,
    { queued = false, code = null }: { queued?: boolean; code?: string | null } = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.queued = queued;
    this.code = code;
  }
}

/**
 * The plain-English message for a caught error: an {@link ApiError}'s own normalized message, or
 * the caller's fallback for anything else. Replaces the `error instanceof ApiError ? … : …` ternary
 * that was repeated at every mutation/query error site.
 */
export function apiErrorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function trimTrailingSlash(value: string): string {
  return value.endsWith("/") ? value.slice(0, -1) : value;
}

// Base path is configurable for subpath deployments (APP_BASE_PATH behind a
// reverse proxy). Defaults to the path the server injected; override at build time
// with VITE_API_BASE.
const apiBase = trimTrailingSlash(
  (import.meta.env.VITE_API_BASE as string | undefined) ?? basePath,
);

export function apiUrl(path: string): string {
  return `${apiBase}${path}`;
}

/** What a reverse proxy's status actually means, in the terms the person can act on. */
function proxyErrorMessage(status: number): string {
  if (status === 502 || status === 503 || status === 504) {
    return "Shortlist didn't answer (it may be restarting, or the request timed out). Try again in a moment.";
  }
  return `A proxy between your browser and Shortlist returned ${status}. Try again, and check your reverse proxy if it keeps happening.`;
}

/** FastAPI's own body validation sends a list, one entry per bad field. Its `input` is the value that was
 *  sent, which can be a key or a token, so only the field and the reason are shown. */
function validationMessage(detail: unknown[]): string {
  return detail
    .flatMap((entry) => {
      const { loc, msg } = (entry ?? {}) as { loc?: unknown; msg?: unknown };
      if (typeof msg !== "string" || !msg) return [];
      const field = Array.isArray(loc)
        ? loc.filter((part): part is string => typeof part === "string" && part !== "body").at(-1)
        : undefined;
      return [field ? `${field}: ${msg}` : msg];
    })
    .join("; ");
}

/** What a refusal's body says beside `detail`. Read from the body: a proxy sends 503 too. */
async function refusalFlags(response: Response): Promise<{ queued: boolean; code: string | null }> {
  try {
    const body: unknown = await response.clone().json();
    if (typeof body === "object" && body !== null) {
      const { queued, code } = body as Record<string, unknown>;
      return { queued: queued === true, code: typeof code === "string" ? code : null };
    }
  } catch {
    // Not ours: a proxy's error page says neither.
  }
  return { queued: false, code: null };
}

async function errorMessageFrom(response: Response): Promise<string> {
  try {
    const body: unknown = await response.clone().json();
    if (typeof body === "object" && body !== null) {
      const detail = (body as Record<string, unknown>).detail;
      if (typeof detail === "string" && detail.length > 0) return detail;
      if (Array.isArray(detail)) {
        const message = validationMessage(detail);
        if (message) return message;
      }
    }
  } catch {
    // Not JSON — fall through to text.
  }
  try {
    const text = await response.text();
    // An HTML body is never ours — it is a reverse proxy's own error page, and dumping it put an
    // Apache banner and the server's HOSTNAME on screen where a diagnostic report was expected
    // (seen for real: a 502 during a container restart rendered
    // "Apache/2.4.66 (Ubuntu) Server at <host> Port 443" into the panel). Someone screenshotting
    // that into a public issue publishes their hostname, so the body is dropped and the status
    // explained instead.
    if (/^\s*(<!doctype|<html)/i.test(text))
      return proxyErrorMessage(response.status);
    if (text.length > 0 && text.length <= 500) return text;
  } catch {
    // Unreadable body — fall through to the status line.
  }
  return `The server responded with ${response.status} ${response.statusText}`.trim();
}

const UNREADABLE = "The server returned a response Shortlist could not read.";

/** The one `fetch` to our API: adds the CSRF header, and turns a refusal or an unreachable server into an
 *  {@link ApiError}. */
async function send(path: string, init?: RequestInit): Promise<Response> {
  const method = (init?.method ?? "GET").toUpperCase();
  const mutating =
    method !== "GET" && method !== "HEAD" && method !== "OPTIONS";

  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      ...init,
      headers: {
        Accept: "application/json",
        // Backend rejects any mutation without this header (CSRF guard).
        ...(mutating ? { "x-shortlist-csrf": "1" } : {}),
        // Only for a JSON body: the browser sets a FormData upload's own multipart boundary.
        ...(typeof init?.body === "string" ? { "Content-Type": "application/json" } : {}),
        ...init?.headers,
      },
    });
  } catch (error) {
    // `fetch` rejects with a TypeError when the request never got an answer.
    if (!(error instanceof TypeError)) throw error;
    throw new ApiError(
      0,
      "Couldn't reach the Shortlist server. Check that it is running.",
    );
  }

  if (!response.ok) {
    const flags = await refusalFlags(response);
    throw new ApiError(response.status, await errorMessageFrom(response), flags);
  }
  return response;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await send(path, init);

  if (response.status === 204) {
    return undefined as T;
  }

  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(response.status, UNREADABLE);
  }
}

/** `?words=heat&min_rating=7`, leaving out whatever is empty; "" when everything is. */
function libraryQuery(params: Record<string, string | number | null | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `?${text}` : "";
}

/** `?a=1&b=2` for the inbox endpoints. An array repeats its key; an unset value is left out, and an empty
 *  string is kept because `language=` means "no language recorded". */
function requestQuery(params: RequestListParams): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    for (const item of Array.isArray(value) ? value : [value]) {
      query.append(key, String(item));
    }
  }
  const text = query.toString();
  return text ? `?${text}` : "";
}

export const api = {
  // --- Auth ---
  createPin: (): Promise<PinCreated> =>
    request("/api/auth/pin", { method: "POST" }),

  getPin: (id: number): Promise<PinStatus> => request(`/api/auth/pin/${id}`),

  getSession: (): Promise<Session> => request("/api/auth/session"),

  logout: (): Promise<void> => request("/api/auth/logout", { method: "POST" }),

  // --- Single sign-on ---
  getSsoSettings: (): Promise<SsoSettings> => request("/api/auth/sso/settings"),

  putSsoSettings: (body: SsoSettingsInput): Promise<SsoSettings> =>
    request("/api/auth/sso/settings", { method: "PUT", body: JSON.stringify(body) }),

  connectSso: (): Promise<SsoStart> => request("/api/auth/sso/connect", { method: "POST" }),

  disconnectSso: (): Promise<SsoSettings> => request("/api/auth/sso/connect", { method: "DELETE" }),

  startSsoLogin: (): Promise<SsoStart> => request("/api/auth/sso/login", { method: "POST" }),

  // --- Assistant access (browser owner session only) ---
  getAssistantStatus: (): Promise<AssistantStatus> =>
    request("/api/assistant/status"),

  /** Turn assistant access on at this address, or off with "". */
  saveAssistantAddress: (address: string): Promise<AssistantStatus> =>
    request("/api/assistant/address", { method: "PUT", body: JSON.stringify({ address }) }),

  getAssistantGrants: (): Promise<AssistantGrant[]> =>
    request("/assistant/grants"),

  createAssistantGrant: (body: AssistantGrantCreate): Promise<AssistantGrantSaved> =>
    request("/assistant/grants", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateAssistantGrant: (grantId: string, body: AssistantGrantUpdate): Promise<AssistantGrantSaved> =>
    request(`/assistant/grants/${encodeURIComponent(grantId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  issueAssistantCredential: (
    grantId: string,
    expiresInDays = 90,
  ): Promise<AssistantCredentialCreated> =>
    request(`/assistant/grants/${encodeURIComponent(grantId)}/credentials`, {
      method: "POST",
      body: JSON.stringify({ expires_in_days: expiresInDays }),
    }),

  revokeAssistantGrant: (grantId: string): Promise<AssistantGrantRevoked> =>
    request(`/assistant/grants/${encodeURIComponent(grantId)}/revoke`, {
      method: "POST",
    }),

  removeAssistantGrant: (grantId: string): Promise<void> =>
    request(`/assistant/grants/${encodeURIComponent(grantId)}`, {
      method: "DELETE",
    }),

  beginAssistantConsent: (
    body: Record<string, string>,
  ): Promise<AssistantConsentFlow> =>
    request("/assistant/oauth/authorize", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  decideAssistantConsent: (body: {
    flow_id: string;
    csrf_token: string;
    approved: boolean;
    grant_id: string | null;
    new_connection?: { name: string; access_role: "view" | "manage" };
  }): Promise<AssistantConsentDecided> =>
    request("/assistant/oauth/consent", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getAssistantChange: (changeId: string): Promise<AssistantChangeReview> =>
    request(`/api/assistant/changes/${encodeURIComponent(changeId)}`),

  approveAssistantChange: (changeId: string): Promise<AssistantChangeApproved> =>
    request(`/api/assistant/changes/${encodeURIComponent(changeId)}/approve`, {
      method: "POST",
    }),

  // --- Ask Shortlist ---
  getAsk: (): Promise<AskAvailability> => request("/api/assistant/ask"),

  getPlans: (): Promise<Plans> => request("/api/plans"),
  startPlanSignIn: (planId: string): Promise<PlanSignIn> =>
    request(`/api/plans/${encodeURIComponent(planId)}/sign-in`, { method: "POST" }),
  pastePlanCode: (code: string): Promise<PlanSignIn> =>
    request("/api/plans/sign-in/code", { method: "POST", body: JSON.stringify({ code }) }),
  /** Stops a sign-in under way, or puts away how the last one went. */
  cancelPlanSignIn: (): Promise<void> => request("/api/plans/sign-in", { method: "DELETE" }),
  savePlan: (body: { model?: string; use?: true }): Promise<Plans> =>
    request("/api/plans/current", { method: "PUT", body: JSON.stringify(body) }),
  getPlanModels: (): Promise<PlanModel[]> => request("/api/plans/current/models"),
  testPlan: (): Promise<ConnectionTestResult> => request("/api/plans/current/test", { method: "POST" }),
  signOutOfPlan: (): Promise<{ revoked: boolean }> => request("/api/plans/current/sign-out", { method: "POST" }),

  startOpenRouterSignIn: (): Promise<components["schemas"]["OpenRouterSignInOut"]> =>
    request("/api/openrouter/sign-in", { method: "POST" }),
  finishOpenRouterSignIn: (code: string): Promise<components["schemas"]["ConnectionTestOut"]> =>
    request("/api/openrouter/sign-in/finish", { method: "POST", body: JSON.stringify({ code }) }),

  applyAskChange: (changeId: string, contentHash: string): Promise<AskApplied> =>
    request(`/api/assistant/ask/changes/${encodeURIComponent(changeId)}/apply`, {
      method: "POST",
      body: JSON.stringify({ content_hash: contentHash }),
    }),

  // --- Setup wizard ---
  /** Servers this account can see, each advertised address already probed for reachability. */
  getServers: (): Promise<PlexServer[]> => request("/api/setup/servers"),

  setupProbe: (body: ProbeRequest): Promise<ProbeResult> =>
    request("/api/setup/probe", { method: "POST", body: JSON.stringify(body) }),

  setupLink: (body: LinkRequest): Promise<void> =>
    request("/api/setup/link", { method: "POST", body: JSON.stringify(body) }),

  replaceServer: (body: ReplaceRequest): Promise<ReplaceResult> =>
    request("/api/setup/replace", { method: "POST", body: JSON.stringify(body) }),

  getSetupState: (): Promise<SetupState> => request("/api/setup/state"),

  putSetupState: (state: SetupState): Promise<SetupState> =>
    request("/api/setup/state", {
      method: "PUT",
      body: JSON.stringify(state),
    }),

  // --- Sharing and privacy ---
  getPrivacyStatus: (): Promise<PrivacyStatus> =>
    request("/api/privacy/status"),

  // --- Email ---
  getEmailStatus: (): Promise<EmailStatus> => request("/api/email"),
  getEmailPreview: (userId: number, draft: EmailDraft): Promise<EmailPreview> =>
    request("/api/email/preview", { method: "POST", body: JSON.stringify({ user_id: userId, ...draft }) }),
  trailerClipUrl: (heading: string, line: string): string =>
    apiUrl(`/api/trailers/clip.png?${new URLSearchParams({ heading, line })}`),
  emailImageUrl: (version: string): string => apiUrl(`/api/email/image?v=${encodeURIComponent(version)}`),
  uploadEmailImage: (file: File): Promise<EmailImageSaved> => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/email/image", { method: "POST", body: form });
  },
  deleteEmailImage: (): Promise<EmailImageSaved> => request("/api/email/image", { method: "DELETE" }),
  sendEmailTest: (): Promise<EmailTestResult> => request("/api/email/test", { method: "POST" }),
  sendEmailDraft: (userId: number, draft: EmailDraft): Promise<EmailTestResult> =>
    request("/api/email/test", { method: "POST", body: JSON.stringify({ user_id: userId, ...draft }) }),
  getRequestEmailPreview: (userId: number, draft: EmailRequestDraft): Promise<EmailRequestPreview> =>
    request("/api/email/requests/preview", { method: "POST", body: JSON.stringify({ user_id: userId, ...draft }) }),
  sendRequestEmailDraft: (userId: number, draft: EmailRequestDraft): Promise<EmailTestResult> =>
    request("/api/email/requests/test", { method: "POST", body: JSON.stringify({ user_id: userId, ...draft }) }),
  /** `email` is left out for the picks email. */
  getEmailTemplate: (look: EmailLook, email?: RequestEmailKind): Promise<EmailTemplate> => {
    const query = new URLSearchParams({ ...look, descriptions: String(look.descriptions), ...(email && { email }) });
    return request(`/api/email/template?${query}`);
  },
  askEmailTemplate: (body: { template: string; change: string; email?: RequestEmailKind }): Promise<EmailTemplateAnswer> =>
    request("/api/email/template/ask", { method: "POST", body: JSON.stringify(body) }),
  sendEmailNow: (userIds: number[]): Promise<EmailSendStarted> =>
    request("/api/email/send", { method: "POST", body: JSON.stringify({ user_ids: userIds }) }),
  connectEmail: (body: EmailConnect): Promise<EmailTestResult> =>
    request("/api/email/connect", { method: "POST", body: JSON.stringify(body) }),
  lookupEmail: (address: string): Promise<MailServerLookup | null> =>
    request("/api/email/lookup", { method: "POST", body: JSON.stringify({ address }) }),
  startMicrosoftSignIn: (): Promise<MicrosoftCode> => request("/api/email/microsoft/start", { method: "POST" }),
  checkMicrosoftSignIn: (): Promise<MicrosoftCheck> => request("/api/email/microsoft/check", { method: "POST" }),
  disconnectEmail: (): Promise<unknown> => request("/api/email/disconnect", { method: "POST" }),

  // --- Library ---
  getLibraryStatus: (): Promise<LibraryStatus> => request("/api/library/status"),
  searchLibraryTitles: (
    words: string,
    media: "movie" | "show" | null,
    filters: LibraryFilters,
  ): Promise<LibraryFound> => request(`/api/library/search${libraryQuery({ words, media, ...filters })}`),
  readLibrarySearch: (search: LibraryReadRequest): Promise<LibraryRead> =>
    request("/api/library/search/read", { method: "POST", body: JSON.stringify(search) }),
  getAlikeTitles: (
    of: "movie" | "show",
    tmdbId: number,
    media: "movie" | "show" | null,
    filters: LibraryFilters,
  ): Promise<LibraryFound> => request(`/api/library/alike/${of}/${tmdbId}${libraryQuery({ media, ...filters })}`),
  getLibraryFilters: (media: "movie" | "show" | null): Promise<LibraryFilterOptions> =>
    request(`/api/library/filters${libraryQuery({ media })}`),

  // --- Trailers ---
  getTrailerStatus: (): Promise<TrailerStatus> => request("/api/trailers"),
  getTrailerSetup: (folder: string): Promise<TrailerLook> =>
    request(`/api/trailers/setup?${new URLSearchParams({ folder })}`),
  turnTrailersOn: (body: TrailerOn): Promise<TrailerStatus> =>
    request("/api/trailers/on", { method: "POST", body: JSON.stringify(body) }),
  turnTrailersOff: (): Promise<TrailerStatus> => request("/api/trailers/off", { method: "POST" }),

  // --- Users ---
  getUsers: (): Promise<User[]> => request("/api/users"),

  patchUser: (id: number, patch: UserPatch): Promise<PatchedUser> =>
    request(`/api/users/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  /** File away someone Plex no longer lists: drops their picks and run history and hides them from
   *  the list. Not a delete — the users row anchors the pre-Shortlist filter snapshot uninstall
   *  reads. Refused (409) for anyone still on the share. */
  removeUser: (
    id: number,
  ): Promise<UserRemoved> => request(`/api/users/${id}`, { method: "DELETE" }),

  /** Enable or disable every user at once. Disabling also removes their rows from Plex. */
  setAllUsersEnabled: (
    enabled: boolean,
  ): Promise<BulkEnabledResult> =>
    request("/api/users/set-enabled", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  /** Re-pull shared + Home users (and the owner) from plex.tv/Tautulli. Returns how many rows the
   *  sync added vs. updated, and the total roster size, so the UI can report a real result. */
  syncUsers: (): Promise<UserSyncResult> => request("/api/users/sync", { method: "POST" }),

  // --- Background jobs ---
  getJobs: (
    kind?: string,
    limit = 25,
    status?: JobStatus | "active",
    excludeRoutine = false,
    /** A cursor: the id of the oldest job already held, to get the page older than it. */
    beforeId?: number,
  ): Promise<Job[]> =>
    request(
      `/api/system/jobs?limit=${limit}` +
        (kind ? `&kind=${encodeURIComponent(kind)}` : "") +
        // Server-side, not a client filter over a fetched page: the "N failed" badge counts every
        // failed row in the table, and on a real server all eight sat past the newest hundred.
        (status ? `&status=${encodeURIComponent(status)}` : "") +
        // Same reason, other direction: `watch.reconcile` was 165 of 197 jobs in a day, so the
        // newest page the header polls was almost all reconciles. Failures still come through.
        (excludeRoutine ? "&exclude_routine=true" : "") +
        (beforeId === undefined ? "" : `&before_id=${beforeId}`),
    ),

  /** Every job Shortlist can run, with its schedule and how it went last time. */
  getJobCatalog: (): Promise<JobCatalogEntry[]> =>
    request("/api/system/jobs/catalog"),

  runJob: (
    kind: string,
    payload: Record<string, unknown> = {},
    background = false,
  ): Promise<JobResult> =>
    request("/api/system/jobs", {
      method: "POST",
      body: JSON.stringify({ kind, payload, background }),
    }),

  blockSeed: (
    userId: number,
    seed: { tmdbId: number; title: string; mediaType?: string; year?: number },
  ): Promise<BlockedSeedsResult> =>
    request(`/api/users/${userId}/blocked-seeds`, {
      method: "POST",
      body: JSON.stringify({
        tmdb_id: seed.tmdbId,
        title: seed.title,
        media_type: seed.mediaType ?? "",
        year: seed.year ?? null,
      }),
    }),

  unblockSeed: (
    userId: number,
    tmdbId: number,
    mediaType?: string,
  ): Promise<BlockedSeedsResult> =>
    request(`/api/users/${userId}/blocked-seeds/${tmdbId}${mediaType ? `?media_type=${mediaType}` : ""}`, {
      method: "DELETE",
    }),

  /** TMDB's best guess for a title, for the "block a seed" picker. Not a {@link BlockedSeed}: TMDB
   *  can answer without an id, and a match with `tmdb_id: null` is not blockable. */
  searchTitles: (
    q: string,
    mediaType: "movie" | "show",
  ): Promise<TitleMatch[]> =>
    request(
      `/api/users/search/titles?q=${encodeURIComponent(q)}&media_type=${mediaType}`,
    ),

  getUserRows: (id: number): Promise<UserRow[]> =>
    request(`/api/users/${id}/rows`),

  setUserRowOverride: (
    id: number,
    collectionId: number,
    patch: RowOverridePatch,
  ): Promise<RowOverrideSaved> =>
    request(`/api/users/${id}/rows/${collectionId}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),

  getUserRuns: (id: number): Promise<UserRunSummary[]> =>
    request(`/api/users/${id}/runs`),

  getUserRunsSummary: (id: number): Promise<UserRunsCount> =>
    request(`/api/users/${id}/runs/summary`),

  getUserHistory: (id: number): Promise<WatchItem[]> =>
    request(`/api/users/${id}/history`),

  /** This week's recent, favourite and older titles for one row. A live Plex read, so call on demand. */
  getHistoryMix: (
    userId: number,
    collectionId: number,
    sectionKey = "",
  ): Promise<HistoryMixOut> =>
    request(
      `/api/users/${userId}/history-mix?${new URLSearchParams({
        collection_id: String(collectionId),
        ...(sectionKey && { section_key: sectionKey }),
      })}`,
    ),

  /** What this person did with the picks they were given: finished, part-watched, or abandoned. */
  getUserOutcomes: (id: number): Promise<UserPickOutcome[]> =>
    request(`/api/users/${id}/outcomes`),

  /** Search one person's cached watched set. Unlike `getUserHistory` this never touches Plex, so it
   *  can search the whole set rather than the page on screen. */
  getUserWatched: (
    id: number,
    { q, mediaType, library, limit }: WatchedFilters,
  ): Promise<WatchedPage> => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (q) params.set("q", q);
    if (mediaType) params.set("media_type", mediaType);
    if (library) params.set("library", library);
    return request(`/api/users/${id}/watched?${params}`);
  },

  // --- Watching account (the owner's escape from seeing everyone's rows) ---

  listHomeUsers: (): Promise<HomeUserCandidate[]> =>
    request("/api/watching-account/candidates"),

  /** Make the watching account's watch state match the owner's, exactly.
   *
   *  Mirrors — anything the owner has not watched is un-marked on the target, which is what makes
   *  the result a replica rather than a merge. Always dry-run it first: `removals_preview` names
   *  what would be removed, and that is the only destructive part of the feature. */
  transferWatchHistory: (body: {
    to_user_id: number;
    /** Whose watching to copy. Omit for the owner, which is the case the guide walks through. */
    from_user_id?: number;
    dry_run: boolean;
  }): Promise<TransferResult> =>
    request("/api/watching-account/transfer", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** Transfers that can still be undone. The undo is not tied to the response of the
   *  transfer that created it, so a timed-out request, a 503, or a page reload still leaves a way
   *  back from a completed destructive run. */
  listWatchSnapshots: (): Promise<WatchSnapshot[]> =>
    request("/api/watching-account/snapshots"),

  /** Put the watching account back exactly as the transfer found it, from its snapshot. */
  undoWatchTransfer: (body: {
    snapshot_id: number;
    dry_run: boolean;
  }): Promise<TransferResult> =>
    request("/api/watching-account/undo", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // --- Runs ---
  /** Recent runs; pass a row slug to get only the runs that built that row. `beforeId` pages
   *  backwards — the id of the oldest run you already have. */
  getRuns: (
    collection?: string,
    beforeId?: number,
    limit?: number,
  ): Promise<Run[]> => {
    const params = new URLSearchParams();
    if (collection) params.set("collection", collection);
    if (beforeId !== undefined) params.set("before_id", String(beforeId));
    if (limit !== undefined) params.set("limit", String(limit));
    const query = params.toString();
    return request(query ? `/api/runs?${query}` : "/api/runs");
  },

  getRun: (id: number): Promise<RunDetail> => request(`/api/runs/${id}`),

  /** The full pipeline trace for one user in one run (fetched on demand — the blob is large). */
  getRunUserTrace: (
    runId: number,
    userId: number,
  ): Promise<RunUserTraceResponse> =>
    request(`/api/runs/${runId}/users/${userId}/trace`),

  /** The same for a SHARED row, which belongs to no user and is keyed by its collection slug. */
  getRunSharedRowTrace: (
    runId: number,
    slug: string,
  ): Promise<RunUserTraceResponse> =>
    request(`/api/runs/${runId}/rows/${encodeURIComponent(slug)}/trace`),

  /** Totals for the Runs page header (count, succeeded/failed, last run). */
  getRunsSummary: (): Promise<RunsSummary> => request("/api/runs/summary"),

  /** Everything on a timer — rows and jobs together, for the Schedule page. */
  getSchedule: (): Promise<ScheduleResponse> => request("/api/schedule"),

  /** Delete run history and logs; keep saved picks and watch tracking. */
  clearRuns: (): Promise<RunsDeleted> =>
    request("/api/runs", { method: "DELETE" }),

  getRunLog: (id: number): Promise<RunLogEntry[]> =>
    request(`/api/runs/${id}/log`),

  /** The app's own log file, filtered server-side. Every line is redacted before it is sent. */
  getLogs: (params: {
    level: string;
    q: string;
    limit: number;
    context: number;
  }): Promise<LogPage> =>
    request(
      `/api/system/logs?level=${encodeURIComponent(params.level)}&q=${encodeURIComponent(
        params.q,
      )}&limit=${params.limit}&context=${params.context}`,
    ),

  /** Where the browser downloads the redacted log zip from (a plain link — the session cookie
   *  authenticates it, so it needs no fetch/blob dance). */
  logsDownloadUrl: (): string => apiUrl("/api/system/logs/download"),

  /** The audit trail, newest first. `plexWrites` keeps only the scopes that record a write to Plex or
   *  plex.tv; `beforeId` pages backwards — the id of the oldest event you already have. */
  getEventLog: (
    params: { plexWrites?: boolean; errors?: boolean; includeCleared?: boolean; beforeId?: number; limit?: number } = {},
  ): Promise<AuditEvent[]> => {
    const query = new URLSearchParams();
    if (params.plexWrites) query.set("plex_writes", "true");
    if (params.errors) query.set("errors", "true");
    if (params.includeCleared) query.set("include_cleared", "true");
    if (params.beforeId !== undefined) query.set("before_id", String(params.beforeId));
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    const qs = query.toString();
    return request(qs ? `/api/events/log?${qs}` : "/api/events/log");
  },

  /** Whether clearing is hiding any error from the Errors tab. */
  getClearedErrors: (): Promise<ClearedErrorsStatus> => request("/api/events/errors/cleared"),

  /** Hide the errors up to `throughId` from the Errors tab and the bell. Nothing is deleted. */
  clearErrors: (throughId: number): Promise<ClearedErrors> =>
    request("/api/events/errors/clear", { method: "POST", body: JSON.stringify({ through_id: throughId }) }),

  startRun: (body: RunRequest = {}): Promise<RunCreated> =>
    request("/api/runs", { method: "POST", body: JSON.stringify(body) }),

  /** Ask an in-flight run to stop (finishes the person it's on, then stops). 409 if not running. */
  cancelRun: (id: number): Promise<RunCancelled> =>
    request(`/api/runs/${id}/cancel`, { method: "POST" }),

  // --- Settings ---
  getSettings: (): Promise<Settings> => request("/api/settings"),

  /** Built-in default of every setting (no secrets), for the "Modified" markers. */
  getSettingDefaults: (): Promise<Settings> => request("/api/settings/defaults"),

  /** PUT /api/settings — send only the keys being changed; the server merges. */
  putSettings: (values: Settings): Promise<Settings> =>
    request("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ values }),
    }),

  /** PUT /api/settings — put these keys back on their built-in default, removing what was saved. */
  resetSettings: (keys: string[]): Promise<Settings> =>
    request("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ values: {}, resets: keys }),
    }),

  /** `values` tries unsaved AI settings (`llm` only) and stores nothing. */
  testConnection: (service: TestableService, values?: Settings): Promise<ConnectionTestResult> =>
    request(`/api/settings/test/${service}`, {
      method: "POST",
      ...(values && { body: JSON.stringify({ values }) }),
    }),

  /** Quality profiles + root folders for a connected Sonarr/Radarr (for the request-setup dropdowns). */
  getArrOptions: (service: "radarr" | "sonarr"): Promise<ArrOptions> =>
    request(`/api/settings/arr/${service}/options`),

  /** Overseerr/Jellyseerr accounts, for the "request as" dropdown. No quality profiles or root
   *  folders here — those are the *seerr's own business on that route. */
  getSeerrOptions: (): Promise<SeerrOptions> =>
    request("/api/settings/overseerr/options"),

  /** The request sources a "Your requests" row can read, with a preview of the own-tag pattern.
   *  Read-only on the server, but it reads every source in turn (dozens of external calls), so the
   *  UI asks once on mount and then only when the owner presses Check. */
  getRequestRowSources: (pattern: string, rowId: number | null = null): Promise<RowSources> => {
    const params = new URLSearchParams();
    if (pattern) params.set("pattern", pattern);
    // The saved row being edited: the server judges the tag against every OTHER enabled requests row too.
    if (rowId !== null) params.set("row_id", String(rowId));
    const query = params.toString();
    return request(`/api/requests/row-sources${query ? `?${query}` : ""}`);
  },

  /** Model ids a provider offers, for the model picker. The body carries the (possibly unsaved)
   *  provider + key/URL being edited so the list reflects the current form; blank fields fall back to
   *  saved settings and a redacted key means "use the saved key" (empty result = free-text fallback). */
  getCuratorModels: (body: {
    provider: string;
    api_key?: string;
    ollama_url?: string;
  }): Promise<CuratorModels> =>
    request("/api/settings/curator/models", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** The server's Plex libraries, for the Rows editor's per-row delivery-target picker. */
  getLibraries: (): Promise<PlexLibrary[]> => request("/api/system/libraries"),

  /** Every season a row can follow, in calendar order: the built-ins and the owner's own (#137). */
  getSeasons: (): Promise<Season[]> => request("/api/seasons"),

  /** The ready-made seasons not added yet. */
  getSeasonPresets: (): Promise<SeasonPreset[]> => request("/api/seasons/presets"),

  /** Save a new season for the whole server. Its slug comes back and never changes. */
  createSeason: (body: SeasonInput): Promise<Season> =>
    request("/api/seasons", { method: "POST", body: JSON.stringify(body) }),

  updateSeason: (slug: string, body: SeasonInput): Promise<Season> =>
    request(`/api/seasons/${encodeURIComponent(slug)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  /** Rename a built-in season for the whole server. Its original name and emoji restore it. */
  renameSeason: (slug: string, body: SeasonName): Promise<Season> =>
    request(`/api/seasons/${encodeURIComponent(slug)}/name`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  /** Delete a season and untick it in every row. 409 while it is any row's only season. */
  deleteSeason: (slug: string): Promise<void> =>
    request(`/api/seasons/${encodeURIComponent(slug)}`, { method: "DELETE" }),

  /** Count a draft season's films in the libraries, as a run would, saving nothing. The first call can
   *  take several seconds while the server reads the libraries. */
  previewSeason: (body: SeasonPreviewInput): Promise<SeasonPreview> =>
    request("/api/seasons/preview", { method: "POST", body: JSON.stringify(body) }),

  /** The system prompt AI web search would send with these instructions (#138). Reads settings and
   *  writes nothing; an omitted field falls back to what is saved. */
  previewWebPrompt: (body: WebPromptPreviewInput): Promise<WebPromptPreview> =>
    request("/api/ai/web-prompt-preview", { method: "POST", body: JSON.stringify(body) }),

  // --- AI rows (#138) ---

  /** Whether an AI provider is set. Without one the AI row editor offers hand-editing instead. */
  getThemeCapabilities: (): Promise<ThemeCapabilities> => request("/api/themes/capabilities"),

  /** The "Write the list" prompt: the default guidance and the locked mechanics. */
  getThemePrompts: (): Promise<ThemePrompts> => request("/api/themes/prompts"),

  /** Write (or refine) a theme with one AI call and save nothing. Spends the owner's AI tokens. */
  previewTheme: (body: ThemePreviewInput): Promise<ThemePreview> =>
    request("/api/themes/preview", { method: "POST", body: JSON.stringify(body) }),

  getTheme: (id: number): Promise<Theme> => request(`/api/themes/${id}`),

  createTheme: (body: ThemeSaveInput): Promise<Theme> =>
    request("/api/themes", { method: "POST", body: JSON.stringify(body) }),

  updateTheme: (id: number, body: ThemeSaveInput): Promise<Theme> =>
    request(`/api/themes/${id}`, { method: "PUT", body: JSON.stringify(body) }),

  /** Pause or resume an AI row's AI: it keeps its theme but spends no tokens. */
  setAiPause: (collectionId: number, paused: boolean): Promise<Collection> =>
    request(`/api/collections/${collectionId}/ai-pause`, { method: "POST", body: JSON.stringify({ paused }) }),

  getAgentStatus: (): Promise<AgentStatus> => request("/api/agent-rows/status"),

  getAgentInstructions: (about: {
    scope: Collection["agent_scope"];
    size: number;
    askMissing: boolean;
  }): Promise<AgentInstructions> =>
    request(`/api/agent-rows/instructions?scope=${about.scope}&size=${about.size}&ask_missing=${about.askMissing}`),

  previewMovieNight: (body: MovieNightPreviewInput): Promise<MovieNightPreview> =>
    request("/api/movie-nights/preview", { method: "POST", body: JSON.stringify(body) }),

  createMovieNight: (body: MovieNightInput): Promise<MovieNight> =>
    request("/api/movie-nights", { method: "POST", body: JSON.stringify(body) }),

  setMovieNightEnd: (collectionId: number, body: MovieNightEndsInput): Promise<MovieNight> =>
    request(`/api/movie-nights/${collectionId}`, { method: "PATCH", body: JSON.stringify(body) }),

  /** Start a list that is saved nowhere. Poll `getAgentRun` with the id. */
  tryAgentRow: (body: AgentTryInput): Promise<{ run_id: number }> =>
    request("/api/agent-rows/try", { method: "POST", body: JSON.stringify(body) }),

  getAgentRun: (runId: number): Promise<AgentRun> => request(`/api/agent-rows/runs/${runId}`),

  /** The newest search for ideas for new rows, and what the last good one found. */
  getRowIdeas: (): Promise<RowIdeas> => request("/api/row-ideas"),

  /** Ask the AI for ideas. Poll `getRowIdeas` until its run has ended. */
  findRowIdeas: (): Promise<{ run_id: number }> => request("/api/row-ideas", { method: "POST" }),

  getSuggestions: (): Promise<Suggestions> => request("/api/suggestions"),

  checkSuggestions: (): Promise<Suggestions> => request("/api/suggestions/check", { method: "POST" }),

  acceptSuggestion: (id: number): Promise<AcceptedSuggestion> =>
    request(`/api/suggestions/${id}/accept`, { method: "POST" }),

  declineSuggestion: (id: number): Promise<void> => request(`/api/suggestions/${id}/decline`, { method: "POST" }),

  getRowRefreshes: (collectionId: number): Promise<{ refreshes: RowRefresh[] }> =>
    request(`/api/collections/${collectionId}/refreshes`),

  getAgentRuns: (collectionId: number, userId?: number): Promise<{ runs: AgentRun[] }> =>
    request(`/api/collections/${collectionId}/agent-runs${userId === undefined ? "" : `?user_id=${userId}`}`),

  makeAgentList: (collectionId: number): Promise<{ run_ids: number[] }> =>
    request(`/api/collections/${collectionId}/agent-runs`, { method: "POST" }),

  addAgentChange: (collectionId: number, text: string): Promise<{ changes: Collection["agent_changes"] }> =>
    request(`/api/collections/${collectionId}/agent-changes`, { method: "POST", body: JSON.stringify({ text }) }),

  removeAgentChange: (collectionId: number, addedAt: string): Promise<{ changes: Collection["agent_changes"] }> =>
    request(`/api/collections/${collectionId}/agent-changes?added_at=${encodeURIComponent(addedAt)}`, {
      method: "DELETE",
    }),

  /** Where each person's Explore rotation stands. */
  getThemeRotation: (collectionId: number): Promise<ThemeRotation> =>
    request(`/api/collections/${collectionId}/theme-rotation`),

  /** Point one person's "Up next" at a saved theme. Changes no Plex state. */
  setUpNext: (collectionId: number, userId: number, themeId: number): Promise<ThemeRef> =>
    request(`/api/collections/${collectionId}/up-next`, {
      method: "PUT",
      body: JSON.stringify({ user_id: userId, theme_id: themeId }),
    }),

  /** Write a new "Up next" theme for one person now, with one AI call. */
  regenerateUpNext: (collectionId: number, userId: number): Promise<ThemeRef> =>
    request(`/api/collections/${collectionId}/up-next/regenerate`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    }),

  /** When a date rule next falls, from the rule alone: no TMDB key or Plex needed. */
  getSeasonNextDate: (rule: DateRule): Promise<SeasonDate> =>
    request("/api/seasons/next-date", { method: "POST", body: JSON.stringify(rule) }),

  /** Which movies (or shows) waiting in the inbox these genres/tags would hold, and which a draft
   *  exception sends anyway. Saves nothing; the first call can take a few seconds while TMDB is read. */
  previewHolds: (body: HoldPreviewInput): Promise<HoldPreview> =>
    request("/api/requests/hold-preview", { method: "POST", body: JSON.stringify(body) }),

  /** TMDB tags whose name matches, each with how many films TMDB gives it (shows, for `media` "show"). */
  getTmdbTags: (q: string, media: "movie" | "show" = "movie"): Promise<TmdbTag[]> =>
    request(`/api/seasons/tmdb-tags?q=${encodeURIComponent(q)}${media === "show" ? "&media=show" : ""}`),

  /** TMDB production companies whose name matches, for the request holds' "From a studio" exception. */
  getTmdbCompanies: (q: string): Promise<TmdbCompany[]> =>
    request(`/api/requests/tmdb-companies?q=${encodeURIComponent(q)}`),

  /** The libraries' collections whose title contains `q` (never one of Shortlist's own rows). */
  getPlexCollections: (q: string): Promise<PlexCollectionMatch[]> =>
    request(`/api/seasons/plex-collections?q=${encodeURIComponent(q)}`),

  /** Films and shows in the libraries whose title contains `q`, for picking by hand. */
  searchLibrary: (q: string): Promise<LibraryTitle[]> =>
    request(`/api/seasons/library-search?q=${encodeURIComponent(q)}`),

  /** The running app version + update check (for the footer + update banner). */
  getVersion: (): Promise<VersionInfo> => request("/api/system/version"),

  /** Whether an owner API token exists (+ when it was made and its last-4 hint) — never the token. */
  getApiToken: (): Promise<ApiTokenStatus> => request("/api/system/api-token"),

  /** Generate (or replace) the owner API token. The plaintext is returned ONCE, here only. */
  createApiToken: (): Promise<ApiTokenCreated> =>
    request("/api/system/api-token", { method: "POST" }),

  /** Revoke the API token — any script still using it starts getting 401s. */
  revokeApiToken: (): Promise<ApiTokenStatus> =>
    request("/api/system/api-token", { method: "DELETE" }),

  /** The owner's current notifications (update available, failed/paused run, errors). */
  getNotifications: (): Promise<NotificationsPage> =>
    request("/api/notifications"),

  /** Dismiss a notification by id (a new failure / newer release re-surfaces on its own). */
  dismissNotification: (id: string): Promise<Dismissed> =>
    request("/api/notifications/dismiss", {
      method: "POST",
      body: JSON.stringify({ id }),
    }),

  /** The release notes the owner has not read since upgrading (empty when there are none). */
  getWhatsNew: (): Promise<WhatsNew> => request("/api/notifications/whats-new"),

  /** Close the What's new dialog for good, up to the newest release it showed. */
  markWhatsNewSeen: (version: string): Promise<Dismissed> =>
    request("/api/notifications/whats-new/seen", {
      method: "POST",
      body: JSON.stringify({ version }),
    }),

  /** The effectiveness report: delivered-vs-watched hit rates + a recent-watches feed. */
  getReport: (window: ReportWindow = "30"): Promise<EffectivenessReport> =>
    request(`/api/report?window=${window}`),

  /** Pick history belonging to rows that no longer exist, and how much of it there is. */
  getDeletedRows: (): Promise<DeletedRowHistory[]> =>
    request("/api/report/deleted-rows"),

  /** Permanently delete that history. Omit `slug` to clear every deleted row at once. */
  clearDeletedRows: (
    slug?: string,
  ): Promise<ClearedDeletedRows> =>
    request(
      slug
        ? `/api/report/deleted-rows?slug=${encodeURIComponent(slug)}`
        : "/api/report/deleted-rows",
      { method: "DELETE" },
    ),

  /** Run the daily watch-status sync on demand (fires in the background). */
  syncWatched: (): Promise<SyncStarted> =>
    request("/api/report/sync", { method: "POST" }),

  /** A library's FOREIGN collections — ours are excluded server-side, because a Shortlist row is
   *  anchored by row slug rather than by title (a per-person row is one collection per person).
   *  `on_shelf` is whether it has a position on a Plex shelf at all: a collection that has none
   *  cannot anchor anything (issue #106). Plex's own built-in hubs are always true. */
  getLibraryCollections: (
    key: string,
  ): Promise<LibraryCollection[]> =>
    request(`/api/system/libraries/${encodeURIComponent(key)}/collections`),

  /** Cleanup audit: every shortlist-labelled collection on Plex, with drift/orphan flags. */
  getOwnedCollections: (): Promise<OwnedCollectionsAudit> =>
    request("/api/system/owned-collections"),

  // --- Collections (rows) ---
  listCollections: (): Promise<Collection[]> => request("/api/collections"),

  /** What "Choose your rows" knows about this server. */
  getWizardFacts: (): Promise<WizardFacts> => request("/api/collections/wizard-facts"),

  /** How one row has actually performed. Its own endpoint, not a slice of the dashboard report —
   *  that one is ~30 queries and opening a row's settings must not cost what opening the dashboard
   *  costs. */
  getCollectionEffectiveness: (id: number): Promise<RowEffectiveness> =>
    request(`/api/collections/${id}/effectiveness`),

  createCollection: (body: CollectionBody): Promise<Collection> =>
    request("/api/collections", { method: "POST", body: JSON.stringify(body) }),

  updateCollection: (id: number, body: CollectionBody): Promise<Collection> =>
    request(`/api/collections/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  deleteCollection: (id: number): Promise<void> =>
    request(`/api/collections/${id}`, { method: "DELETE" }),

  /** The same, for a row that is still switched off. One that is on is kept and answers 409. */
  deleteUnusedCollection: (id: number): Promise<void> =>
    request(`/api/collections/${id}?only_if_off=true`, { method: "DELETE" }),

  /** Remove this row's collections from Plex for everyone (or dry-run a preview). Removal only. */
  cleanupCollection: (id: number, dryRun: boolean): Promise<CleanupResult> =>
    request(`/api/collections/${id}/cleanup`, {
      method: "POST",
      body: JSON.stringify({ dry_run: dryRun }),
    }),

  // --- Row posters ---
  /** Whether the AI provider can generate poster images (drives the Generate option's gate). */
  getImageProvider: (): Promise<ImageProviderStatus> =>
    request("/api/system/image-provider"),

  /** The <img src> for a row's current poster image (add a cache-buster after changing it). */
  // The path never changes when the image is replaced, so `version` is what gets past a cached picture.
  posterImageUrl: (id: number, version = ""): string =>
    apiUrl(`/api/collections/${id}/poster/image${version ? `?v=${encodeURIComponent(version)}` : ""}`),

  /** Store an uploaded poster image and switch the row into upload mode. */
  uploadPosterImage: (
    id: number,
    file: File,
  ): Promise<PosterUploaded> => {
    const form = new FormData();
    form.append("file", file);
    return request(`/api/collections/${id}/poster/upload`, { method: "POST", body: form });
  },

  /** Remove a row's uploaded poster image. */
  deletePosterImage: (id: number): Promise<void> =>
    request(`/api/collections/${id}/poster/image`, { method: "DELETE" }),

  /** Generate a sample poster from the given text/style; returns the image as a Blob. */
  previewPoster: async (id: number, body: PosterInput): Promise<Blob> => {
    const response = await send(`/api/collections/${id}/poster/preview`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    return response.blob();
  },

  // --- Requests (Sonarr/Radarr approval inbox) ---
  /** One page of one inbox tab. Every filter is applied by the server before it pages. */
  listRequestsPage: (params: RequestListParams): Promise<RequestPage> =>
    request(`/api/requests${requestQuery(params)}`),

  /** Every id the same filters match, for "select every title". */
  listRequestIds: (
    params: Omit<RequestListParams, "limit" | "offset">,
  ): Promise<number[]> => request(`/api/requests/ids${requestQuery(params)}`),

  sendRequests: (ids: number[], dryRun = false): Promise<RequestSendResult> =>
    request("/api/requests/send", {
      method: "POST",
      body: JSON.stringify({ ids, dry_run: dryRun }),
    }),

  listAcquisitionClaims: (limit = 100, offset = 0): Promise<AcquisitionClaimsPage> =>
    request(`/api/requests/acquisition-claims?limit=${limit}&offset=${offset}`),

  releaseAcquisitionClaim: (
    claimId: number,
    reviewToken: string,
    expectedStatus: "outcome_unknown" | "succeeded",
  ): Promise<ClaimReleased> =>
    request(`/api/requests/acquisition-claims/${claimId}/release`, {
      method: "POST",
      body: JSON.stringify({
        review_token: reviewToken,
        expected_status: expectedStatus,
        checked_destination: true,
      }),
    }),

  rejectRequests: (ids: number[]): Promise<RequestsRejected> =>
    request("/api/requests/reject", {
      method: "POST",
      body: JSON.stringify({ ids }),
    }),

  // Un-reject: put rejected titles back on the list (pending) right now, metadata intact.
  restoreRequests: (ids: number[]): Promise<RequestsRestored> =>
    request("/api/requests/restore", {
      method: "POST",
      body: JSON.stringify({ ids }),
    }),

  // Hard-delete (no tombstone) — a later run can re-surface the title.
  deleteRequests: (ids: number[]): Promise<RequestsDeleted> =>
    request("/api/requests/delete", {
      method: "POST",
      body: JSON.stringify({ ids }),
    }),

  // Clear SENT titles from the send log — hides them (the sent tombstone stays, so they're not
  // re-requested), never un-sends from Sonarr/Radarr.
  clearRequests: (ids: number[]): Promise<RequestsCleared> =>
    request("/api/requests/clear", {
      method: "POST",
      body: JSON.stringify({ ids }),
    }),

  // Put a SENT title back on the list (pending), releasing its finished acquisition claim so it can be sent again.
  requestAgain: (id: number): Promise<RequestSentAgain> =>
    request(`/api/requests/${id}/request-again`, { method: "POST" }),

  /** Live Sonarr/Radarr status for every waiting and sent title, plus whether each app answered. */
  getArrStatus: (): Promise<ArrStatus> => request("/api/requests/status"),
  getWatchlistStatus: (): Promise<WatchlistStatus> => request("/api/requests/watchlists"),
  /** Who added what to their Watchlist over the last `days` days; null for all time. */
  getRequestsAsked: (days: 30 | 90 | null): Promise<RequestsAsked> =>
    request(`/api/requests/asked${days ? `?days=${days}` : ""}`),

  // --- System ---
  /**
   * Full uninstall (or a dry-run preview of it). The backend requires the
   * literal confirm string; the typed-phrase gate in the dialog is UX only.
   */
  uninstall: (dryRun: boolean): Promise<UninstallResult> =>
    request("/api/system/uninstall", {
      method: "POST",
      body: JSON.stringify({ confirm: "UNINSTALL", dry_run: dryRun }),
    }),

  getBackups: (): Promise<Backup[]> => request("/api/system/backups"),

  createBackup: (): Promise<BackupCreated> =>
    request("/api/system/backups", { method: "POST" }),

  restoreBackup: (
    name: string,
  ): Promise<BackupRestored> =>
    request("/api/system/backups/restore", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),

  getPendingRestore: (): Promise<PendingRestore> =>
    request("/api/system/backups/restore"),

  cancelRestore: (): Promise<PendingRestore> =>
    request("/api/system/backups/restore", { method: "DELETE" }),

  // --- Support Mode ---
  // The tools 403 until the mode is on; `supportStatus` is what the page uses to tell the two
  // states apart rather than rendering a wall of permission errors.
  supportStatus: (): Promise<SupportStatus> => request("/api/support/status"),

  enableSupport: (): Promise<SupportStatus> =>
    request("/api/support/enable", { method: "POST" }),

  disableSupport: (): Promise<SupportStatus> =>
    request("/api/support/disable", { method: "POST" }),

  supportHealth: (): Promise<SupportHealth> => request("/api/support/health"),

  supportTitle: (q: string): Promise<SupportTitleLookup> =>
    request(`/api/support/title?q=${encodeURIComponent(q)}`),

  supportPerson: (slug: string): Promise<SupportPerson> =>
    request(`/api/support/person/${encodeURIComponent(slug)}`),

  supportLibraries: (): Promise<SupportLibraries> =>
    request("/api/support/libraries"),

  supportRows: (): Promise<SupportRows> => request("/api/support/rows"),

  // The remaining checks return their own shapes plus a `text` block. The page reads them through
  // one generic panel, so they are typed as open records rather than giving each its own
  // interface — the one field every caller actually touches is `text`, which is always present.
  supportRowSchedule: (): Promise<SupportResult> =>
    request("/api/support/row-schedule"),

  supportConnection: (): Promise<SupportResult> =>
    request("/api/support/connection"),

  supportReadAs: (
    user: string,
    endpoint: string,
    section: string,
  ): Promise<SupportResult> =>
    request(
      `/api/support/read-as?user=${encodeURIComponent(user)}&endpoint=${encodeURIComponent(endpoint)}&section=${encodeURIComponent(section)}`,
    ),

  supportSharing: (): Promise<SupportResult> => request("/api/support/sharing"),

  /** Where each row is ACTUALLY showing, vs where it should be.
   *
   *  The one check that can see the owner's own Home screen. Share filters hide a row from everyone
   *  else, but the owner has no share filter (plex-safety rule 5), so nothing but the row's own
   *  `promotedToOwnHome` flag keeps somebody else's row off it — which `supportSharing` cannot read
   *  at all. Built for issue #75 and then never wired to the UI, leaving the page's highest-stakes
   *  question ("someone can see another person's row") answerable only in half. */
  supportSurfaces: (): Promise<SupportResult> =>
    request("/api/support/surfaces"),

  supportDrift: (): Promise<SupportResult> => request("/api/support/drift"),

  supportPick: (user: string, title: string): Promise<SupportResult> =>
    request(
      `/api/support/pick?user=${encodeURIComponent(user)}&title=${encodeURIComponent(title)}`,
    ),

  supportMissing: (user: string, title: string): Promise<SupportResult> =>
    request(
      `/api/support/missing?user=${encodeURIComponent(user)}&title=${encodeURIComponent(title)}`,
    ),

  supportFunnel: (user: string): Promise<SupportResult> =>
    request(`/api/support/funnel?user=${encodeURIComponent(user)}`),

  supportAi: (user: string): Promise<SupportResult> =>
    request(`/api/support/ai?user=${encodeURIComponent(user)}`),

  supportTimeline: (user: string): Promise<SupportResult> =>
    request(`/api/support/timeline?user=${encodeURIComponent(user)}`),

  supportSettingsHistory: (): Promise<SupportResult> =>
    request("/api/support/settings-history"),

  supportJobs: (): Promise<SupportResult> => request("/api/support/jobs"),

  supportClocks: (): Promise<SupportResult> => request("/api/support/clocks"),

  supportDatabase: (): Promise<SupportResult> =>
    request("/api/support/database"),

  supportConfig: (): Promise<SupportResult> => request("/api/support/config"),

  supportErrors: (): Promise<SupportResult> => request("/api/support/errors"),

  supportRecentRuns: (): Promise<SupportResult> => request("/api/support/runs"),

  /** People and titles for the type-ahead on checks that take a name. DB-only, so it still populates
   *  when Plex is unreachable — which is exactly when these checks get used. */
  supportSuggestions: (): Promise<SupportSuggestions> =>
    request("/api/support/suggestions"),

  /** Plain links — the session cookie authenticates them, so no fetch/blob dance.
   *
   *  `supportReportZipUrl` is the one to offer: the text report PLUS every redacted log file. The
   *  `.txt` remains for anyone who wants only the pasteable part. */
  supportReportZipUrl: (): string => apiUrl("/api/support/report.zip"),

  /** The pasteable report. Not `request()`: the response is text/plain. */
  getSupportBundle: async (): Promise<string> => {
    const response = await send("/api/support/bundle.txt", { headers: { Accept: "text/plain" } });
    return response.text();
  },
};

/** One server-sent event from a row rename: a person's result, an error, or the final `done`. */
export interface RenameEvent {
  user?: string;
  display_name?: string;
  old?: string;
  new?: string;
  libraries?: string[];
  library?: string;
  /** Plex only lets a new collection share this name, so the row's next run rebuilds it under it. */
  next_run?: boolean;
  /** Plex is busy: the name is saved and the rename runs later. `error` says so. */
  queued?: boolean;
  done?: boolean;
  total?: number;
  /** With `user`: that one person's collection could not be renamed, and the rest carry on. */
  error?: string;
}

/**
 * Rename a row's collections on Plex and read the progress stream, calling `onEvent` for each event.
 *
 * `onEvent` returns `false` to stop reading. Throws if the request fails or the server refuses it.
 */
export async function streamRename(
  collectionId: number,
  body: { name_template: string; old_template: string },
  onEvent: (event: RenameEvent) => boolean | void,
): Promise<void> {
  const response = await send(`/api/collections/${collectionId}/rename`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  if (!response.body) throw new ApiError(response.status, UNREADABLE);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read().catch(() => {
      // The server renames on its own thread, so a lost stream says nothing about the rename itself.
      throw new ApiError(
        0,
        "Lost the connection to Shortlist during the rename. It may still be running, so check the row in Plex.",
      );
    });
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() ?? "";
    for (const chunk of chunks) {
      const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
      if (!dataLine) continue;
      // One malformed chunk must not abort the display: the server is still renaming on Plex.
      let event: RenameEvent;
      try {
        event = JSON.parse(dataLine.slice(6));
      } catch {
        continue;
      }
      if (onEvent(event) === false) return;
    }
  }
}

export interface AskRequest {
  messages: { role: "owner" | "assistant"; text: string }[];
  page: string;
  /** Whether an earlier answer in this conversation showed the private report. */
  private_report: boolean;
}

/** One server-sent event of an answer: what it is doing, then exactly one `done`. */
export type AskEvent =
  | { type: "status"; text: string }
  | {
      type: "done";
      text: string;
      change_ids: string[];
      tokens: number;
      error: string | null;
      bug_report?: AskBugReport | null;
      /** Whether to show how to report a privacy or security problem in private. */
      private_report?: boolean;
    };

/** A bug report Ask Shortlist wrote, with names, addresses and keys taken out. */
export interface AskBugReport {
  title: string;
  what_happened: string;
  expected: string;
  error: string;
}

const ASK_LOST = "Lost the connection to Shortlist. Try again.";

/** Ask a question and read the answer's stream. Throws if it is refused, or ends without a `done`. */
export async function streamAsk(
  body: AskRequest,
  onEvent: (event: AskEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await send("/api/assistant/ask", { method: "POST", body: JSON.stringify(body), signal });
  if (!response.body) throw new ApiError(response.status, UNREADABLE);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read().catch((error: unknown) => {
      if (signal.aborted) throw error;
      throw new ApiError(0, ASK_LOST);
    });
    if (done) throw new ApiError(0, ASK_LOST);
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() ?? "";
    for (const chunk of chunks) {
      // A keep-alive comment has no data line.
      const dataLine = chunk.split("\n").find((line) => line.startsWith("data: "));
      if (!dataLine) continue;
      let event: AskEvent;
      try {
        event = JSON.parse(dataLine.slice(6));
      } catch {
        continue;
      }
      onEvent(event);
      if (event.type === "done") return;
    }
  }
}

/** URL for the shared SSE stream (used by lib/sse.ts only). */
export function eventsUrl(): string {
  return apiUrl("/api/events");
}

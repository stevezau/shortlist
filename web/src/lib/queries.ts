import {
  keepPreviousData,
  type QueryClient,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";
import { toast } from "sonner";

import { api, apiErrorMessage } from "./api";
import { dailyCronTime, describeCron } from "./cron";
import { inChunks } from "./requests/request-batches";
import { runRefetchIntervalMs, runsListRefetchIntervalMs } from "./runs/run-format";
import { loadCachedReport, saveCachedReport } from "./report-cache";
import { aiConnected, signInUnderWay } from "./plans";
import { usesPlan } from "./rows/sources";
import { needsSetup } from "./seasons/season-draft";
import { useSSE } from "./sse";
import type {
  Plan,
  Plans,
  PlanSignIn,
  LibraryFilters,
  LibraryStatus,
  ArrStatus,
  AuditEvent,
  Collection,
  CollectionBody,
  CollectionInput,
  DateRule,
  EmailDraft,
  EmailLook,
  EmailRequestDraft,
  RequestEmailKind,
  ReportWindow,
  Run,
  RowOverridePatch,
  RunRequest,
  SeasonInput,
  SeasonName,
  SeasonPreviewInput,
  HoldPreviewInput,
  RequestListParams,
  Settings,
  User,
  UserPatch,
  WatchedFilters,
  WebPromptPreviewInput,
  SsoSettingsInput,
  TrailerStatus,
} from "./types";

/** What a picker search reads: the season editor's three, plus the request holds' show tags and studios. */
type SearchKind = "tags" | "show-tags" | "companies" | "collections" | "library";

/**
 * Every React Query key used anywhere in the app, in one place.
 *
 * Query keys are also invalidation targets — get one wrong (a typo, a copy-pasted literal) and a
 * mutation silently stops refreshing the view it's supposed to. Scattering `["report"]`-style
 * literals across pages meant the same key was hand-typed in up to three different files with no
 * way to catch a drift between them; every key lives here now, so a rename is a one-line change
 * and `invalidateQueries` calls import the exact same array their query used.
 */
export const queryKeys = {
  users: ["users"] as const,
  runs: ["runs"] as const,
  run: (id: number) => ["runs", id] as const,
  runUserTrace: (runId: number, userId: number) =>
    ["runs", runId, "trace", userId] as const,
  runSharedRowTrace: (runId: number, slug: string) =>
    ["runs", runId, "trace", "row", slug] as const,
  runLog: (runId: number) => ["run-log", runId] as const,
  settings: ["settings"] as const,
  // Under `settings`: saving an AI provider changes whether Ask Shortlist can answer.
  ask: ["settings", "ask"] as const,
  askApply: (changeId: string) => ["ask-apply", changeId] as const,
  email: ["email"] as const,
  trailers: ["trailers"] as const,
  // Apart from `trailers`: it asks Plex, so a status poll must not repeat it.
  trailerLook: ["trailer-look"] as const,
  libraryStatus: ["library", "status"] as const,
  libraryFound: (of: string, media: string | null, filters: LibraryFilters) =>
    ["library", "found", of, media, filters] as const,
  /** `search` is the words and filters, so a new order or a part taken off can be told from a new search. */
  libraryRead: (search: string, sort: string | undefined, gone: string[]) =>
    ["library", "read", search, sort, gone] as const,
  libraryFilterOptions: ["library", "filters"] as const,
  libraryFilters: (media: string | null) => ["library", "filters", media] as const,
  microsoftSignIn: (code: string) => ["microsoftSignIn", code] as const,
  emailPreviews: ["email", "preview"] as const,
  emailTemplate: (look: EmailLook, email?: RequestEmailKind) => ["email", "template", look, email] as const,
  requestEmailPreview: (userId: number | null, draft: EmailRequestDraft) =>
    ["email", "preview", userId, draft.email, draft] as const,
  emailPreview: (userId: number | null, draft: EmailDraft) => ["email", "preview", userId, draft] as const,
  collections: ["collections"] as const,
  wizardFacts: ["wizard-facts"] as const,
  rowRefreshes: (id: number | null) => ["collections", id, "refreshes"] as const,
  agentStatus: ["agent-rows", "status"] as const,
  rowIdeas: ["row-ideas"] as const,
  agentInstructions: (scope: string, size: number, askMissing: boolean) =>
    ["agent-rows", "instructions", scope, size, askMissing] as const,
  requests: ["requests"] as const,
  // The `...All` keys are prefixes, for invalidating every entry of a group at once.
  arrOptionsAll: ["arr-options"] as const,
  arrOptions: (service: "radarr" | "sonarr") =>
    ["arr-options", service] as const,
  seerrOptions: ["seerr-options"] as const,
  requestRowSourcesAll: ["request-row-sources"] as const,
  requestRowSources: (pattern: string, rowId: number | null) =>
    ["request-row-sources", pattern, rowId] as const,
  arrStatus: ["arrStatus"] as const,
  curatorModels: (provider: string, credential: string) =>
    ["curator-models", provider, credential] as const,
  userRows: (id: number) => ["users", id, "rows"] as const,
  userOutcomes: (id: number) => ["users", id, "outcomes"] as const,
  userRuns: (id: number) => ["users", id, "runs"] as const,
  userRunsSummary: (id: number) => ["users", id, "runs", "summary"] as const,
  homeUsers: ["watching-account", "candidates"] as const,
  userHistory: (id: number) => ["users", id, "history"] as const,
  // The prefix of `userHistoryMix`, for invalidating every row's mix at once.
  userHistoryMixes: (id: number) => ["users", id, "history-mix"] as const,
  userHistoryMix: (id: number, collectionId: number, sectionKey = "") =>
    ["users", id, "history-mix", collectionId, sectionKey] as const,
  userWatched: (id: number, filters: WatchedFilters) =>
    ["users", id, "watched", filters] as const,
  session: ["auth", "session"] as const,
  setupState: ["setup", "state"] as const,
  replacePreview: (machineId: string, plexUrl: string) => ["setup", "replace-preview", machineId, plexUrl] as const,
  apiToken: ["api-token"] as const,
  ssoSettings: ["sso-settings"] as const,
  logs: (level: string, q: string, limit: number, context: number) =>
    ["logs", level, q, limit, context] as const,
  // The base key covers every window ("30", "90", …) for broad invalidation; `reportWindow` is
  // what each windowed query itself is keyed on.
  report: ["report"] as const,
  reportWindow: (window: ReportWindow) => ["report", window] as const,
  deletedRows: ["report", "deleted-rows"] as const,
  schedule: ["schedule"] as const,
  libraries: ["libraries"] as const,
  seasons: ["seasons"] as const,
  seasonCreate: ["season-create"] as const,
  seasonPresets: ["season-presets"] as const,
  seasonPreview: (draft: SeasonPreviewInput) => ["season-preview", draft] as const,
  holdPreview: (draft: HoldPreviewInput) => ["hold-preview", draft] as const,
  seasonNextDate: (rule: DateRule) => ["season-next-date", rule] as const,
  themeCapabilities: ["theme-capabilities"] as const,
  plans: ["plans"] as const,
  // Not under `plans`, which is read every second or so during a sign-in.
  planModels: (plan: Plan) => ["plan-models", plan.id, plan.account] as const,
  themePrompts: ["theme-prompts"] as const,
  theme: (id: number) => ["themes", id] as const,
  themeRotation: (collectionId: number) => ["theme-rotation", collectionId] as const,
  seasonSearch: (kind: SearchKind, q: string) =>
    ["season-search", kind, q] as const,
  libraryCollections: (key: string) => ["library-collections", key] as const,
  ownedCollections: ["owned-collections"] as const,
  notifications: ["notifications"] as const,
  whatsNew: ["whats-new"] as const,
  version: ["version"] as const,
  imageProvider: ["image-provider"] as const,
  backups: ["backups"] as const,
  pendingRestore: ["backups", "restore"] as const,
  // The base key ("jobs") covers every job-queue query for a broad "something changed" invalidation
  // (fired after every mutation — App.tsx); `jobsCatalog` is what the catalogue query itself uses.
  jobs: ["jobs"] as const,
  jobsCatalog: ["jobs", "catalog"] as const,
  privacyStatus: ["privacy", "status"] as const,
  plexChanges: ["events", "plex-writes"] as const,
  serviceErrors: ["events", "errors"] as const,
  // Under `serviceErrors`, so clearing refreshes it with the list.
  clearedErrors: ["events", "errors", "cleared"] as const,
  watchSnapshots: ["watch-snapshots"] as const,
  acquisitionClaims: ["requests", "acquisition-claims"] as const,
  collectionEffectiveness: (id: number | null) => ["collection-effectiveness", id] as const,
  jobsActivity: ["jobs", "activity"] as const,
  runsActive: ["runs", "active"] as const,
  jobsOfKind: (kind: string) => ["jobs", kind] as const,
  jobsActivityFeed: (filter: string) => ["jobs", "activity", filter] as const,
  // The built-in wording and the preview both follow Recent releases and a row's history counts, so what the
  // server is asked with is part of their keys.
  webPromptPreviewBuiltin: (backend: string, recency: number | null, body: object) =>
    ["web-prompt-preview", "builtin", backend, recency, body] as const,
  webPromptPreview: (backend: string, mode: string, text: string, recency: number | null, body: object) =>
    ["web-prompt-preview", backend, mode, text, recency, body] as const,
  assistantStatus: ["assistant", "status"] as const,
  assistantGrants: ["assistant", "grants"] as const,
  assistantGrantsFor: (clientId: string | undefined) => ["assistant", "grants", clientId] as const,
  assistantChange: (changeId: string | undefined) => ["assistant", "change", changeId] as const,
  uninstallPreview: ["uninstall", "preview"] as const,
  // The prefix of every support key below.
  support: ["support"] as const,
  supportStatus: ["support", "status"] as const,
  supportCheck: (checkId: string, args: unknown) => ["support", checkId, args] as const,
  supportSuggestions: ["support", "suggestions"] as const,
  supportLibraries: ["support", "libraries"] as const,
  supportHealth: ["support", "health"] as const,
  setupServers: ["setup", "servers"] as const,
};

/**
 * The built-in web search wording. `recency` is the Recent releases it follows, which `body`, what the server
 * is asked with, may leave to the server's own saved value. Both are part of the key.
 */
export function useBuiltinWebPrompt(
  backend: string,
  recency: number | null,
  body: WebPromptPreviewInput,
  enabled: boolean,
) {
  return useQuery({
    queryKey: queryKeys.webPromptPreviewBuiltin(backend, recency, body),
    queryFn: () => api.previewWebPrompt(body),
    enabled,
  });
}

/** The system prompt a row's own instructions would send. `recency` as for `useBuiltinWebPrompt`. */
export function useRowWebPrompt(
  backend: string,
  instructions: NonNullable<WebPromptPreviewInput["ai_instructions"]>,
  recency: number | null,
  body: WebPromptPreviewInput,
  enabled: boolean,
) {
  return useQuery({
    queryKey: queryKeys.webPromptPreview(backend, instructions.mode, instructions.text, recency, body),
    queryFn: () => api.previewWebPrompt({ ...body, ai_instructions: instructions }),
    enabled,
    // Keeps the last prompt on screen while the next one loads, rather than a skeleton per pause in typing.
    placeholderData: keepPreviousData,
  });
}

/**
 * Every account's share filter, read live from plex.tv on each call.
 *
 * `staleTime` is 60s because this costs a plex.tv roster read AND a PMS collections read per call,
 * and TanStack refetches on window focus — an owner alt-tabbing would otherwise hammer both. It is
 * short enough that the page stays a reading rather than a cache: the timestamp on screen is
 * `read_at` from the response, so an older answer says so itself.
 */
export function usePrivacyStatus() {
  return useQuery({
    queryKey: queryKeys.privacyStatus,
    queryFn: api.getPrivacyStatus,
    staleTime: 60_000,
  });
}

/** Whether AI assistants can connect, and at which address. */
export function useAssistantStatus() {
  return useQuery({ queryKey: queryKeys.assistantStatus, queryFn: api.getAssistantStatus });
}

/** Turn assistant access on at an address, or off with "". */
export function useSaveAssistantAddress() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.saveAssistantAddress,
    onSuccess: (status) => {
      queryClient.setQueryData(queryKeys.assistantStatus, status);
      void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants });
    },
  });
}

/** Whether an AI is connected for Ask Shortlist, and which one would answer. */
export function useAskAvailability() {
  return useQuery({ queryKey: queryKeys.ask, queryFn: api.getAsk });
}

/** The AI plans there are, the one signed in to, and a sign-in under way, which is followed until it ends. */
export function usePlans() {
  return useQuery({
    queryKey: queryKeys.plans,
    queryFn: api.getPlans,
    refetchInterval: (query) => (signInUnderWay(query.state.data?.sign_in) ? 1_500 : false),
  });
}

/** Whether no AI is connected. False until that is known, so nothing is switched off on a guess. */
export function useNoAi(): boolean {
  const settings = useSettings();
  const plans = usePlans();
  return !!settings.data && !!plans.data && !plans.isError && !aiConnected(settings.data, plans.data.plan);
}

export function usePlanModels(plan: Plan) {
  return useQuery({ queryKey: queryKeys.planModels(plan), queryFn: api.getPlanModels, staleTime: 5 * 60_000 });
}

/** The steps of a sign-in. Each answers with how it stands, shown at once rather than on the next read. */
export function usePlanSignIn() {
  const queryClient = useQueryClient();
  const show = (signIn: PlanSignIn | null) =>
    queryClient.setQueryData<Plans>(queryKeys.plans, (plans) => plans && { ...plans, sign_in: signIn });
  return {
    start: useMutation({ mutationFn: api.startPlanSignIn, onSuccess: show }),
    paste: useMutation({ mutationFn: api.pastePlanCode, onSuccess: show }),
    cancel: useMutation({ mutationFn: api.cancelPlanSignIn, onSuccess: () => show(null) }),
  };
}

/** After signing in or out, or switching to the plan: everything that says what the AI can do is read again. The
 *  saved provider changes with them, so the settings (and Ask Shortlist, kept under them) are too. */
export function usePlansChanged() {
  const queryClient = useQueryClient();
  return useCallback(() => {
    for (const queryKey of [
      queryKeys.plans,
      queryKeys.settings,
      queryKeys.themeCapabilities,
      queryKeys.imageProvider,
      queryKeys.agentStatus,
    ]) {
      void queryClient.invalidateQueries({ queryKey });
    }
  }, [queryClient]);
}

/** How the AI in use last tested, by AI. */
export const AI_CHECK = "ai-check";

/** Read again everything a finished sign-in changes. */
export function useSignInDone(signIn: PlanSignIn | null) {
  const queryClient = useQueryClient();
  const changed = usePlansChanged();
  const phase = signIn?.phase;
  // The server says "done" until the next sign-in, so only one seen to finish here is news.
  const before = useRef(phase);
  useEffect(() => {
    const finished = before.current && before.current !== "done";
    before.current = phase;
    if (phase !== "done") return;
    // An earlier test was of the old sign-in.
    if (finished) void queryClient.resetQueries({ queryKey: [AI_CHECK, "plan"] });
    changed();
  }, [phase, changed, queryClient]);
}

/** Saves the plan's model, or makes the signed-in plan the AI. The answer is shown at once, or the old value would
 *  come back until the next read. */
export function useSavePlan() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.savePlan,
    onSuccess: (plans) => {
      queryClient.setQueryData<Plans>(queryKeys.plans, plans);
      void queryClient.resetQueries({ queryKey: [AI_CHECK, "plan"] });  // Another model may answer differently.
    },
    onSettled: usePlansChanged(),
  });
}

export function useSession() {
  return useQuery({
    queryKey: queryKeys.session,
    queryFn: api.getSession,
    staleTime: 60_000,
  });
}

export function useSetupState(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.setupState,
    queryFn: api.getSetupState,
    staleTime: 30_000,
    enabled: options.enabled ?? true,
  });
}

export function useUsers() {
  return useQuery({ queryKey: queryKeys.users, queryFn: api.getUsers });
}

export function useRuns(collection?: string) {
  return useQuery({
    queryKey: collection
      ? ([...queryKeys.runs, { collection }] as const)
      : queryKeys.runs,
    queryFn: () => api.getRuns(collection),
  });
}

/** How many runs a "Load more" click fetches. Matches the server's default page. */
export const RUNS_PAGE = 50;

/**
 * The runs list, paged backwards through history.
 *
 * Cursor, not offset: runs are inserted while you read, so an offset would skip or repeat rows as
 * the list shifts under you. A short page means there is nothing older — the list is the only place
 * that knows, since the endpoint returns a plain array.
 */
export function useRunsPaged(collection?: string) {
  return useInfiniteQuery({
    queryKey: collection
      ? ([...queryKeys.runs, "paged", { collection }] as const)
      : ([...queryKeys.runs, "paged"] as const),
    queryFn: ({ pageParam }) =>
      api.getRuns(collection, pageParam as number | undefined, RUNS_PAGE),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (lastPage: Run[]) =>
      lastPage.length < RUNS_PAGE
        ? undefined
        : lastPage[lastPage.length - 1]?.id,
    // Same safety net as `useRun`: the list's SSE handler in `runs.tsx` only fires while the stream
    // is up. A tick refetches every page loaded so far, which after a few "Load more" presses is
    // several requests per 5s — accepted deliberately over the two ways to trim it, because both
    // cost correctness. `maxPages` would evict the older pages the operator just asked for, and
    // gating on `pages[0]` alone would stop polling a run that is still going but has been pushed
    // off the newest page by 50 later ones. It only ticks while a run is genuinely unfinished, and
    // React Query's default `refetchIntervalInBackground: false` pauses it on an unfocused tab.
    refetchInterval: (query) =>
      runsListRefetchIntervalMs(query.state.data?.pages),
  });
}

export function useRunsSummary() {
  return useQuery({
    queryKey: [...queryKeys.runs, "summary"] as const,
    queryFn: api.getRunsSummary,
  });
}

/**
 * The newest few runs, for a glance at the latest one (the dashboard's Last run).
 *
 * A few rather than one: the newest run may still be queued or running, and what the dashboard
 * reports is the newest FINISHED one. Under `queryKeys.runs`, so starting or finishing a run (which
 * invalidates that prefix) refreshes it too.
 */
export function useRecentRuns(limit = 10) {
  return useQuery({
    queryKey: [...queryKeys.runs, "recent", limit] as const,
    queryFn: () => api.getRuns(undefined, undefined, limit),
    refetchInterval: (query) => runsListRefetchIntervalMs(query.state.data && [query.state.data]),
  });
}

/**
 * Re-reads people after a block or unblock, leaving an open history mix as it is: the blocked title stays
 * listed there with its Undo, and the mix is read again the next time it is opened.
 */
function refreshAfterSeedChange(queryClient: QueryClient, userId: number) {
  const mixes = queryKeys.userHistoryMixes(userId);
  void queryClient.invalidateQueries({ queryKey: mixes, refetchType: "none" });
  return queryClient.invalidateQueries({
    queryKey: queryKeys.users,
    predicate: (query) => query.queryKey[2] !== mixes[2],
  });
}

export function useBlockSeed(userId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (seed: {
      tmdbId: number;
      title: string;
      mediaType?: string;
      year?: number;
    }) => api.blockSeed(userId, seed),
    onSuccess: () => refreshAfterSeedChange(queryClient, userId),
  });
}

export function useUnblockSeed(userId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ tmdbId, mediaType }: { tmdbId: number; mediaType?: string }) =>
      api.unblockSeed(userId, tmdbId, mediaType),
    onSuccess: () => refreshAfterSeedChange(queryClient, userId),
  });
}

export function useDeletedRows() {
  return useQuery({
    queryKey: queryKeys.deletedRows,
    queryFn: api.getDeletedRows,
  });
}

export function useClearDeletedRows() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (slug?: string) => api.clearDeletedRows(slug),
    // The dashboard totals change, so the report has to refetch — not just this list.
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.report });
    },
  });
}

export function useSchedule() {
  return useQuery({ queryKey: queryKeys.schedule, queryFn: api.getSchedule });
}

/**
 * What the blank schedule chip says for a job where blank means "use the built-in default".
 *
 * "Built-in (03:00)" from the `default_cron` /api/schedule reports for `kind`, the plain-English
 * description for a default that isn't a daily time, or "Daily" until that response lands. One hook
 * because four panels draw this chip, and a label fixed in only one of them left the rest saying
 * "Daily".
 */
export function useBuiltInScheduleLabel(kind: string): string {
  const schedule = useSchedule();
  const defaultCron =
    schedule.data?.jobs.find((j) => j.kind === kind)?.default_cron ?? "";
  const time = dailyCronTime(defaultCron);
  if (time) return `Built-in (${time})`;
  return (defaultCron && describeCron(defaultCron)) || "Daily";
}

export function useClearRuns() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.clearRuns,
    // Picks survive (metrics preserved), but the runs list and the dashboard's "Runs" card refresh.
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.runs });
      queryClient.invalidateQueries({ queryKey: queryKeys.report });
    },
  });
}

export function useRun(id: number, enabled = true) {
  return useQuery({
    queryKey: queryKeys.run(id),
    queryFn: () => api.getRun(id),
    enabled,
    // The safety net for a stream that is down: see `runRefetchIntervalMs`. Without it this page's
    // only refresh is `run.finished` over SSE, so a dropped connection leaves a finished run
    // reading "Running" — and a cancelled one stuck on "Stopping…" — until someone reloads.
    refetchInterval: (query) => runRefetchIntervalMs(query.state.data),
  });
}

/** The full-pipeline trace for one user in one run — fetched on demand (the blob is large), so
 *  callers gate it on `has_trace` and only enable it once the trace page is actually open. */
export function useRunUserTrace(runId: number, userId: number, enabled = true) {
  return useQuery({
    queryKey: queryKeys.runUserTrace(runId, userId),
    queryFn: () => api.getRunUserTrace(runId, userId),
    enabled,
  });
}

/** A SHARED row's trace. Same response shape as a user's — a shared row runs the same pipeline
 *  minus the per-person history stage — so one view renders both. */
export function useRunSharedRowTrace(
  runId: number,
  slug: string,
  enabled = true,
) {
  return useQuery({
    queryKey: queryKeys.runSharedRowTrace(runId, slug),
    queryFn: () => api.getRunSharedRowTrace(runId, slug),
    enabled,
  });
}

export function useSettings() {
  return useQuery({ queryKey: queryKeys.settings, queryFn: api.getSettings });
}

/** Whether the AI in use is the owner's plan. False until the settings are read. */
export function useOnPlan(): boolean {
  const settings = useSettings();
  return settings.data !== undefined && usesPlan(settings.data);
}

/** The built-in default of every setting. They never change while the app runs, so fetch once. */
export function useSettingDefaults() {
  return useQuery({
    queryKey: [...queryKeys.settings, "defaults"] as const,
    queryFn: api.getSettingDefaults,
    staleTime: Infinity,
  });
}

/** Whether the AI provider can generate poster images — for the row editor's Generate gate. */
export function useImageProvider() {
  return useQuery({
    queryKey: queryKeys.imageProvider,
    queryFn: api.getImageProvider,
  });
}

export function useRemoveUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.removeUser(id),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.users }),
  });
}

/** Switching people changes the list, and switching someone off takes their row away, which changes who may
 *  be picked as a watching account. */
function refetchAfterSwitching(queryClient: QueryClient) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: queryKeys.users }),
    queryClient.invalidateQueries({ queryKey: queryKeys.homeUsers }),
  ]);
}

export function usePatchUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, patch }: { id: number; patch: UserPatch }) =>
      api.patchUser(id, patch),
    // Flip the switch in the cache immediately so the toggle responds to the click, not to the
    // round-trip. Only `enabled` drives the users-list UI; other patches settle via the refetch.
    onMutate: async ({ id, patch }) => {
      if (patch.enabled === undefined) return { previous: undefined };
      await queryClient.cancelQueries({ queryKey: queryKeys.users });
      const previous = queryClient.getQueryData<User[]>(queryKeys.users);
      queryClient.setQueryData<User[]>(queryKeys.users, (old) =>
        old?.map((u) =>
          u.id === id ? { ...u, enabled: patch.enabled ?? u.enabled } : u,
        ),
      );
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous)
        queryClient.setQueryData(queryKeys.users, context.previous);
    },
    onSettled: (_data, _error, { patch }) => {
      // The Email page shows whose address is whose, and its previews what each person is called.
      if ([patch.email_address, patch.shown_name, patch.nickname].some((value) => value !== undefined)) void queryClient.invalidateQueries({ queryKey: queryKeys.email });
      return refetchAfterSwitching(queryClient);
    },
  });
}

export function useSetAllUsersEnabled() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (enabled: boolean) => api.setAllUsersEnabled(enabled),
    // Select all / none flips every row at once. Without this the switches don't move until every
    // write settles, so the click reads as "nothing happened" then everything jumps. Flip the cache
    // up front (one bulk request still runs in the background), and reconcile / roll back on settle.
    onMutate: async (enabled) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.users });
      const previous = queryClient.getQueryData<User[]>(queryKeys.users);
      queryClient.setQueryData<User[]>(queryKeys.users, (old) =>
        old?.map((u) => ({ ...u, enabled })),
      );
      return { previous };
    },
    onError: (_err, _enabled, context) => {
      if (context?.previous)
        queryClient.setQueryData(queryKeys.users, context.previous);
    },
    onSettled: () => refetchAfterSwitching(queryClient),
  });
}

export function useStartRun() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: RunRequest) => api.startRun(body),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.runs }),
  });
}

export function useCancelRun() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.cancelRun(id),
    // Both keys named, rather than leaning on `["runs"]` reaching `["runs", id]` by prefix match.
    // That match is real (checked against the installed @tanstack/query-core), but it is implicit:
    // renaming a key could silently stop the detail page refreshing with nothing to catch it.
    //
    // This only ever reports "cancel requested" — cancellation is cooperative, so the run finishes
    // the person it is on and then bails. What the run SETTLED as arrives later, over SSE or via
    // `runRefetchIntervalMs`; this invalidation is not a substitute for either.
    //
    // On a refusal too: it usually means the run has just ended, which the page should then show.
    onSettled: (_data, _error, id) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.runs });
      queryClient.invalidateQueries({ queryKey: queryKeys.run(id) });
    },
  });
}

/**
 * What was read through a saved connection, and so is stale once that connection changes. These
 * queries are not keyed on the address or key, and the settings tabs stay mounted, so nothing else
 * would read them again.
 */
const CONNECTION_DEPENDENTS = [
  {
    setting: /^requests\.(radarr|sonarr|overseerr)\.(url|apikey)$/,
    queries: [queryKeys.arrOptionsAll, queryKeys.seerrOptions, queryKeys.requestRowSourcesAll],
  },
  {
    setting: /^curator\./,
    queries: [queryKeys.themeCapabilities, queryKeys.imageProvider, queryKeys.plans, queryKeys.agentStatus],
  },
];

/** Refetches whatever was read from the settings `keys`, after they change. */
function useSettingsChanged() {
  const queryClient = useQueryClient();
  return (keys: string[]) => {
    // The rows too: the default row's name and size are settings (`row.*`), and an editor opened
    // from a stale row list sends the old name on Save, which the server writes back into Settings.
    queryClient.invalidateQueries({ queryKey: queryKeys.settings });
    queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    // Each person's `called` is worked out from these two.
    if (keys.includes("row.user_name") || keys.includes("email.user_name"))
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
    if (keys.includes("row.language")) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.seasons });
      void queryClient.invalidateQueries({ queryKey: queryKeys.seasonPresets });
    }
    if (keys.some((key) => key.startsWith("email.") || key.startsWith("requests.")))
      void queryClient.invalidateQueries({ queryKey: queryKeys.email });
    if (keys.some((key) => key.startsWith("trailers.") || key.startsWith("requests.")))
      void queryClient.invalidateQueries({ queryKey: queryKeys.trailers });
    // Only for a connection key: every auto-saving section saves through here, and these reads
    // are slow calls to other apps.
    for (const { setting, queries } of CONNECTION_DEPENDENTS) {
      if (!keys.some((key) => setting.test(key))) continue;
      queries.forEach((queryKey) => void queryClient.invalidateQueries({ queryKey }));
    }
  };
}

export function useEmailStatus(enabled: boolean) {
  return useQuery({ queryKey: queryKeys.email, queryFn: api.getEmailStatus, enabled });
}

export function useEmailPreview(userId: number | null, draft: EmailDraft, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.emailPreview(userId, draft),
    queryFn: () => api.getEmailPreview(userId!, draft),
    enabled: enabled && userId !== null,
    // The last one stays while a change loads, but never another person's under this one's name.
    placeholderData: (previous, query) => (query?.queryKey[2] === userId ? previous : undefined),
  });
}

export function useRequestEmailPreview(userId: number | null, draft: EmailRequestDraft, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.requestEmailPreview(userId, draft),
    queryFn: () => api.getRequestEmailPreview(userId!, draft),
    enabled: enabled && userId !== null,
    placeholderData: (previous, query) => (query?.queryKey[2] === userId ? previous : undefined),
  });
}

/** How far the library has been read. Polls while its panel is on screen, as the count only moves by itself. */
export function useLibraryStatus(enabled: boolean, pollEvery?: (status: LibraryStatus | undefined) => number | false) {
  return useQuery({
    queryKey: queryKeys.libraryStatus,
    queryFn: api.getLibraryStatus,
    enabled,
    refetchInterval: pollEvery ? (query) => pollEvery(query.state.data) : enabled ? 15_000 : false,
  });
}

/** An account change also writes settings (the address, the provider), so both are re-read. */
export function useEmailChanged() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.email });
    void queryClient.invalidateQueries({ queryKey: queryKeys.settings });
  };
}

export function useConnectEmail() {
  const changed = useEmailChanged();
  return useMutation({
    mutationFn: api.connectEmail,
    onSuccess: (result) => {
      if (result.ok) changed();
    },
  });
}

export function useDisconnectEmail() {
  const changed = useEmailChanged();
  return useMutation({ mutationFn: api.disconnectEmail, onSuccess: changed });
}

export function useStartMicrosoftSignIn() {
  return useMutation({ mutationFn: api.startMicrosoftSignIn });
}

/** Asks every 5 s whether the code has been entered, until there is an answer or `enabled` goes off. */
export function useMicrosoftCheck(code: string, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.microsoftSignIn(code),
    queryFn: api.checkMicrosoftSignIn,
    enabled,
    retry: false,
    gcTime: 0,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return enabled && (status === undefined || status === "waiting") ? 5000 : false;
    },
  });
}

export function useSendEmailNow() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.sendEmailNow,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.email }),
  });
}

export function useSendEmailTest() {
  return useMutation({ mutationFn: api.sendEmailTest });
}

/** Sends the draft on screen, as one person would get it, to the owner. */
export function useSendEmailDraft() {
  return useMutation({
    mutationFn: ({ userId, draft }: { userId: number; draft: EmailDraft }) => api.sendEmailDraft(userId, draft),
  });
}

export function useSendRequestEmailDraft() {
  return useMutation({
    mutationFn: ({ userId, draft }: { userId: number; draft: EmailRequestDraft }) =>
      api.sendRequestEmailDraft(userId, draft),
  });
}

/** Read again after a save, which may have added an earlier version. */
export function useEmailTemplateInfo(look: EmailLook, enabled: boolean, email?: RequestEmailKind) {
  return useQuery({
    queryKey: queryKeys.emailTemplate(look, email),
    queryFn: () => api.getEmailTemplate(look, email),
    enabled,
    // The values and versions do not change with the look.
    placeholderData: keepPreviousData,
  });
}

export function useAskEmailTemplate() {
  return useMutation({ mutationFn: api.askEmailTemplate });
}

export function useTrailerStatus(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.trailers,
    queryFn: api.getTrailerStatus,
    enabled,
    // While clips are being made or removed, so the counts and problems arrive when they are done.
    refetchInterval: (query) => {
      if (!query.state.data?.preparing && !query.state.data?.removing) return false;
      return query.state.error ? 15_000 : 3000;
    },
  });
}

/** The libraries and the folder the Titles to ask for row would use. `folder` is one the owner typed, or "". */
export function useTrailerLook(folder: string, enabled: boolean) {
  return useQuery({
    queryKey: [...queryKeys.trailerLook, folder] as const,
    queryFn: () => api.getTrailerSetup(folder),
    enabled,
    // The last answer stays while another folder is looked at.
    placeholderData: (previous) => previous,
  });
}

/** Turning on or off also writes settings and the row, so everything read from those is read again. */
function useTrailersSwitched() {
  const queryClient = useQueryClient();
  return (status: TrailerStatus) => {
    queryClient.setQueryData(queryKeys.trailers, status);
    void queryClient.invalidateQueries({ queryKey: queryKeys.settings });
    void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    void queryClient.invalidateQueries({ queryKey: queryKeys.trailerLook });
  };
}

export function useTurnTrailersOn() {
  return useMutation({ mutationFn: api.turnTrailersOn, onSuccess: useTrailersSwitched() });
}

export function useTurnTrailersOff() {
  return useMutation({ mutationFn: api.turnTrailersOff, onSuccess: useTrailersSwitched() });
}

export function useSaveSettings() {
  const changed = useSettingsChanged();
  return useMutation({
    mutationFn: (settings: Settings) => api.putSettings(settings),
    onSuccess: (_saved, patch) => changed(Object.keys(patch)),
  });
}

/** The sign-in saves the provider on the server, so it is read again as after any save. */
export function useFinishOpenRouterSignIn(onSaved?: (result: { ok: boolean }) => void) {
  const changed = useSettingsChanged();
  return useMutation({
    mutationFn: api.finishOpenRouterSignIn,
    onSuccess: (result) => {
      changed(["curator.provider", "curator.openai_base_url", "curator.api_key", "curator.model"]);
      onSaved?.(result);
    },
  });
}

export function useResetSettings() {
  const changed = useSettingsChanged();
  return useMutation({
    mutationFn: (keys: string[]) => api.resetSettings(keys),
    onSuccess: (_saved, keys) => changed(keys),
  });
}

export function useApiToken() {
  return useQuery({
    queryKey: queryKeys.apiToken,
    queryFn: api.getApiToken,
    staleTime: 30_000,
  });
}

export function useCreateApiToken() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.createApiToken(),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.apiToken }),
  });
}

export function useRevokeApiToken() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.revokeApiToken(),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.apiToken }),
  });
}

export function useSsoSettings() {
  return useQuery({ queryKey: queryKeys.ssoSettings, queryFn: api.getSsoSettings });
}

/** Save the provider, then leave for it to sign in. The save stands even when connecting can't start. */
export function useSaveAndConnectSso() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: SsoSettingsInput) => {
      const saved = await api.putSsoSettings(body);
      queryClient.setQueryData(queryKeys.ssoSettings, saved);
      const { url } = await api.connectSso();
      window.location.assign(url);
    },
  });
}

export function useDisconnectSso() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.disconnectSso(),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKeys.ssoSettings, saved);
      // A single sign-on session ends with the connection, so this is what sends it to the login page.
      return queryClient.invalidateQueries({ queryKey: queryKeys.session });
    },
  });
}

export function useStartSsoLogin() {
  return useMutation({
    mutationFn: () => api.startSsoLogin(),
    onSuccess: ({ url }) => window.location.assign(url),
  });
}

export function useCollections() {
  return useQuery({
    queryKey: queryKeys.collections,
    queryFn: api.listCollections,
  });
}

/**
 * Re-read what a saved row can change. Settings too: renaming the default row writes the shared
 * `row.name_template` setting, and a Settings page holding the old name would save it back.
 */
export function useRefreshRowsAndSettings() {
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    void queryClient.invalidateQueries({ queryKey: queryKeys.settings });
  }, [queryClient]);
}

/** `Body` is the whole row from the editor, or `CollectionBody` for a caller that changes only part of it. */
export function useSaveCollection<Body extends CollectionBody = CollectionInput>() {
  const queryClient = useQueryClient();
  const refresh = useRefreshRowsAndSettings();
  return useMutation({
    mutationFn: ({ id, body }: { id: number | null; body: Body }) =>
      id === null ? api.createCollection(body) : api.updateCollection(id, body),
    onSuccess: (saved) => {
      // Into the list at once: a control showing the saved value must not fall back to the old one
      // while the list is read again.
      queryClient.setQueryData<Collection[]>(queryKeys.collections, (rows) =>
        rows?.map((row) => (row.id === saved.id ? saved : row)),
      );
      refresh();
    },
  });
}

export function useDeleteCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.deleteCollection(id),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.collections }),
  });
}

/** Overseerr/Jellyseerr accounts for the "request as" dropdown — only fetched once it's connected. */
export function useSeerrOptions(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.seerrOptions,
    queryFn: () => api.getSeerrOptions(),
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/**
 * Whether a "Your requests" row can know who asked for what, with `pattern` previewed as own tags.
 *
 * Never per keystroke: the endpoint reads Overseerr and every Arr in turn. Callers fetch once with
 * the saved pattern and then call `refetch()` from a Check button.
 */
export function useRequestRowSources(pattern: string, enabled: boolean, rowId: number | null = null) {
  return useQuery({
    queryKey: queryKeys.requestRowSources(pattern, rowId),
    queryFn: () => api.getRequestRowSources(pattern, rowId),
    enabled,
    // Up to a few dozen HTTP calls to Overseerr and the Arrs per read, for a row that is built
    // nightly: five minutes is fresh enough, and a tab switch must not re-run it.
    staleTime: 5 * 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** Quality profiles + root folders for a Sonarr/Radarr — only fetched once it's connected. */
export function useArrOptions(service: "radarr" | "sonarr", enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.arrOptions(service),
    queryFn: () => api.getArrOptions(service),
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/** A short non-crypto fingerprint (FNV-1a) so a credential can key the model-list cache without the
 * raw api key sitting in the query cache / React Query Devtools. Cache discriminator only. */
function fingerprint(value: string): string {
  if (!value) return "";
  let hash = 2166136261;
  for (let i = 0; i < value.length; i++) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(36);
}

/** Model ids the AI provider offers, for the model picker. Sends the (possibly unsaved) provider +
 * key/URL being edited so switching provider or typing a key refetches; keyed on the provider plus a
 * fingerprint of the credential so the cache distinguishes them without holding the raw key. Callers
 * should pass a DEBOUNCED credential so typing a key doesn't refetch per keystroke. An empty result
 * leaves the free-text override. */
export function useCuratorModels(
  params: { provider: string; apiKey?: string; ollamaUrl?: string },
  enabled: boolean,
) {
  // BOTH inputs, not whichever is set first: a local/OpenAI-compatible server can now carry a key
  // as well as a URL, and keying on the key alone would serve a cached list from the previous
  // server when only the URL changed.
  // `\u0000` as an escape, not a literal NUL byte in the source. Written literally it makes
  // the file binary to every tool that reads it: `file` reports "data", and `grep` returns
  // NOTHING for the whole file rather than erroring, so a search for any symbol in here comes
  // back silently empty. The separator still has to be a character that cannot appear in a
  // key or a URL, so the value stays the same.
  const credential = `${params.apiKey ?? ""}\u0000${params.ollamaUrl ?? ""}`;
  return useQuery({
    queryKey: queryKeys.curatorModels(params.provider, fingerprint(credential)),
    queryFn: () =>
      api.getCuratorModels({
        provider: params.provider,
        api_key: params.apiKey || undefined,
        // Sent under the legacy field name the endpoint still accepts; it feeds the one
        // local/self-hosted provider's base URL either way.
        ollama_url: params.ollamaUrl || undefined,
      }),
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/** The season catalogue: the built-ins and the owner's own (#137). `enabled` lets a component that
 *  shows seasons only on a seasonal row avoid asking for them on every other row. Saving a season
 *  refreshes it; the minute's `staleTime` is for what changes elsewhere — which rows use a season,
 *  and its next dates at midnight. */
export function useSeasons(enabled = true) {
  return useQuery({
    queryKey: queryKeys.seasons,
    queryFn: () => api.getSeasons(),
    staleTime: 60_000,
    enabled,
  });
}

export function useSeasonPresets(enabled = true) {
  return useQuery({
    queryKey: queryKeys.seasonPresets,
    queryFn: () => api.getSeasonPresets(),
    staleTime: 60_000,
    retry: false,
    enabled,
  });
}

/** How many films a draft season finds in the libraries. Debounce `draft` in the caller: every change
 *  of source is a new count. The first count of a session can take several seconds (the server reads
 *  the libraries), so nothing here retries on its own, and the same draft is never counted twice in
 *  five minutes — a list of seasons and the editor opened on one of them share the count.
 *
 *  `keepPrevious` holds the last count on screen while the next one runs, for the editor, where a
 *  number that blinks to a skeleton on every tick would be harder to follow than one that updates. */
export function useSeasonPreview(
  draft: SeasonPreviewInput,
  { enabled = true, keepPrevious = false }: { enabled?: boolean; keepPrevious?: boolean } = {},
) {
  return useQuery({
    queryKey: queryKeys.seasonPreview(draft),
    // The draft rides along, so a count held on screen while the next one runs says what it counted.
    queryFn: async () => ({ ...(await api.previewSeason(draft)), draft }),
    staleTime: 5 * 60_000,
    retry: false,
    // Only after a refusal for a missing setup step: the owner went to Settings (in another tab) to add
    // the TMDB key, and coming back is the moment to count again.
    refetchOnWindowFocus: (query) => needsSetup(query.state.error),
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    enabled,
  });
}

/** Which waiting inbox movies draft hold picks would catch — the request settings' live check. */
export function useHoldPreview(draft: HoldPreviewInput, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.holdPreview(draft),
    queryFn: () => api.previewHolds(draft),
    staleTime: 60_000,
    retry: false,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    enabled,
  });
}

/** When a date rule next falls, for the editor's "Next: …" line. Asked apart from the count, so a count
 *  that fails never takes the date with it. The answer only moves at midnight. */
export function useSeasonNextDate(rule: DateRule) {
  return useQuery({
    queryKey: queryKeys.seasonNextDate(rule),
    queryFn: () => api.getSeasonNextDate(rule),
    staleTime: 60 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

/** The editor's searches answer nothing under 2 characters, so they aren't asked. */
const MIN_SEARCH = 2;

function useSeasonSearch<T>(kind: SearchKind, q: string, load: (q: string) => Promise<T[]>) {
  const query = q.trim();
  return useQuery({
    queryKey: queryKeys.seasonSearch(kind, query),
    queryFn: () => load(query),
    staleTime: 5 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
    enabled: query.length >= MIN_SEARCH,
  });
}

/** TMDB tags matching `q`. The request holds' Shows panel asks with `media` "show", which counts shows
 *  rather than films, so it is cached apart. */
export function useTmdbTags(q: string, media: "movie" | "show" = "movie") {
  const load = media === "show" ? (query: string) => api.getTmdbTags(query, "show") : api.getTmdbTags;
  return useSeasonSearch(media === "show" ? "show-tags" : "tags", q, load);
}

/** TMDB production companies matching `q`, for the request holds' studio exceptions. */
export function useTmdbCompanies(q: string) {
  return useSeasonSearch("companies", q, api.getTmdbCompanies);
}

export function usePlexCollections(q: string) {
  return useSeasonSearch("collections", q, api.getPlexCollections);
}

export function useLibrarySearch(q: string) {
  return useSeasonSearch("library", q, api.searchLibrary);
}

/** After any season is saved or deleted: the catalogue, the presets still on offer, and the rows.
 *  The catalogue and presets are always awaited, so a caller that ticks the new season reads a catalogue
 *  that already has it and no card offers it twice. The rows are awaited only after a delete, which
 *  unticks the season from every row that had it: the editor compares its form with the saved row, and
 *  a stale one would show the deletion as an unsaved change. A save changes no row, and building the
 *  list is the server's slowest read (it held the save's spinner for seconds while a run was going). */
function useInvalidateSeasons({ awaitRows = false }: { awaitRows?: boolean } = {}) {
  const queryClient = useQueryClient();
  return () => {
    const rows = queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    return Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.seasons }),
      queryClient.invalidateQueries({ queryKey: queryKeys.seasonPresets }),
      awaitRows ? rows : undefined,
    ]);
  };
}

export function useCreateSeason() {
  const invalidate = useInvalidateSeasons();
  return useMutation({
    mutationKey: queryKeys.seasonCreate,
    mutationFn: (body: SeasonInput) => api.createSeason(body),
    onSuccess: invalidate,
  });
}

export function useUpdateSeason() {
  const invalidate = useInvalidateSeasons();
  return useMutation({
    mutationFn: ({ slug, body }: { slug: string; body: SeasonInput }) => api.updateSeason(slug, body),
    onSuccess: invalidate,
  });
}

export function useRenameSeason() {
  const invalidate = useInvalidateSeasons();
  return useMutation({
    mutationFn: ({ slug, body }: { slug: string; body: SeasonName }) => api.renameSeason(slug, body),
    onSuccess: invalidate,
  });
}

export function useDeleteSeason() {
  const invalidate = useInvalidateSeasons({ awaitRows: true });
  return useMutation({
    mutationFn: (slug: string) => api.deleteSeason(slug),
    onSuccess: invalidate,
  });
}

export function useLibraries() {
  return useQuery({
    queryKey: queryKeys.libraries,
    queryFn: () => api.getLibraries(),
    staleTime: 60_000,
    retry: false,
  });
}

export function useLibraryCollections(key: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.libraryCollections(key),
    queryFn: () => api.getLibraryCollections(key),
    staleTime: 60_000,
    retry: false,
    enabled,
  });
}

export function useOwnedCollections() {
  return useQuery({
    queryKey: queryKeys.ownedCollections,
    queryFn: () => api.getOwnedCollections(),
    retry: false,
    enabled: false, // only refetch() runs it: this scans every Plex collection
  });
}

export function useUserRows(id: number) {
  return useQuery({
    queryKey: queryKeys.userRows(id),
    queryFn: () => api.getUserRows(id),
  });
}

export function useUserRuns(id: number) {
  return useQuery({
    queryKey: queryKeys.userRuns(id),
    queryFn: () => api.getUserRuns(id),
  });
}

export function useUserRunsSummary(id: number) {
  return useQuery({
    queryKey: queryKeys.userRunsSummary(id),
    queryFn: () => api.getUserRunsSummary(id),
  });
}

export function useUserHistory(id: number) {
  return useQuery({
    queryKey: queryKeys.userHistory(id),
    queryFn: () => api.getUserHistory(id),
    retry: false, // a live per-user Plex read; surface the error rather than hammering
  });
}

/** This week's history mix for one row. A live per-user Plex read, so mount its reader only when asked. */
export function useHistoryMix(id: number, collectionId: number, sectionKey = "") {
  return useQuery({
    queryKey: queryKeys.userHistoryMix(id, collectionId, sectionKey),
    queryFn: () => api.getHistoryMix(id, collectionId, sectionKey),
    retry: false,
  });
}

/** What they did with their picks — finished, part-watched, abandoned. */
export function useUserOutcomes(id: number) {
  return useQuery({
    queryKey: queryKeys.userOutcomes(id),
    queryFn: () => api.getUserOutcomes(id),
  });
}

/** A page of someone's cached watched set. `placeholderData` keeps the previous page on screen while
 *  a new search resolves — without it every keystroke blanks the list to a skeleton, which reads as
 *  "no results" for a moment and makes typing feel broken. */
export function useUserWatched(id: number, filters: WatchedFilters) {
  return useQuery({
    queryKey: queryKeys.userWatched(id, filters),
    queryFn: () => api.getUserWatched(id, filters),
    placeholderData: keepPreviousData,
  });
}

/** Plex Home users the owner could move their watching to. A live plex.tv read that runs on mount;
 *  the "look again" button refetches it. */
export function useHomeUserCandidates() {
  return useQuery({
    queryKey: queryKeys.homeUsers,
    queryFn: () => api.listHomeUsers(),
    retry: false,
  });
}

export function useTransferWatchHistory() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      to_user_id: number;
      from_user_id?: number;
      dry_run: boolean;
    }) => api.transferWatchHistory(body),
    onSuccess: (result) => {
      // A dry run changed nothing, so refetching would only churn. A real one rewrote someone's
      // watched set, which the users list and every watch-history panel read from.
      if (result.dry_run) return;
      queryClient.invalidateQueries({ queryKey: queryKeys.users });
      queryClient.invalidateQueries({ queryKey: queryKeys.watchSnapshots });
    },
  });
}

export function useWatchSnapshots() {
  return useQuery({
    queryKey: queryKeys.watchSnapshots,
    queryFn: () => api.listWatchSnapshots(),
    retry: false,
  });
}

export function useUndoWatchTransfer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { snapshot_id: number; dry_run: boolean }) =>
      api.undoWatchTransfer(body),
    onSuccess: (result) => {
      // Same reasoning as the transfer: an undo rewrites the same watched set back again, so the
      // views reading it are just as stale afterwards.
      if (result.dry_run) return;
      queryClient.invalidateQueries({ queryKey: queryKeys.users });
      queryClient.invalidateQueries({ queryKey: queryKeys.watchSnapshots });
    },
  });
}

export function useSetUserRowOverride(userId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      collectionId,
      patch,
    }: {
      collectionId: number;
      patch: RowOverridePatch;
    }) => api.setUserRowOverride(userId, collectionId, patch),
    // Here and not on the `mutate` call, so a save sent as the page is left still refreshes both.
    onSuccess: () => {
      // What the saved counts pick is no longer what a fetched mix shows.
      void queryClient.invalidateQueries({ queryKey: queryKeys.userHistoryMixes(userId) });
      return queryClient.invalidateQueries({ queryKey: queryKeys.userRows(userId) });
    },
  });
}

/**
 * One page of one inbox tab. The server filters, sorts and pages, so every control is part of the key and
 * a change refetches. The previous page stays on screen while the next loads, so paging and typing do not
 * flash a skeleton. Every mutation invalidates `["requests"]`, a prefix of this key.
 */
export function useRequestsPage(params: RequestListParams, options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: [...queryKeys.requests, params],
    queryFn: () => api.listRequestsPage(params),
    placeholderData: keepPreviousData,
    ...options,
  });
}

export function useWatchlistStatus(options: { enabled?: boolean } = {}) {
  // Under the inbox's key, so an action there reads it again.
  return useQuery({
    queryKey: [...queryKeys.requests, "watchlists"] as const,
    queryFn: api.getWatchlistStatus,
    ...options,
  });
}

/** The "Who asked" figures, over the last `days` days or all time. */
export function useRequestsAsked(days: 30 | 90 | null) {
  return useQuery({
    queryKey: [...queryKeys.requests, "asked", days] as const,
    queryFn: () => api.getRequestsAsked(days),
    placeholderData: keepPreviousData,
  });
}

/** How many titles need the owner: what people asked for once they can ask, else every waiting title. Under the inbox's own key, so every action there refreshes it. */
export function useRequestsWaiting() {
  return useQuery({
    queryKey: [...queryKeys.requests, "waiting"] as const,
    queryFn: () => api.listRequestsPage({ status: "pending", limit: 1 }),
    select: (page) => page.counts.needs_you,
  });
}

/**
 * A title genuinely mid-transfer — the only state that changes on its own within seconds.
 *
 * `queued` is deliberately NOT here. It reads like a transient but is not: `_status_for` returns it
 * for "monitored, nothing on disk, nothing in the queue" (`engine/clients/arr.py`), which is the
 * resting state of a monitored title that is unreleased or simply unfindable. One of those in the
 * inbox would hold a 10-second whole-library poll open for as long as the tab stayed focused,
 * waiting on a change that may be months away.
 */
const ARR_DOWNLOADING = "downloading";

/** An Arr that didn't answer. Worth re-asking — this one clears itself the moment it comes back. */
const ARR_UNREACHABLE = "unreachable";

/** The two paces of the Arr poll: something is downloading, or an app is waiting to be reached. */
const ARR_FAST_MS = 10_000;
const ARR_RECOVER_MS = 30_000;

/**
 * How often to re-ask the Arrs, given their last answer. `false` = don't.
 *
 * Exported so the rule itself is testable. One fetch is a WHOLE-LIBRARY read from each Arr
 * (`RadarrClient.status_by_tmdb` pulls `/api/v3/movie` entire), so the difference between "poll
 * while something is moving" and "poll forever" is megabytes a minute on a large library for as
 * long as a tab happens to be open.
 *
 * Two things earn a timer, for opposite reasons. A DOWNLOADING title will change within seconds, so
 * it gets the fast pace. An UNREACHABLE app is the case that cannot recover on its own: a failed
 * lookup returns no statuses at all, so keying the timer off the titles meant the "Can't reach
 * Radarr" badge sat there until the operator happened to refocus the tab — the moment least likely
 * to coincide with the app coming back. Everything else has already settled and is left alone.
 */
export function arrStatusInterval(
  status: ArrStatus | undefined,
): number | false {
  if (!status) return false;
  // The fast pace is for a title that will change within seconds. On the Overseerr route nothing
  // reports that, so it never earns one — the same reasoning that already excludes `queued`.
  //
  // Overseerr's status enum has no "downloading right now": PROCESSING means "approved and handed
  // to the Arr", which is the resting state of an approved-but-unreleased film, and
  // PARTIALLY_AVAILABLE is the resting state of every currently-airing series. Both read as
  // `downloading` here — permanently — so this would poll for ever. And one poll costs far more
  // than on the Arr route: `RadarrClient.status_by_tmdb` is a single request, while Overseerr has
  // no bulk lookup and must be walked a page at a time across the whole library — 27 requests on a
  // real 26,941-row instance, against Radarr's one. An unreachable
  // instance still earns the recovery timer below, because that is the state that cannot clear
  // itself.
  const viaSeerr = status.overseerr !== "off";
  if (
    !viaSeerr &&
    Object.values(status.statuses ?? {}).some(
      (title) => title === ARR_DOWNLOADING,
    )
  ) {
    return ARR_FAST_MS;
  }
  return status.radarr === ARR_UNREACHABLE ||
    status.sonarr === ARR_UNREACHABLE ||
    status.overseerr === ARR_UNREACHABLE
    ? ARR_RECOVER_MS
    : false;
}

/**
 * Live Sonarr/Radarr state for the inbox's badges.
 *
 * It POLLS. A single fetch on mount would leave a title that finished downloading while you watched
 * the page reading "Searching" until you reloaded, and a title you had just sent would show no
 * status at all unless sending invalidates this key.
 *
 * Polls ONLY while a title is actually moving. One fetch is a whole-library read from each Arr
 * (`RadarrClient.status_by_tmdb` pulls `/api/v3/movie` entire), which is the right shape for asking
 * about a whole inbox at once and the wrong thing to repeat on a timer forever: an inbox where
 * everything has already downloaded has no reason to re-read the library every 30 seconds for as
 * long as the tab happens to be open, and on a large library that is megabytes a minute for nothing.
 *
 * So the timer runs only while a title is downloading (a queued one does not count) or an app could not
 * be reached, which is retried every 30 seconds (see `arrStatusInterval`). The two other ways the answer moves are both covered
 * without polling: sending a title invalidates this key outright (`useSendRequests`), and coming
 * back to the tab refetches on focus, which is when a title someone added to Radarr by hand shows
 * up. React Query also holds the interval to mounted components, so a closed page costs nothing.
 */
export function useArrStatus() {
  return useQuery({
    queryKey: queryKeys.arrStatus,
    queryFn: api.getArrStatus,
    refetchInterval: (query) => arrStatusInterval(query.state.data),
  });
}

export function useNotifications() {
  return useQuery({
    queryKey: queryKeys.notifications,
    queryFn: api.getNotifications,
    // Poll so a failed run / new release surfaces without a manual refresh.
    refetchInterval: 60_000,
    staleTime: 30_000,
  });
}

/** `quiet` shows no message on failure, for a click whose main effect already happened. */
export function useDismissNotification({ quiet = false }: { quiet?: boolean } = {}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.dismissNotification(id),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.notifications }),
    // A toast, because the panel has no room for a message and may be closed by the time it fails.
    onError: (error) => {
      if (!quiet) toast.error(apiErrorMessage(error, "Couldn’t dismiss that notification. Try again."));
    },
  });
}

export function useWhatsNew() {
  return useQuery({
    queryKey: queryKeys.whatsNew,
    queryFn: api.getWhatsNew,
    // Once per page load. An upgrade restarts the server, and the app is reloaded to reach it.
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
}

export function useMarkWhatsNewSeen() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (version: string) => api.markWhatsNewSeen(version),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.whatsNew }),
  });
}

export function useVersion() {
  return useQuery({
    queryKey: queryKeys.version,
    queryFn: api.getVersion,
    staleTime: 3600_000, // check once per hour
    refetchOnWindowFocus: false,
  });
}

const reportQuery = (window: ReportWindow) => ({
  queryKey: queryKeys.reportWindow(window),
  queryFn: async ({ client }: { client: QueryClient }) => {
    const fresh = await api.getReport(window);
    // Written here, not on `data`, so placeholder data is never saved back as if it were fetched.
    // Signing out empties the client: a report still on its way then is owner data, and stays off the disk.
    if (client.getQueryState(queryKeys.reportWindow(window))) saveCachedReport(window, fresh);
    return fresh;
  },
  staleTime: 60_000,
});

export function useReport(window: ReportWindow = "30") {
  return useQuery({
    ...reportQuery(window),
    // Show the report remembered for the SELECTED window first; only without one, keep the previous
    // window on screen while the new one loads. Placeholder (unlike initialData) leaves the query
    // pending-then-refetching.
    placeholderData: (previous) => loadCachedReport(window) ?? previous,
  });
}

/**
 * Load the report's other windows once the selected one is in, so switching to one shows its figures at once.
 *
 * One at a time, and only the ones with nothing to show yet: each is a few seconds of work for the server on a big
 * history. An old one is refreshed by the switch, and so is one that failed to load.
 */
export function usePrefetchReports(windows: readonly ReportWindow[], selectedIsIn: boolean) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!selectedIsIn) return;
    let stopped = false;
    void (async () => {
      for (const window of windows) {
        const query = reportQuery(window);
        if (queryClient.getQueryData(query.queryKey)) continue;
        await queryClient.prefetchQuery(query);
        // Gone from the client means signed out.
        if (stopped || !queryClient.getQueryState(query.queryKey)) return;
      }
    })();
    return () => {
      stopped = true;
    };
  }, [queryClient, windows, selectedIsIn]);
}

/**
 * Kick off a watch-history sync, and refresh the report once it actually finishes.
 *
 * The sync runs in the background, so the POST returning tells you nothing about when it's done —
 * a flat `setTimeout` guess would refetch before the sync landed (a slow server) or long after (a
 * fast one, leaving the "last synced" time stale in between). The
 * sync emits `sync.finished` on the shared SSE bus the moment it's actually done; this
 * listens for that instead of guessing.
 */
export function useSyncWatched() {
  const queryClient = useQueryClient();
  useSSE({
    onReconnect: () => void queryClient.invalidateQueries({ queryKey: queryKeys.report }),
    onSyncFinished: (event) => {
      // Both kinds move the report: `watched` is the nightly sync re-reading Plex, `credited` is the
      // live pass that runs the moment someone stops playing a pick. They are separate kinds because
      // the Jobs page announces `watched` as "watch history is up to date", which is a claim the
      // live pass cannot make — it reads nothing from Plex.
      if (event.kind === "watched" || event.kind === "credited") {
        void queryClient.invalidateQueries({ queryKey: queryKeys.report });
      }
    },
  });
  return useMutation({
    mutationFn: api.syncWatched,
  });
}

/** The lists a send changes: the inbox, and the Arr badges. Nothing else invalidated the badges before, so a
 *  title you had just sent sat with none until the next poll came round. */
export function invalidateAfterSend(queryClient: QueryClient) {
  void queryClient.invalidateQueries({ queryKey: queryKeys.requests });
  void queryClient.invalidateQueries({ queryKey: queryKeys.arrStatus });
}

export function useSendRequests() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, dryRun }: { ids: number[]; dryRun?: boolean }) =>
      api.sendRequests(ids, dryRun ?? false),
    onSuccess: () => invalidateAfterSend(queryClient),
  });
}

export function useAcquisitionClaims() {
  return useQuery({
    queryKey: queryKeys.acquisitionClaims,
    queryFn: () => api.listAcquisitionClaims(),
    staleTime: 15_000,
    retry: false,
  });
}

export function useReleaseAcquisitionClaim() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, reviewToken, expectedStatus }: { id: number; reviewToken: string; expectedStatus: "outcome_unknown" | "succeeded" }) =>
      api.releaseAcquisitionClaim(id, reviewToken, expectedStatus),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.acquisitionClaims });
      void queryClient.invalidateQueries({ queryKey: queryKeys.requests });
    },
  });
}

/**
 * An inbox action over any number of titles. The list is re-read however it ends: a long one goes in
 * chunks, so a later chunk can fail after earlier ones have applied.
 */
function useBulkRequestAction<K extends string>(
  send: (ids: number[]) => Promise<Record<K, number>>,
  countKey: K,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (ids: number[]) => inChunks(ids, send, countKey),
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.requests }),
  });
}

export function useRejectRequests() {
  return useBulkRequestAction((ids) => api.rejectRequests(ids), "rejected");
}

export function useDeleteRequests() {
  return useBulkRequestAction((ids) => api.deleteRequests(ids), "deleted");
}

export function useRestoreRequests() {
  return useBulkRequestAction((ids) => api.restoreRequests(ids), "restored");
}

export function useClearRequests() {
  return useBulkRequestAction((ids) => api.clearRequests(ids), "cleared");
}

/** Every id the given filters match, for "select every title". */
export function useRequestIds() {
  return useMutation({
    mutationFn: (params: Omit<RequestListParams, "limit" | "offset">) =>
      api.listRequestIds(params),
  });
}

export function useRequestAgain() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.requestAgain(id),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.requests }),
  });
}

/** The app's log file. `follow` polls so a live run narrates itself without the operator reloading;
 *  `keepPreviousData` stops the list blanking out on every poll or filter change. */
export function useLogs(
  level: string,
  q: string,
  limit: number,
  context: number,
  follow: boolean,
) {
  return useQuery({
    queryKey: queryKeys.logs(level, q, limit, context),
    queryFn: () => api.getLogs({ level, q, limit, context }),
    // Stop polling once it's failing: re-hitting a broken endpoint every 3s buys nothing and
    // buries the real error under a stream of identical ones. The error state offers Retry.
    refetchInterval: (query) => (follow && !query.state.error ? 3000 : false),
    placeholderData: keepPreviousData,
  });
}

/** How many audit events one "Load older" press fetches (the server's default page). */
const EVENT_PAGE = 200;

/**
 * One filtered view of the audit events, newest first, paged backwards by event id.
 *
 * A cursor, not an offset: events are appended while you read. A short page means there is nothing
 * older — the endpoint returns a plain array, so only the page length can say so.
 */
function useEventPages(queryKey: readonly string[], filter: { plexWrites?: boolean; errors?: boolean; includeCleared?: boolean }) {
  return useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam }) =>
      api.getEventLog({
        ...filter,
        beforeId: pageParam as number | undefined,
        limit: EVENT_PAGE,
      }),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (lastPage: AuditEvent[]) =>
      lastPage.length < EVENT_PAGE
        ? undefined
        : lastPage[lastPage.length - 1]?.id,
  });
}

/** Every write Shortlist made to Plex or plex.tv. */
export function usePlexChanges() {
  return useEventPages(queryKeys.plexChanges, { plexWrites: true });
}

/** The errors outside a run that no other alert covers: what the bell's error count counts. */
export function useServiceErrors(includeCleared = false) {
  return useEventPages(
    includeCleared ? [...queryKeys.serviceErrors, "with-cleared"] : queryKeys.serviceErrors,
    includeCleared ? { errors: true, includeCleared } : { errors: true },
  );
}

export function useClearedErrors() {
  return useQuery({ queryKey: queryKeys.clearedErrors, queryFn: api.getClearedErrors });
}

/** How one row has actually performed. Only fetched for a SAVED row — a row being created has no
 *  history, and asking for one would 404. */
export function useCollectionEffectiveness(id: number | null) {
  return useQuery({
    queryKey: queryKeys.collectionEffectiveness(id),
    queryFn: () => api.getCollectionEffectiveness(id as number),
    enabled: id !== null,
  });
}

/** What the library can be filtered by, for films, shows or both. */
export function useLibraryFilters(media: "movie" | "show" | null) {
  return useQuery({
    queryKey: queryKeys.libraryFilters(media),
    queryFn: () => api.getLibraryFilters(media),
    // Picking only films or shows keeps the menus filled while their own lists load.
    placeholderData: keepPreviousData,
  });
}

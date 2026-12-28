import type {
  AccountPrivacy,
  EffectivenessReport,
  PrivacyStatus,
  SeerrOptions,
  Settings,
  User,
  UserPickOutcome,
  UserRow,
  WatchedPage,
  WatchItem,
} from "@/lib/types";

/** One pick as a person's rows list it. */
export function userPick(rank: number, patch: Partial<UserRow["picks"][number]> = {}): UserRow["picks"][number] {
  return {
    rank,
    title: `Title ${rank}`,
    rating_key: 100 + rank,
    reason: "because",
    seed_title: "GoodFellas",
    sources: ["tmdb_similar"],
    affinity: 0.9,
    collection_slug: "picked",
    library: "",
    media_type: "movie",
    section_key: "",
    rating: null,
    year: null,
    ...patch,
  };
}

/** One of a person's rows as the server lists it: no overrides and no picks. */
export function userRow(patch: Partial<UserRow> = {}): UserRow {
  return {
    collection_id: 3,
    slug: "picked",
    name: "Picked for You",
    media: "both",
    library: "",
    section_key: "",
    size: 15,
    max_size: 40,
    recent_count: 10,
    favourite_count: 0,
    older_count: 0,
    is_default: true,
    muted: false,
    override: { row_size: null, recent_count: null, favourite_count: null, older_count: null },
    picks: [],
    ...patch,
  };
}

/** One account in the live privacy reading. */
export function accountPrivacy(patch: Partial<AccountPrivacy> = {}): AccountPrivacy {
  return {
    account_id: 0,
    user_id: 1,
    user: "sarah",
    slug: "sarah",
    display_name: "",
    user_type: "shared",
    state: "hiding",
    restriction_profile: "",
    manage_sharing: true,
    hides: [],
    should_hide: [],
    missing: [],
    other_conditions: [],
    ...patch,
  };
}

export function privacyReading(patch: Partial<PrivacyStatus> = {}): PrivacyStatus {
  return {
    accounts: [],
    enforcement: {
      measured: false,
      measured_at: null,
      run_id: null,
      not_enforced: {},
      unhideable: {},
      unhideable_measured: false,
      unhideable_measured_at: null,
      unhideable_run_id: null,
      unchecked: null,
    },
    error: null,
    read_at: "2026-12-01T00:00:00Z",
    rows_error: null,
    rows_on_plex: [],
    snapshots_kept: 0,
    summary: "",
    ...patch,
  };
}

/** What a person's page asks the server for, each answered with nothing to show. */
const EMPTY_ANSWERS = {
  getUserRows: (): UserRow[] => [],
  getPrivacyStatus: () => privacyReading(),
  // Only `first_pick` and the landing window are read here, so the rest of the report is left out.
  getReport: () =>
    ({ first_pick: null, overall: { landing: { rate: null, matured_days: 30 } } }) as unknown as EffectivenessReport,
  getSettings: (): Settings => ({}),
  getSeerrOptions: (): SeerrOptions => ({ users: [] }),
  getUsers: (): User[] => [],
  getUserHistory: (): WatchItem[] => [],
  getUserOutcomes: (): UserPickOutcome[] => [],
  getUserWatched: (): WatchedPage => ({
    items: [],
    total: 0,
    libraries: [],
    synced_titles: 0,
    rated_count: 0,
    ratings_trusted: false,
    dislike_threshold: null,
    last_full_sync_at: null,
  }),
};

/**
 * The `api` object for a test of a person's page. A test overrides the answers it is about; any call
 * with no answer here rejects, naming itself, so no component is handed a shape the server never sends.
 */
export function userDetailApi(overrides: Partial<typeof EMPTY_ANSWERS> = {}) {
  const answers: Record<string, () => unknown> = { ...EMPTY_ANSWERS, ...overrides };
  return new Proxy(
    {},
    {
      get: (_target, name) => {
        const answer = answers[String(name)];
        return answer
          ? () => Promise.resolve(answer())
          : () => Promise.reject(new Error(`unmocked api.${String(name)}`));
      },
    },
  );
}

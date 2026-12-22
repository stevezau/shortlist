# Shortlist: Architecture

Status: in production. Covers: stack, repo layout, DB schema, API surface, runtime, tests, CI/CD. Product
and UX are in [`shortlist-design.md`](shortlist-design.md). The tree is the source of truth where this map and
it disagree.

---

## 1. Stack decisions

The release chassis (CI shape, Dockerfile, PUID/PGID init, env-seed-to-settings migration, rules, the
review agent that became `safety-review`) came from `stevezau/media_preview_generator`. The app layer is different:

| Choice                        | Why                                                                                                      |
| ----------------------------- | -------------------------------------------------------------------------------------------------------- |
| FastAPI + React SPA + SSE     | Wizard-heavy, live-progress UX is SPA-shaped; typed OpenAPI for free; SSE is simpler than websockets     |
| SQLite (SQLAlchemy + Alembic) | State is relational (users, runs, picks, snapshots); settings live in a `settings` table, not a JSON file |
| Login with Plex (PIN)         | No local passwords; owner-only authorization (account id must match the server owner)                    |
| uvicorn                       | FastAPI-native, async                                                                                    |

Two things that were not carried over, so do not re-add them: per-PR preview images (`ci.yml` publishes on
`dev` pushes and `v*` tags only) and a review workflow (`safety-review` is an on-demand agent; dispatch
criteria are in `AGENTS.md`).

---

## 2. Repo layout

A map, not a contract. Read the tree when it matters.

```
shortlist/
├── .claude/                      # CLAUDE.md, rules/, agents/, hooks/, docs/ (AGENTS.md at the root)
├── .github/                      # workflows/ci.yml + dockerhub.yml, dependabot, issue/PR templates
├── shortlist/                    # Python package
│   ├── engine/                   # pure library: no FastAPI or DB imports; talks to clients only
│   │   ├── pipeline.py           # per-user stage orchestration (history, candidates, filter, rank, deliver, privacy)
│   │   ├── models.py · context.py # dataclasses (Seed, Candidate, Pick, RunReport...) and the run context
│   │   ├── history.py            # per-user watched set read from the PMS with each share's token; seeds
│   │   ├── watch_replica.py      # plan for making one account's watch state match another's (watching-account transfer)
│   │   ├── candidates.py         # TMDB similar/discover, Trakt and AI web-search pooling + seed tagging
│   │   ├── ranking.py · picker.py # scoring, and the picks with the plain-English reason written in code
│   │   ├── taste.py · web_guidance.py  # viewing history shaped for the AI pick prompt; owner-written AI web-search guidance
│   │   ├── rows.py · limits.py   # row kinds, per-row settings, library limits
│   │   ├── seasons.py · season_preset_films.py · show_seasons.py · themes.py · over_time.py
│   │   │                         # seasonal rows, AI-row themes, refresh share and repeat cooldown
│   │   ├── requests.py · requests_row.py · request_*.py  # Radarr/Sonarr/Seerr requests and "Your requests"
│   │   ├── watchlist_row.py  # "From your watchlist": each person's Seerr watchlist
│   │   ├── ledger_rows.py  # shared by the requests and watchlist rows: eligible titles -> picks
│   │   ├── curator/              # LLM providers behind a protocol: anthropic, openai, openai_compatible, google, null
│   │   ├── delivery.py           # collection upsert, custom sort, label, poster, visibility promote
│   │   ├── placeholders.py       # row-name placeholders ({user}, {top_seed}, {season}...)
│   │   ├── privacy.py            # filter parse/merge/serialize, snapshot, diff, throttled apply
│   │   ├── provider_calls.py     # optional per-request controls from callers that own paid-work authority
│   │   ├── eval/replay.py        # leave-one-out replay: would a config have surfaced a title later watched
│   │   └── clients/              # plex_pms, plextv, tmdb, tautulli, arr, seerr, trakt, mdblist, search, poster, http_retry
│   ├── server/                   # FastAPI adapter over the engine
│   │   ├── main.py               # app factory; serves web/dist; /api routers; health
│   │   ├── auth.py               # PIN flow, owner-only session, signed httpOnly cookie, API token
│   │   ├── db/                   # models.py, session, alembic/ (env.py, versions/, frozen_migrations.txt)
│   │   ├── api/                  # one router module per area (see section 4)
│   │   ├── assistant/ · assistant_auth/  # optional MCP assistant access: tools, owner-approved grants, OAuth, budgets
│   │   ├── catalogs/             # shared descriptive catalogs for REST and assistant
│   │   ├── scheduler.py          # APScheduler; DEFAULT_CRONS for the global jobs, per-row cron on `collections`
│   │   ├── services/             # run_service (engine adapter + SSE emit), jobs, watch_*, secrets, backup...
│   │   ├── settings_store.py     # typed settings table access; env-var seeding on first boot
│   │   └── safe_mode.py · net_guard.py · notifications.py · version_check.py · whats_new.py
│   └── logging_config.py         # loguru + Rich
├── web/                          # React + Vite + TypeScript + Tailwind + shadcn/ui
│   └── src/
│       ├── pages/                # one file per screen; setup/ is the 7-step wizard (steps 0-6, design doc section 3)
│       ├── components/           # shadcn + shared and per-screen components
│       ├── lib/                  # api.ts, api-schema.d.ts (generated from OpenAPI), sse.ts, row-kinds.ts...
│       └── test/                 # vitest + testing-library
├── tests/
│   ├── conftest.py               # mock_plex, mock_plextv, mock_tmdb, mock_curator: all external I/O is mocked
│   ├── unit/ · integration/ · e2e/
│   ├── fakes/                    # fake_plex.py (PMS + plex.tv stub), fake_arr.py
│   └── fixtures/                 # recorded PMS/plex.tv responses
├── scripts/                      # devrun.sh, ci_already_green.sh, check_*.py, replay_eval.py...
├── docs/                         # user docs and the GitHub Pages site
├── unraid-templates/ · ca_profile.xml · Dockerfile · docker-compose.example.yml · pyproject.toml
```

A row is one shape: one `collections` table and one `RowPolicy`, not a class hierarchy of row types. What a
row "is" (seasonal, watch-it-again, requests...) is worked out from its fields (`web/src/lib/row-kinds.ts` on
the UI side), so there is no stored kind to drift from the settings.

The contract: `shortlist/engine/` imports nothing from `shortlist/server/`. Engine functions take plain config
dataclasses and client instances and return report objects. The server is a thin adapter. Its APScheduler
fires the same engine run, so a scheduled build and a manual "Run now" run identical logic.

---

## 3. Data model (SQLAlchemy, SQLite at `/config/shortlist.db`)

```
Columns live in `shortlist/server/db/models.py` (the assistant tables in `shortlist/server/assistant*/`);
this block is the purpose of each table, with the few columns whose meaning is not obvious.

settings              key TEXT PK · value JSON · updated_at            (typed access via settings_store)
server                id · machine_id · name · url · token_enc · version · owner_account_id · plex_pass BOOL · capabilities JSON
users                 one row per Plex account: identity (plex_account_id, username, nickname, slug, user_type
                      shared|managed|owner), state (enabled, cold_start, departed_at, removed_at, manage_sharing),
                      restriction_profile, the row `label` ("shortlist_<slug>"), request tags, seerr_user_id, and
                      `prefs` JSON (row_name_tpl, excluded_genres, paused, history_depth, blocked_seeds)
collections           one row per Shortlist ROW (the table keeps its old name): slug, name, build(per_person|shared),
                      audience, enabled, its OWN cron `schedule` ("" = manual only; there is no global one),
                      size, media, library_keys, name_template, placement, poster, candidate sources, seed and
                      refresh settings, season settings, request settings (`req_*`), AI-row settings
                      (theme_id, ai_paused, ai_tokens, explore/over-time controls). See `Collection` in models.py.
theme_history         id · collection_id FK · user_id FK · theme_id FK(SET NULL) · theme_name · state(current|next|past)
                      · started_at · due_at   <- which theme a row showed a person and which is queued; drives
                        Up next, Recent themes and the no-repeat window. Written by the `themes.rotate` job.
themes · seasons      AI-row themes and seasonal-row definitions (presets and custom rules)
collection_audience   collection_id FK · user_id FK          (a `subset` row's members)
collection_user_overrides  collection_id FK · user_id FK · muted BOOL · row_size · recent_count/favourite_count/older_count (1..25)
poster_assets         key PK ("upload:<collection_id>" | "gen:<prompt_hash>") · image BLOB · content_type · updated_at
deliveries            collection_slug · user_slug · library_key  (composite PK) · rating_key · title · season · updated_at
                      · summary_written · title_sort_written  (what Shortlist last wrote; NULL = nothing; a cleared
                        field hands back only a value Plex still holds exactly as written)
                      <- the DELIVERY LEDGER: which Plex collection is which row, for whom, in which library.
                        Written per delivery, read by every on-demand reconcile. Keyed by SLUG, not FK, on
                        purpose: the row it describes is usually the one being deleted. It exists because a
                        title cannot answer that question: a `{top_seed}` row renders differently every run.
                        See jobs-and-runs-design.md section 13.
row_delivery_snapshots  confirmed row contents and audience as half-open intervals, independent of run retention
jobs                  id · kind · payload JSON · operation_id · effect_key · status(queued|running|done|failed)
                      · attempts · max_attempts · detail · error · result JSON · created_at · started_at · finished_at
                      <- the durable queue for maintenance that must not be lost. APScheduler is only the
                        trigger; this table is what survives a restart. See jobs-and-runs-design.md section 5.
                      The registered kinds are the `@handler` functions in `services/jobs.py`; `themes.rotate`
                        (schedule setting `themes.rotate_cron`, daily by default) moves each Explore person to
                        their next theme and writes the following one a day early; it changes nothing on Plex.
runs                  id · trigger(schedule|manual|wizard|resume|assistant|request_landed) · started_at(QUEUED at)
                      · began_at(engine start; NULL = never ran) · finished_at · status(queued|running|ok|error|aborted)
                      · dry_run BOOL · stats JSON
run_users             run_id FK · user_id FK · status · error · reason · duration_ms · llm_tokens · llm_tokens_by_step
                      · exa_searches (counts EVERY external web search, Exa or SearXNG; the name is historic)
                      · rows_considered JSON (per row: due|not_due|muted|not_in_audience|out_of_season) · cost JSON
                      · diff JSON (added/removed/kept) · breakdown JSON (per row+library: titles, ratingKey, picks)
                      · trace JSON (per-user pipeline trace: seeds, per-source queries/returns, web-search+RAG prompts; {} when none)
run_shared_rows       the same per-row result for a SHARED row (one set delivered to N people); cascades with its run
run_log_lines         a run's activity feed, kept (narration; `events` stays the audit trail)
picks                 id · run_id FK · user_id FK · tmdb_id · media_type · title · year · rating_key · rank · reason · recipe
                      · seed_tmdb_id · seed_title · lead_seed_tmdb_id · lead_seed_title · collection_slug · section_key
                      · library · sources · affinity · built_at · created_at · watched_at NULL <- backfilled nightly = hit-rate
                      · finished_at NULL · max_percent NULL   <- finished = the stricter count; percent is FILMS ONLY
watch_events          id · plex_account_id · rating_key · show_rating_key · media_type · viewed_at · source · history_key · created_at
                      <- the PMS play log (`/status/sessions/history/all`), completions only; 6-month ceiling
watch_sessions        id · plex_account_id · session_key · rating_key · show_rating_key · media_type
                      · started_at · last_seen_at · ended_at · max_offset_ms · duration_ms · end_reason
                      <- live playback off the PMS notification socket; the ONLY source that sees a partial watch
watched_titles · watch_sync_state · watch_state_snapshots
                      each person's watched set cached per library, the incremental sync cursor, and the
                      pre-transfer snapshots that make a watching-account transfer undoable
shared_row_watches    user_id FK · collection_slug · tmdb_id · media_type (composite PK) · title
                      · watched_at NULL · finished_at NULL · max_percent NULL
                      <- shared rows write no `picks`, so their credits land here; folded into the same
                        person-title outcome by `resolve_outcomes`. Survives retention, like `picks`.
request_candidates    the Radarr/Sonarr/Seerr approval inbox: one row per wanted title with demand, `wanters`,
                      `why` JSON and status(pending|sent|rejected); the rest is in models.py
restriction_snapshots id · user_id FK · taken_at · reason(initial|sync|uninstall_restore) · filters_before JSON · filters_after JSON
caches                kind(tmdb|trakt|library_index|assistant_connection) · key · value JSON · expires_at
events                id · ts · level · scope · message JSON   <- audit trail surfaced in UI
assistant_*           the optional MCP assistant: grants, local credentials, OAuth clients/codes/tokens/revoked
                      families, consent flows, budgets, changes, operations (+ keys), request dispatches, run calls
```

`run_users` and `picks` reference `users` with RESTRICT: run history is the only copy of what happened, so a
user with history cannot be hard-deleted.

Every schema change ships an Alembic migration (`shortlist/server/db/alembic/versions/`, numbered `NNNN_*.py`).
`scripts/check_migration_freeze.py` guards numbering against `frozen_migrations.txt`.

---

## 4. API surface (FastAPI, all under `/api`, OpenAPI auto-docs)

[docs/reference/api.md](../../docs/reference/api.md) is the authoritative list. It ships with the app and is
updated in the same PR as any endpoint change (`.claude/rules/docs.md`); `web/openapi.snapshot.json` is the
machine-readable one. This section is the shape only. Routers are registered in `shortlist/server/main.py`.

```
/auth/*        PIN -> token exchange, session, logout   (owner-only: account.id == server.owner_account_id)
/setup/*       capability probe + resumable wizard state
/users/*       roster, enable/pause/prefs, per-person row overrides (users.py, user_rows.py), sync from plex.tv + Tautulli
/collections/* the multi-row surface: CRUD, audience, placement, posters, rename (SSE), cleanup
/runs/*        list/detail/trace/cancel, POST to run (optionally scoped to users and/or rows)
/requests/*    the approval inbox: send to Radarr/Sonarr, reject, restore, holds
/settings/*    typed settings + per-service connection tests
/system/*      health · version · logs · libraries · backups · api-token · uninstall
               · jobs  <- the durable maintenance queue (GET history, POST to trigger the allow-listed kinds)
/events        SSE: run.user.stage, run.progress, run.finished, sync.progress, sync.finished, uninstall.progress
/picks, /report, /schedule, /seasons, /themes, /notifications, /privacy, /watching-account, /catalogs, /ai
               the read models and settings behind the other screens
/support/*     the issue helper (diagnostic bundle, redacted)
/assistant/*   optional MCP assistant access: grants, OAuth, consent (off unless SHORTLIST_MCP_URL is set)
```

Two rules that are not obvious from the routes:

- Mutations that change who can SEE what queue a job instead of writing Plex inline (`jobs-and-runs-design.md`
  section 12). A handler that returns 200 having only written the database is the bug class that doc exists to close.
- `POST /system/jobs` takes an allow-list, not the handler registry. `user.cleanup` deletes a person's rows and
  `user.restore` makes rows visible; neither may be reachable from a generic button.

Security: session cookie (signed, httpOnly, SameSite=Lax), CSRF header (`x-shortlist-csrf`) on mutations,
rate limits on the PIN endpoints and on bad API tokens, admin Plex token encrypted at rest (Fernet, key file
`/config/secret.key`, chmod 600), tokens never logged. Automation uses an owner-generated Bearer token
(`shl_` prefix, stored encrypted, managed at `/api/system/api-token`).

---

## 5. Runtime & packaging

- One container. uvicorn serves the API and the built SPA. APScheduler runs in-process. Scheduled and manual
  runs insert a `runs` row first, so a restart resumes cleanly (idempotent stages, per-user transactionality).
- `/config` holds the db, secret key, logs and posters. Env: `PORT`, `TZ`, `PUID`/`PGID`, `APP_BASE_PATH`
  (subpath support). Optional seed vars (`PLEX_URL`, `TAUTULLI_URL`, ...) migrate into settings on first boot,
  then are ignored.
- Images: GHCR primary plus a Docker Hub mirror. `latest` and `X.Y.Z` on a `v*` tag, `dev` on every `dev`
  push. Multi-arch amd64/arm64. HEALTHCHECK hits `/api/system/health`.

---

## 6. Testing strategy

| Layer         | Tooling                                                                                | Rules                                                                                                                                     |
| ------------- | -------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Engine unit   | pytest, xdist, coverage gate 80% (`fail_under`)                                        | All external I/O mocked via conftest fixtures; recorded real plex.tv/PMS XML+JSON as fixture files                                        |
| Privacy logic | dedicated suite                                                                        | Filter parse/merge round-trips property-tested (hypothesis); snapshot/restore invariants. The merge code is the highest-consequence code in the repo: test it like money |
| Server        | pytest + httpx                                                                         | API contract tests against the OpenAPI schema                                                                                             |
| Frontend      | vitest + testing-library                                                               | Wizard state machine fully unit-tested                                                                                                    |
| E2E           | Playwright vs the app in-process (uvicorn + built SPA) + `tests/fakes/fake_plex.py`    | Full wizard to first run to dashboard, no real Plex needed. The built Docker image is exercised by `docker-smoke` (section 7), not here  |
| Live smoke    | A dry-run Run now, then a view-check from a non-owner account (rows stay private)      | Against a real server before a release                                                                                                    |

`tests/fakes/fake_plex.py` (~1,800 lines) stubs the PMS endpoints Shortlist touches (`/identity`,
`/library/sections`, `/status/sessions/history/all`, `/hubs`, collection CRUD) and plex.tv (`/api/v2/pins`,
`/api/users`, `/api/v2/home/users/switch`). It makes onboarding and privacy sync testable in CI.

---

## 7. CI/CD

`.github/workflows/ci.yml` is the pipeline; `.github/workflows/dockerhub.yml` only syncs the Docker Hub
overview. The test jobs are `lint` (ruff, the migration-freeze check and the lockfile check), `docs` (the website
Jekyll build and link check), `test-python-shard` (a matrix) behind the `test-python` gate, `coverage`,
`test-web` (pnpm lint/vitest/build), and `e2e-shard` (a matrix, Playwright) behind the `e2e` gate. They all
run in parallel — `e2e` deliberately does NOT wait on `test-web`'s `web-dist`
artifact; it builds its own copy of the SPA so it can start at t=0 instead of queuing behind
`test-web`, trading one extra `vite build` for keeping that wait off the critical path.

`.github/workflows/dependabot-lock.yml` runs on Dependabot's pip branches, which bump `pyproject.toml` and leave
`requirements.lock` alone. It regenerates the lock, commits it to the branch and starts `ci.yml` on that commit.

`docker-smoke` is the only job that runs the actual IMAGE. Everything else tests the source — `e2e`
boots uvicorn in-process — so nothing else would notice the PUID/PGID drop failing, `web/dist`
landing where the app doesn't look, or a runtime package missing from the image. It builds
linux/amd64 with `load: true` (no push), boots the container, waits for the Dockerfile's own
HEALTHCHECK, then asserts `/` serves the SPA and that every provider SDK imports. Those last two
matter because `/api/system/health` is answered by Python and passes with no SPA in the image at
all, and because the providers are imported lazily — the container is healthy right up until
someone picks one, which is how `549631f` shipped.

`docker` (buildx, linux/amd64 + linux/arm64) waits on `lint`, `test-python`, `coverage`, `test-web`, `e2e` and
`docker-smoke`, and is the publish gate. On a `v*` tag the `release` job then creates the GitHub Release from
the matching `CHANGELOG.md` section, and fails the tag build when that section is missing.

The two image builds use **separate** `type=gha` cache scopes (`scope=smoke` / `scope=publish`), and
that is load-bearing rather than tidiness. Sharing the default key made the amd64-only smoke build
write `mode=max` over a cache holding both platforms, so every publish rebuilt arm64 from scratch
under QEMU — measured at 1m04s → 4m51s the day the smoke job landed. Note a scope change costs one
cold run before the saving shows up.

Every run starts with `already-green` (`scripts/ci_already_green.sh`, tested in
`tests/unit/test_ci_already_green.py`). On a push whose commit already has a passing push or `workflow_dispatch`
run, it answers green: the test jobs and `docker-smoke` skip, the `test-python`/`e2e` gates pass as "skipped while
green", and `docker` publishes. Any doubt (a `gh` error, a rate limit, output that is not a count) answers not green,
because a wrong "green" publishes an untested image. It filters the newest 100 runs itself: the API's
`head_sha`/`status` filters lagged 20+ minutes behind a finished run.

What runs, by event:

| Event                            | Jobs                                                | Publishes                         |
| -------------------------------- | --------------------------------------------------- | --------------------------------- |
| `workflow_dispatch` on a branch  | every test job, `docker-smoke`                      | nothing                           |
| push `dev`, commit already green | `already-green`, gates, `docker`                    | `:dev`                            |
| push `dev`, otherwise            | every test job, `docker-smoke`, `docker`            | `:dev`                            |
| pull request into `dev`          | every test job, `docker-smoke`, `ai-review (dev)`   | nothing                           |
| pull request into `master`       | `ai-review (master)` (nothing else runs)            | nothing                           |
| push tag `v*`                    | as a `dev` push, then `release`                     | `:latest` + `:<version>` + `:dev` |

A push to `master` runs nothing, and a `dev` → `master` PR runs only `ai-review (master)` (`ai-review.yml`): the PR
head is the `dev` tip, whose push run already carries `master`'s required checks.

`docker` is gated on `github.event_name == 'push' && (ref == refs/heads/dev || ref starts with
refs/tags/v)`. The ref half is load-bearing, not defensive: `master` is a push trigger so the stable
branch gets CI, but every tag rule in `metadata-action` is gated on dev-or-tag, so a master push
reaching `build-push-action` would arrive with `push: true` and an **empty tag list**.

Concurrency: pull requests supersede their own older runs; pushes key the group on the SHA so they
run in parallel. Only `docker` serialises, via its own job-level group — two overlapping builds can
interleave a partial manifest push.

Both branches are protected: force-pushes and deletions are blocked on each, and `master`
additionally requires `lint`/`test-python`/`test-web`/`e2e` on the PR head commit, and `ai-review (master)`
once a release PR has run it green; the first four come from the `dev` push run of that commit. `dev` moves
only by a pull request that passes the same four, and `ai-review (dev)` once the owner adds it after its first
green run, with no bypass actor.

Releases are cut by hand: promote `dev` → `master` via PR, then tag `vX.Y.Z` on `master`.

---

---

## 8. Plex safety rules

The rules are `.claude/rules/plex-safety.md`; the evidence behind each is `.claude/docs/plex-safety-evidence.md`.
Read them before touching privacy, share filters, collections or restrictions.

---

## 9. Execution phases

Done. v1 shipped; there is no open phase plan.

---

## 10. Decisions locked

Stack (FastAPI/React/SQLite/SSE), the engine/server import contract (section 2), the delivery ledger and job
queue (section 3), the plex-safety rules (section 8), and the fake_plex e2e investment (section 6).

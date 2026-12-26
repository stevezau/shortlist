# Architecture

Shortlist gives each person on a Plex server a private "Picked for You" row, built from that person's own watch
history. It ships as one Docker container: a FastAPI backend, a React single-page app and a SQLite database,
wrapped around a pure-Python engine. The engine does the recommending. The server schedules it, stores its
results and exposes a UI. This page is the ten-minute tour. For the user pitch see [README.md](README.md).

## The main parts and one nightly run

```
                     one Docker container
 +-----------------------------------------------------------+
 |  React SPA (web/)  <--HTTP + SSE-->  FastAPI (server/)    |
 |                                       |  APScheduler      |
 |                                       |  SQLite /config   |
 |                                       v                   |
 |                              engine (shortlist/engine/)   |
 +-----------------------------------------------------------+
        |              |               |              |
        v              v               v              v
       PMS           TMDB        LLM + web search   plex.tv
   (watch history,  (similar    (optional: finds   (share
    collections)     titles)     extra titles)      filters)

 One run, per person:
   1. history     read the watched set from the PMS with that person's share token
   2. candidates  similar titles from TMDB, plus optional AI web search; every title must
                  resolve on TMDB and exist in the library
   3. rank        score the candidates and write the "because you watched X" reason, in code
   4. deliver     write a per-person collection into Plex, not yet shown on Home
   5. privacy     merge "hide this person's row" into every other account's share filter
   6. promote     only now put the rows on the shared Home screen
```

## Code map

```
shortlist/engine/     pure library; takes config dataclasses and clients, returns report objects
shortlist/server/     FastAPI, SQLAlchemy and Alembic, APScheduler, SSE: the adapter over the engine
web/                  the app's screens: React, Vite, TypeScript, Tailwind, shadcn/ui; built into the image
tests/                unit, integration and e2e, with fakes for the outside world
scripts/              dev server, CI helpers, repo checks
docs/                 the public website and help pages, https://shortlistapp.dev; not in the image
.claude/ .agents/     the AI agent team, rules and skills (see the section on agents)
```

Engine, `shortlist/engine/`. The top level runs things; each folder is one area:

- `pipeline.py`: runs the stages above for each person and owns the write order.
- `run_inputs.py`: what a run reads before building anything: season, theme and request lists.
- `models.py`, `context.py`: the dataclasses (seeds, candidates, picks, run reports) and the run context.
- `rows/`: building one row.
  - `personal.py`: one person's rows, warm or cold, start to finish. `shared.py`: the rows built for everyone.
  - `settings.py`, `watched.py`: what a row's settings and a person's watches resolve to.
  - `seeds.py`: which watches seed a row in each library, shared with the person page's "this week's mix".
  - `pools.py`, `picking.py`, `order.py`: the candidate pool, the picks from it and their order.
  - `cadence.py`: when a row rebuilds and when it reuses what it holds.
  - `delivery.py`: writing and removing a row under the Plex write lock. `trace.py`, `demand.py`: what a run records
    about a row, and what it wants that no library holds.
  - `titles.py`, `placeholders.py`, `targets.py`, `posters.py`: what a row is called, which libraries it is built in,
    and its poster art.
  - `requested.py`, `watchlist.py`: the "Your requests" and "From your watchlist" rows. `ledger.py`: what they share,
    turning a person's eligible titles into one library's picks.
- `picking/`: `candidates.py` pools TMDB, Trakt and AI web-search titles and tags each with its seed. `ranking.py` and
  `picker.py` score them and make the pick with its plain-English reason. `limits.py`, `over_time.py`: length, year
  and rating limits, and cooldown.
- `plex/`: writing to Plex.
  - `delivery.py`: create or update the Plex collection, its sort order, label and poster.
  - `privacy.py`: parse, merge and apply share filters; snapshots and diffs.
  - `group_labels.py`: the group labels on private rows that keep share filters short.
  - `filter_flush.py`: makes the PMS apply the share-filter writes of a pass.
  - `indexes.py`: which title each library holds. `shelf_order.py`: placing promoted rows on the recommended shelf.
- `requests/`: `missing.py` asks Radarr, Sonarr or Seerr for titles no library holds; the rest decide which and how
  many.
- `themes/`: seasonal rows and AI themes.
- `watching/`: `history.py`, the watched set per person; `replica.py`, moving one account's watch state to another.
- `curator/`: LLM providers behind one interface (`anthropic.py`, `openai.py`, `openai_compatible.py`,
  `google.py`, `null.py`).
- `clients/`: thin wrappers for the PMS, plex.tv, TMDB, Tautulli, Radarr and Sonarr, Seerr, Trakt, MDBList and search.
  `plex_http.py`, `plex_shelf.py`: how PMS calls behave, and planning the recommended shelf.

Server, `shortlist/server/`:

- `main.py`: app factory; serves the built SPA from `web/dist` and registers the `/api` routers.
- `api/`: one router module per area (users, collections, runs, settings, setup and so on).
- `services/`: the logic behind the routes, in a folder per area: `rows/`, `themes/`, `runs/`, `people/`, `watching/`,
  `requests/`, `settings/` and `setup/`. `runs/service.py` adapts the engine and emits SSE events, and
  `runs/persistence.py` saves a run. What serves every area is at the top level: `jobs.py` is the durable job queue
  (`job_catalog.py` lists every kind), `convergence.py` the ordered job that carries each edit to Plex, and
  `write_audit.py` and `retention.py` record a run's writes and prune what has aged out.
- `db/`: `models.py`, the session factory and Alembic migrations in `db/alembic/versions/`.
- `scheduler.py`: APScheduler cron triggers (each job's built-in cron, plus a cron on each row).
- `schedule_defaults.py`: those built-in crons (`DEFAULT_CRONS`), importable without loading APScheduler.
- `settings_store.py`: typed access to the `settings` table.
- `auth.py`: Login with Plex (PIN), owner-only session, API token.
- `oidc.py`, `sso_store.py`, `api/sso.py`: single sign-on through an OpenID Connect provider.
- `safe_mode.py`: the `SHORTLIST_DRY_RUN` switch.
- `assistant/`, `assistant_auth/`: optional MCP assistant access, off unless `SHORTLIST_MCP_URL` is set. The core
  doesn't import `assistant/` (`shortlist/server/ruff.toml` bans it, with the hand-off points listed there).

Web app, `web/src/`:

- `pages/`: one file per screen, with the setup wizard in `pages/setup/`.
- `components/`: what the screens are made of, in a folder per area. `ui/` holds the shadcn/ui basics and `fields/`
  the inputs used on more than one screen.
- `lib/`: everything that isn't drawn: the API client (`api.ts`), server data (`queries.ts`), live updates (`sse.ts`),
  shared hooks (`hooks/`) and helpers per area. It never imports from `components/` or `pages/`.
- [DESIGN.md](DESIGN.md) records the colours, type, spacing and component rules.

Tests and scripts:

- `tests/unit/`, `tests/integration/`, `tests/e2e/`: pytest suites; e2e drives the browser with Playwright.
  `tests/unit/` has the same folders as `shortlist/`, plus `repo/` for the scripts, docs and workflows.
- `tests/fakes/fake_plex.py`: a stub PMS and plex.tv. `fake_arr.py` stubs Radarr and Sonarr.
- `tests/fixtures/`: recorded PMS and plex.tv responses.
- `scripts/devrun.sh`: a throwaway dev server in safe mode. `scripts/ci_already_green.sh`: the CI shortcut below.
  `scripts/check_*.py`: repo checks run in CI.

## Key design decisions

- **The engine never imports the server.** The engine takes plain config and client objects and returns reports.
  A scheduled run and a manual "Run now" go through the same engine call, so they cannot drift apart, and the
  engine can be tested and reused without a web app or a database.
- **Settings live in the database, not in env vars.** Env vars only seed the settings table on first boot.
  Everything is then editable in the UI and survives a container rebuild. Only infrastructure values (`PORT`, `TZ`,
  `PUID`, `PGID`, `APP_BASE_PATH`) stay live env vars.
- **Share filters are merged, never rebuilt.** Shortlist reads an account's current filter, adds its own
  exclusions and leaves the rest byte for byte as the owner wrote it. A rebuilt filter would erase
  parental controls. The order of writes is fixed too; see the privacy section.
- **Runs and jobs are separate.** A run is the nightly or manual build for people and rows, with its own page,
  live progress and cancel. A job is a queued piece of maintenance, such as hiding rows when someone is
  disabled, kept in a `jobs` table so a restart does not lose it. APScheduler only triggers; the table is what
  survives. A run and a writer job never write to Plex at the same time. The design is in
  [jobs-and-runs-design.md](.claude/docs/jobs-and-runs-design.md).
- **A delivery ledger records what was written.** The `deliveries` table remembers which Plex collection is
  which row, for whom, in which library. Titles cannot answer that, because a row named "Because you watched
  {top_seed}" renders differently every night. Cleanup and reconcile work from the ledger.
- **Dry run and safe mode.** Every write path takes `dry_run` and logs the diff it would have made. Setting
  `SHORTLIST_DRY_RUN` forces this for the whole app, which is how dev and test servers stay away from real Plex.
- **No AI key is required.** The AI only proposes titles, and each one must resolve on TMDB and exist in the
  library, so it cannot invent picks. Ranking and the reason for every pick are always code, with or without a
  provider. A provider only adds candidate titles and writes AI-row themes.
- **SQLite and one container.** A Plex server owner wants `docker run` and a `/config` volume. The data is small
  and relational, one process writes it, and SQLite needs no second service. Alembic migrations keep upgrades safe.

## How privacy works

Plex has no "private collection" setting. Shortlist builds privacy from three pieces that Plex does provide.

- **One collection per person per row.** Each collection carries a label, `shortlist_<person>`.
- **Share filters.** Every other account's share filter gets an exclusion that covers the row, so Plex refuses to
  show it to them. With group labels on (the default), most accounts hold a few group exclusions and the rest hold
  `label!=shortlist_<person>` for each person. See [Group labels](docs/reference/concepts.md#group-labels).
- **Write order.** A row reaches the shared Home screen last. Each run delivers rows unpromoted, merges every
  exclusion into the share filters, and only then promotes. A person's first row is excluded as soon as it
  is written, because an unpromoted collection still shows in a library's Collections tab.

The order is what protects people. After a run writes the filters it looks at the Home screen of one account of each
type and reports on the Privacy page if Plex isn't hiding the rows, but that check blocks nothing. Every restriction
change is snapshotted first, and uninstall removes only Shortlist's own entries from the current filter.

Plex can't hide rows from the server owner, so the owner sees everyone's rows in each library's Collections tab, and on
its Recommended shelf when that placement is on. Shortlist keeps other people's rows off the owner's Home. Only
labelled `shortlist_*` collections are ever changed. The exact rules are in
[.claude/rules/plex-safety.md](.claude/rules/plex-safety.md).

## Testing and CI

- **Unit and integration:** pytest with xdist and an 80 percent coverage gate. Outside services are mocked or
  replaced with recorded fixtures. The filter merge code has property tests (hypothesis), because it has the
  highest cost if wrong.
- **End to end:** Playwright against the app running in process with a built SPA and `fake_plex.py`. It walks the
  full wizard, a first run and the dashboard with no real Plex server.
- **Web:** vitest and testing-library, plus lint and a Vite build.
- **CI** (`.github/workflows/ci.yml`): `lint` (ruff, engine types, migration freeze, lockfile, prose, workflow
  checks), `docs` (the website build), sharded Python tests with a `coverage` job, `test-web`, sharded e2e, and
  `docker-smoke`, which boots the real image and checks that the SPA is served. The required check `test-python` also
  requires `coverage`; `e2e` also requires `docker-smoke` and, on a pull request, the website build. `docker`
  publishes a multi-arch image to GHCR and Docker Hub only after lint, the Python shards and coverage, web, e2e and
  docker-smoke pass. It does not wait for the website build.
- **Already-green reuse:** each run starts with `scripts/ci_already_green.sh`. If the pushed commit already has a
  passing run, the test jobs skip and the image publishes. Any doubt counts as not green, so a wrong answer
  cannot publish an untested image.
- **Branches:** `dev` is the working branch and publishes `:dev`. A release is a `dev` to `master` pull request
  and a `vX.Y.Z` tag, which publishes `:latest`. Nothing is published unless the tag matches `__version__` and
  `CHANGELOG.md` has notes for it.

## Where AI agents fit

The repo is built with a small team of Claude Code agents: a scout, planner, implementer, verifier and four reviewers
(code, safety, docs, architecture). A person approves each plan before code is written and reads and merges every pull
request. Agents never merge, push `dev` or `master`, or touch a real Plex server. They push a release tag only when
the owner asks. Rulesets reject pushes to `dev` and `master`, a pull request merges into `dev` only after CI's
`ai-review (dev)` ran the reviewers it needs, CI publishes an image only from the owner's push, and hooks enforce the
coding rules. The map is in [.claude/README.md](.claude/README.md); the rules agents follow are in
[AGENTS.md](AGENTS.md).

## Where to read next

- [README.md](README.md): what it does and how to run it.
- `shortlist/server/db/models.py`: the database schema, with what each table and column means.
- [.claude/docs/jobs-and-runs-design.md](.claude/docs/jobs-and-runs-design.md): runs, jobs, the delivery ledger
  and whether each change reaches Plex.
- [.claude/rules/plex-safety.md](.claude/rules/plex-safety.md): the privacy write rules.
- [docs/reference/api.md](docs/reference/api.md): the API reference.
- [CONTRIBUTING.md](CONTRIBUTING.md) and [AI_POLICY.md](AI_POLICY.md): how to contribute.

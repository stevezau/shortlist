# Architecture

Shortlist gives each person on a Plex server a private "Picked for You" row, built from that person's own watch
history. It ships as one Docker container: a FastAPI backend, a React single-page app and a SQLite database,
wrapped around a pure-Python engine. The engine does the recommending. The server schedules it, stores its
results and exposes a UI. To run it, see [README.md](README.md).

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
   2. candidates  similar titles from TMDB, plus optional Trakt and AI web search; every title must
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
web/                  React, Vite, TypeScript, Tailwind, shadcn/ui; built into the image
tests/                unit, integration and e2e, with fakes for the outside world
scripts/              dev server, CI helpers, repo checks
docs/                 the public website, https://shortlistapp.dev; not in the image
.claude/ .agents/     the AI agent team, rules and skills
```

In the engine, `pipeline.py` runs the stages above for each person and owns the write order. The folders are one
area each:

- `rows/`: building one row, personal or shared, including "Your requests" and "From your watchlist".
- `picking/`: the candidate pool, scoring, and the pick with its plain-English reason.
- `plex/`: collections, share filters, group labels and shelf order.
- `library/`: a searchable copy of the libraries (`library.db`), and which titles are alike, worked out on this server.
- `requests/`: asking Radarr, Sonarr or Seerr for titles no library holds.
- `themes/`, `watching/`: seasonal rows and AI themes; each person's watched set.
- `curator/`, `clients/`: AI providers behind one interface; wrappers for the PMS, plex.tv, TMDB and the rest.

In the server, `api/` holds the routers and `services/` the logic behind them. `services/runs/` adapts the engine
and saves each run. `services/jobs.py` is the durable job queue, and `services/convergence.py` is the ordered job
that carries each edit to Plex. `services/plans/` signs the owner in to an AI plan and, for every company but
OpenAI, downloads and runs that company's own program. `assistant/` and `assistant_auth/` are the optional MCP
assistant access, off until the owner turns it on or `SHORTLIST_MCP_URL` is set; a lint rule stops the core importing
`assistant/`.

In `web/src/`, `pages/` are the screens, `components/` what they are made of, and `lib/` everything that isn't drawn.
`lib/` never imports from the other two. The look is in [DESIGN.md](DESIGN.md).

## Key design decisions

- **The engine never imports the server.** The engine takes plain config and client objects and returns reports.
  A scheduled run and a manual "Run now" go through the same engine call, so they cannot drift apart, and the
  engine can be tested and reused without a web app or a database.
- **Settings live in the database.** A few env vars (the Plex, TMDB and Tautulli connection) seed it on first boot,
  so they are editable in the UI and survive a container rebuild. Others, such as `PORT`, `PUID` and
  `SHORTLIST_DRY_RUN`, are read on every start ([environment reference](docs/reference/environment.md)).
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
  library, so it cannot invent picks. Ranking and the reason for every pick are always code. A provider adds
  candidate titles, writes AI-row themes and draws AI posters.
- **SQLite and one container.** A Plex server owner wants `docker run` and a `/config` volume. The data is small
  and relational, one process writes it, and SQLite needs no second service. Alembic migrations keep upgrades safe.

## How privacy works

Plex has no "private collection" setting. Shortlist builds privacy from three pieces that Plex does provide.

- **One collection per person per row.** Each collection carries a label, `shortlist_<person>`.
- **Share filters.** Every other account's share filter gets an exclusion that covers the row, so Plex refuses to
  show it to them. With group labels on (the default), most accounts hold a few group exclusions and the rest hold
  `label!=shortlist_<person>` for each person. See [Group labels](docs/reference/concepts.md#group-labels).
- **Write order.** A row reaches the shared Home screen last. Each run delivers rows unpromoted, merges every
  exclusion into the share filters, and only then promotes. A new row is excluded before it is created, because an
  unpromoted collection still shows in a library's Collections tab. If plex.tv fails then, the run tries again as soon
  as the row's first library is written.

The order is what protects people. After a run writes the filters it looks at the Home screen of one account of each
type and reports on the Privacy page if Plex isn't hiding the rows, but that check blocks nothing. Every restriction
change is snapshotted first, and uninstall removes only Shortlist's own entries from the current filter.

Plex can't hide rows from the server owner, so the owner sees everyone's rows in each library's Collections tab, and on
its Recommended shelf when that placement is on. Shortlist keeps other people's rows off the owner's Home. Only
labelled `shortlist_*` collections are ever changed. The exact rules are in
[.claude/rules/plex-safety.md](.claude/rules/plex-safety.md).

## Testing and CI

- pytest (unit, integration, an 80 percent coverage gate) with outside services mocked or replayed from recorded
  fixtures. The share-filter merge code has property tests, because a mistake there costs the most.
- Playwright end to end against the app with a built SPA and `tests/fakes/fake_plex.py`, so the full wizard runs
  with no real Plex server.
- vitest, lint and a Vite build for the web app.
- CI (`.github/workflows/ci.yml`) publishes a multi-arch image to GHCR and Docker Hub only after those pass and the
  built image boots. If the same files already passed a run, it skips the tests and publishes
  (`scripts/ci_already_green.sh`); any doubt runs them.
- `dev` publishes `:dev`. A release is a `dev` to `master` pull request and a `vX.Y.Z` tag, which publishes
  `:latest`. The tag must match `__version__` and have notes in `CHANGELOG.md`.

## Where AI agents fit

Claude Code agents write and review the code. A person approves each plan and decides every merge. Agents never push
`dev` or `master`, or touch a real Plex server. The map is in [.claude/README.md](.claude/README.md).

## Where to read next

- `shortlist/server/db/models.py`: the database schema, with what each table and column means.
- [.claude/docs/jobs-and-runs-design.md](.claude/docs/jobs-and-runs-design.md): runs, jobs, the delivery ledger
  and whether each change reaches Plex.
- [.claude/rules/plex-safety.md](.claude/rules/plex-safety.md): the privacy write rules.
- [docs/reference/api.md](docs/reference/api.md): the API reference.
- [CONTRIBUTING.md](CONTRIBUTING.md) and [AI_POLICY.md](AI_POLICY.md): how to contribute.

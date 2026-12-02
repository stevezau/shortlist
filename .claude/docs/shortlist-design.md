# Shortlist: Product & Technical Design

Status: in production. Covers: product principles, wizard, UI, engine pipeline, privacy system, edge
cases. Where this doc and the code disagree, the code wins. Layout, schema and CI are in
[`shortlist-architecture.md`](shortlist-architecture.md).

---

## 1. Vision

A private, AI-curated "Picked for You" row for every person on a Plex server. Self-hosted, one Docker
container. The owner logs in with Plex, picks people, and every night each person's Home screen gets a row
built from their own watch history, visible only to them.

Per-user private collections became possible when Plex fixed label restrictions on Home/Recommended (PM-617,
v1.43.1) and on Related hubs (PM-5174, v1.43.2.10687, public 2026-05-19). Shortlist's floor is PMS 1.43.2.10687
(`MIN_PMS_VERSION` in `engine/clients/plex_pms.py`); older builds silently ignore the label exclusion.

Non-goals:

- Multi-server support (one PMS per instance).
- Jellyfin/Emby.
- Per-user "dismiss this" feedback (no Plex API for it; hit rate is the implicit signal).
- Hosted/SaaS anything. Self-hosted, MIT, bring-your-own API keys.

---

## 2. Product principles

1. **Ten minutes to magic.** `docker run`, Plex PIN login, wizard, first rows exist. Every wizard step must
   justify its existence; anything skippable is skipped by default.
2. **Trust is the product.** The app modifies other people's Plex views and share restrictions. Rows are hidden
   by leak-safe write ordering (a row is never promoted onto shared Home until the exclusions that hide it from
   others are merged). Every restriction write is snapshotted and reversible. Uninstall is a first-class
   feature that restores the server to its prior state.
3. **AI that can't hallucinate.** The LLM only finds titles, and every title it proposes must resolve on TMDB
   and exist in the library. Works with no LLM too (heuristic mode).
4. **Native to the homelab.** Single container, `/config` volume, dark UI, multi-arch image, env-var seeds,
   healthcheck, works behind a reverse proxy at a subpath.
5. **Explainable.** Every pick carries "Because you watched X." The dashboard shows why the app did everything it
   did (runs, diffs, restriction changes).

---

## 3. Onboarding wizard

Seven steps (0-6; `TOTAL_STEPS` in `web/src/lib/wizard.ts`, code in `web/src/pages/setup/`). Every step has a
"what and why" sentence, and state is persisted (`setup.step`, `setup.state`) so a refresh resumes mid-wizard.

### Step 0: Welcome

Animated mock of a Plex Home screen gaining a "Picked for You" row. One button: Connect Plex.

### Step 1: Connect Plex

- "Login with Plex" opens the plex.tv auth popup (`app.plex.tv/auth#?clientID=...&code=...`), which completes the
  `plex.tv/api/v2/pins` flow. Fallback for popup-blocked or headless browsers: show the 4-char code and
  "enter it at plex.tv/link". No password ever touches Shortlist. Signing in is this step, not a gate before it.
- The account's servers are listed from plex.tv resources; the owner picks one. Shortlist tests each advertised
  connection URI and shows what worked. The chosen URL is always editable (manual URL field and an "insecure
  (self-signed)" toggle), here and in Settings. Never trap the user behind auto-discovery.
- Capability probe (`services/setup_probe.py`): PMS version at least `MIN_PMS_VERSION`, Plex Pass active on the
  admin account (label restrictions need it), library sections found. Results render as a checklist with
  plain-English explanations, not error codes.

### Step 2: TMDB key (and optional Tautulli)

- A TMDB API key is required: candidates come from TMDB similar titles. Watch history needs no configuration;
  it is read from the PMS per user via the share token (engine step 1).
- Tautulli is optional and used only for the friendlier display names it knows people by. Without it Shortlist
  uses each account's Plex username.

### Step 3: Choose your curator (LLM)

- Provider cards (`web/src/lib/providers.ts`): Claude, OpenAI, Gemini, Local / OpenAI-compatible, None. Each has
  a key field (the local one a URL) and a Test button that makes one tiny call.
- Keys are bring-your-own, stored encrypted at rest, never logged, redacted in the UI after save. A local
  OpenAI-compatible endpoint needs no key. None needs nothing.
- None is heuristic mode: frequency across seeds x rating x recency ranking with templated reasons. The app is
  fully functional without an AI key.
- Each provider has a cheap default model (Anthropic: `claude-haiku-4-5`); the model is overridable.

### Step 4: Pick your users

- Table of all shared and managed users with avatars, a toggle per user and "select all".
- Per-user badges: history depth, a "little history" cold-start flag (fewer than `min_history` = 10 items), and
  a managed-user flag (label restrictions need the restriction profile to be None; shown with a docs link and
  never auto-changed, because that profile is parental controls).
- Admin caveat surfaced here, not buried: Plex cannot hide collections from the server owner, so the owner's own
  Home shows every user's row. Watch on a non-owner account.

### Per-user private rows

Every enabled user gets their own row, hidden from every other shared user. Privacy is made, not verified
afterwards (the app makes no "provably private" claim), by two mechanisms:

- **Per-account label exclusions.** Each user's row collection carries `shortlist_<userslug>`. For every other
  account, `label!=shortlist_<userslug>` is merged into their `filterMovies`/`filterTelevision` share filter
  (read-modify-write merge, section 6), so Plex refuses to show them that row.
- **Leak-safe write ordering.** A row is never promoted before the exclusion that hides it exists, and a
  person's first row is excluded as soon as it is written (an unpromoted row is still listed in the Collections
  tab; plex-safety rule 1). Every run: (a) sweeps rows Plex cannot hide, (b) delivers all rows unpromoted,
  (c) merges every account's `label!=` excludes, and only then (d) promotes rows onto shared Home.

The owner is a Plex limitation (see step 4). QA privacy from a non-owner account.

### Step 5: Make it yours

- Row name template: `Picked for You`-style static names, or dynamic ones like `Because you watched {top_seed}`,
  or custom text with an emoji picker. A live fake-Plex-row preview renders it.
- Row size, 5 to 40, default 15 (`ROW_SIZE_*` in `web/src/lib/constants.ts`, `MIN_ROW_SIZE`/`MAX_ROW_SIZE` in
  `engine/models.py`).
- Schedules are per row (a cron on each `collections` row, edited on the row), not a wizard setting. Posters and
  request automation are also configured outside the wizard.

### Step 6: First run

Fires the pipeline for all enabled users and streams per-user progress over SSE (history, candidates,
curating, collection, privacy sync, with counts at each stage). The success screen shows per-user results with
poster thumbnails and the run's privacy callout.

---

## 4. Main app UI

Eight sections in a left rail (`NAV_ITEMS` in `web/src/components/layout/app-shell.tsx`): Dashboard, Rows,
Users, Privacy, Runs, Requests, Activity, Settings. Dark theme default, responsive (phone-usable).

- **Hit rate** is the percent of recommended items the user actually watched while the row was still showing
  them. A title the row has since dropped is not credited: they cannot have started it from a shelf that no
  longer lists it. See `run_persistence.reconcile_watched`.
- **User detail:** current picks in ranked order with reasons and which seed produced each, the history sample
  used, per-user overrides, pause toggle, regenerate, and restriction status with snapshot history.
- **Runs:** table of runs, drill into a run for a per-user timeline with the diff, token usage and warnings.
  Errors are first-class rows with copy-for-GitHub-issue buttons.
- **Activity:** "what happened, when" never requires SSH. A live log viewer (SSE, level filter, search), the
  structured `events` audit feed (every Plex/plex.tv write with its diff, per user), the jobs queue, and
  rotating file logs under `/config/logs/` with a zip download. Every run links its slice of the log.
- **Settings:** connections (all re-testable in place, Plex URL editable), schedules, defaults, advanced
  (restriction sync mode, plex.tv throttle, log level) and a danger zone (pause all, full uninstall). Reference:
  `docs/reference/settings.md`.

### Full uninstall

One flow, with a preview. It deletes all Shortlist collections, strips `shortlist_*` labels, restores every
user's share filters from the original pre-Shortlist snapshot (merging around filters the owner changed since,
shown as a diff), then wipes local config. The real run requires typing `UNINSTALL`.

- **No single account can stop it** (issue #96). The restore resolves every snapshot against one plex.tv roster
  read and sorts each into restorable, departed or unreachable. An account plex.tv omits that our own records
  already mark gone is departed (nothing to do). One our records say is here is unreachable, reported as
  retryable because that is what a partial roster read looks like and uninstall is one-shot. Both are named in
  the report. It never refuses outright: an owner who wound down every share gets an empty roster, and refusing
  would be a dead end.
- **Phase order is teardown order:** rows are switched off first (local, cheap, so every later failure lands on
  a Shortlist that is off), then collections are deleted, and only then are share filters restored, so the
  curtain never comes down before what it was hiding. Whatever did change is audited before any failure reaches
  the operator (rule 10).

---

## 5. The engine (per-user pipeline)

Runs per enabled user inside one process. Users are independent (`try/except` per user) with shared caches.

```
0. LIBRARY INDEX (once/run)  plexapi -> {tmdb_id -> rating_key} per section; cached in SQLite,
                             keyed on a section signature (item count, last-updated,
                             Agregarr trailers: plex_pms.py:section_signature); 7-day TTL
                             (pipeline.py:INDEX_CACHE_TTL_S)
1. HISTORY                   ShareTokenWatchSource: read the PMS AS each user with the per-user server
                             token plex.tv mints for their share (owner -> admin token; managed w/o a
                             share -> switch+exchange). library/sections/{key}/all?unwatched=0 ->
                             their COMPLETE watched set incl. mark-as-watched (viewCount/viewedLeafCount),
                             one row per distinct title; recency-weighted seeds
2. CANDIDATES                TMDB /movie|tv/{id}/recommendations + /similar per seed -> pooled,
                             tagged with seed; cached (tmdb_id, endpoint) 7 days
3. FILTER                    intersect library index · unwatched by this user · minus user's excluded
                             genres/max rating · minus titles already in the row on a refresh night
                             (rows.py, anti-immediate-repeat; the old staleness_runs setting is retired)
4. PRE-RANK (heuristic)      score = (1+seed_frequency) x rating x seed_weight x affinity, then
                             x release-date weight (recency) -> top MAX_ROW_SIZE x 2 PER MEDIA TYPE,
                             round-robin so each source gets a fair share. The cut is twice the
                             largest legal row so a row at the ceiling still has spares to swap in
                             on a refresh (a flat 40 against a max row of 40 left none).
5. SELECT                    diversify_by_seed -> top K, spread across the tastes that seeded them;
                             reasons templated in code
6. DELIVER                   upsert collection (rename if template dynamic) · clear+add items ·
                             custom sort (best first: sortUpdate("custom") + moveItem; the WHOLE row is
                             ordered, since capping at the visible head left the tail alphabetical and
                             read as broken ranking) · label shortlist_<slug> · poster ·
                             collection mode = "hide" (modeUpdate: row shows on Home but the collection
                             stays out of library browsing, same trick Kometa uses; it stays in the
                             Collections tab, where only the share-filter excludes hide it, measured in
                             tests/fixtures/pms_collections_tab_filter_visibility.json) ·
                             promote via collection.visibility() -> ManagedHub.updateVisibility
                             (shared=True, recommended=True)
7. PRIVACY SYNC              merge-aware exclude-label sync (section 6), usually a no-op after day 1
8. RECORD                    picks, reasons, diffs, hit-rate attribution -> SQLite
```

Wanted-but-unowned titles (Radarr/Sonarr/Seerr) are a separate requests pass, not a pipeline stage: see
`engine/requests*.py`, the Requests screen and `docs/reference/settings.md`.

**Cold start:** users with fewer than `min_history` (10) items get a "Popular on this server" row (top-rated
unwatched titles in the library), or no row when the row's `cold_start` is `skip`. Personal mode resumes once
history crosses the threshold.

**LLM contract:** the LLM only finds titles (the `llm_web` candidate source); ranking and reasons are pure
Python. Inputs are titles, year and genres only (no PII). Every title it proposes must resolve on TMDB by
title and year or it is dropped. Temperature is low; about 40 users cost pennies a night on a cheap-tier model.

---

## 6. Privacy system

**Label scheme:** collections get `shortlist_<user-slug>` (or `shortlist__shared_<row-slug>` for a shared row)
plus a constant `shortlist` label, which Plex stores as `Shortlist`. Only the first does any hiding. Every
`label!=` exclude and every owner lookup keys off the `shortlist_` prefix WITH the underscore, which is what
makes the constant one invisible to them. It exists so a co-managing tool (Agregarr, Kometa) can be told to
leave our rows alone with one entry instead of one per person. Items get no labels: exclusions target the
collection label, which keeps user metadata clean.

**Restriction sync algorithm:**

```
for each enabled user U:
  desired_excludes = { shortlist_<slug(V)> for V in enabled_users if V != U }
  current = GET plex.tv/api/users -> parse U's filterMovies/filterTelevision
            (pipe-separated conditions; label!= is one comma-separated value)
  if first sync: snapshot current -> RestrictionSnapshot(U, before=current)
  merged = current AND label!= (existing enforced label!= values + desired_excludes)   # MERGE, never clobber
            # joined with `&`, never `|`: Plex reads `|` as OR (#116, see plex-safety rule 3)
  if merged == current: skip (steady-state nights are zero PUTs)
  PUT plex.tv/api/users/{U.id}?filterMovies=...&filterTelevision=...   # adaptive throttle, 429 backoff (rule 6)
  read back; assert; log diff
```

- Pre-existing owner-set filters (content ratings, other labels) are preserved.
- Snapshots make uninstall and rollback provable.
- Steady state is 0 plex.tv calls. Adding or removing a user touches every user's filter once (40 PUTs, about
  40s throttled).
- The owner is skipped (Plex cannot restrict the owner) and surfaced in the UI.

**No runtime verification:** the app does not read back or re-check hiding after a write (the automatic Privacy
Check was removed). Correctness rests entirely on the write ordering above.

---

## 7. Architecture

One container: Python 3.12 backend serving a static SPA, `/config` volume (SQLite DB, logs, posters).

| Layer       | Choice                                                         | Why                                                                |
| ----------- | -------------------------------------------------------------- | ------------------------------------------------------------------ |
| API/backend | FastAPI                                                        | Async; OpenAPI for free (public API = community integrations)      |
| Jobs        | APScheduler (in-process) + job rows in SQLite                  | One container, no broker; runs are resumable and idempotent        |
| DB          | SQLite + SQLAlchemy + Alembic                                  | Homelab-right; `/config/shortlist.db`                              |
| Frontend    | React + Vite + Tailwind                                        | SPA served by FastAPI; SSE for live run progress                   |
| Plex        | plexapi + a thin raw client for plex.tv                        | plexapi lacks pins, users, filters and home-user switch            |
| LLM         | provider protocol: finds titles (web-search source)            | Anthropic, OpenAI, Google, OpenAI-compatible (local) and Null      |

The engine/server split is contractual: the server is the only adapter over the engine (architecture doc
section 2). Schema: architecture doc section 3.

**App auth:** "Login with Plex" only, and only the server-owner account is authorized (account id must match the
linked server's owner). No local passwords. Session cookie, CSRF on mutations. Docs recommend not exposing
Shortlist publicly; subpath and reverse-proxy setups are documented.

**Secrets:** in SQLite, encrypted at rest (Fernet) with a key file, `/config/secret.key`. This is enough for the
homelab threat model.

---

## 8. Compatibility gates & edge cases

| Condition                               | Detection                     | Behavior                                                                                                                                                                                  |
| --------------------------------------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| PMS below `MIN_PMS_VERSION`             | `/identity` at step 1         | The capability probe reports the failed check with an explanation. A "Shared Mode" fallback was designed but is not built.                                                                |
| No Plex Pass on admin                   | plex.tv subscription probe    | Probe reports it (restrictions are a Pass feature)                                                                                                                                        |
| Managed user w/ restriction profile set | plex.tv users probe           | Badge and docs; never auto-modified (it's parental controls)                                                                                                                              |
| Owner/admin account                     | always                        | Excluded from restrictions (Plex limit); banner and "use a viewing account" tip                                                                                                           |
| Thin history (<10)                      | step 4 and nightly            | Cold-start row (section 5), auto-upgrade                                                                                                                                                  |
| User removed from server                | nightly diff                  | Their collection deleted, their label dropped from everyone's excludes, snapshot kept                                                                                                     |
| plex.tv 429s                            | response codes                | Adaptive throttle with backoff (plex-safety rule 6) and resume; runs never half-apply (per-user transaction)                                                                              |
| TMDB down / LLM down                    | health probes per run         | Degrade gracefully: reuse last candidates or heuristic mode; warn, never fail the whole run                                                                                               |
| Very large libraries                    | index once/run + SQLite cache | O(library) once, O(user-history) per user; 10k-item library takes seconds                                                                                                                 |
| Many collections on the owner's Home    | none                          | Only the owner sees all (verified). Collection mode "hide" keeps them out of library browse; only the `label!=` excludes keep other accounts off them in the Collections tab (measured; the owner has no share, so sees every row there, docs/faq.md). No evidence of Home-render degradation. |
| Row POSITION on a user's Home           | none                          | Not server-controllable per user: promoted rows land in Plex's hub order, and each user can reorder in their own client ("Manage Home Screen")                                            |

---

## 9. What is verified

Don't re-litigate: the fix timeline and versions (PM-617, PM-5174); exclude-labels are the correct mechanism
(allow-labels whitelist the library); plexapi `updateVisibility` exists; the restriction PUT pattern works in
the field; Plex history API works per invited user with the owner token; label restrictions need Plex Pass; the
managed-user profile constraint. A promoted, labeled collection is invisible on Home/Recommended/Related for an
excluded invited user and visible for others (checked on a real 1.43.3 server). Plex re-breaking label
restrictions in an update is the standing risk: the setup-time PMS-version gate is the only defence, and there
is no automated re-check.

---

## 10. Execution plan

Done. v1 shipped; there is no open phase plan.

---

## 11. Open decisions

None. The name is Shortlist.

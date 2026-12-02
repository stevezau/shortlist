# Rows described in your own words (discussion #138)

Status: shipped in v1.10.0 (migrations 0098-0100). Covers: AI instructions on any row (part A), per-row limits,
the AI row (a theme written once from a brief), Explore mode and over-time controls (part B). Owner text may use
`{count}`, `{year}` and `{last_year}`. With no AI provider (or a provider that can't search the web itself on the
native backend) the instructions show as having no effect. Every number below was measured on the maintainer's
server (read-only: 10,033 films, 45 people with 20+ watched films).

## The ask

A user wanted to describe a row in plain language ("15 psychological thrillers with surprising endings, in my
library, unwatched, under two hours"), refine it, and let one permanent row refresh on its own interval, keeping
its theme or exploring new ones. Controls asked for: rotation interval, how much changes, no repeats for a period,
less overlap with chosen rows, a preview with reasons, privacy and parental controls kept, AI optional and
metered. Also floated: ChatGPT or MCP as the authoring surface, and placeholders for titles not on the server.

The owner's direction: rows can override the AI prompts (A), AND there is a fully customisable AI row (B). The
user draws the line himself: the AI suggests "while Shortlist handles matching, filtering and delivery to Plex".
The owner owns the instruction and the behaviour; Shortlist keeps the plumbing (output format, library matching,
privacy).

Per-row curation prompts did exist in July 2026 and were removed in `ebd14ce6` (migration 0036) for cost and
determinism: AI now only proposes titles (`llm_web`); ranking and reasons are code (`curator/base.py`). Do not
re-propose per-run LLM curation. Its pool (the person's similar-titles pool) holds almost none of a theme's films
(#124: median 6 Christmas films), and it costs per person per refresh.

## Building blocks it reuses

| Need | Mechanism |
| --- | --- |
| A row filled from a theme, not from watches | Custom seasons ([issue-137](issue-137-custom-seasons.md)): tags, genre, left-out genres, Plex collections, hand picks, library-only. A theme is a season without a date. |
| Per-person ranking inside a theme | The `season` source's affinity `genre_coherence(person's top-3 genres, title)`, pool limited to members. |
| Theme switch keeps the Plex row | Recipe change forces a full rebuild; `{theme}` renames via `rename_or_keep`; the ratingKey survives (second library gets a new one, as #124's known limit). |
| Own interval | Per-row cron `schedule` + per-row `refresh_days` (server default 8). |
| Hard filters | Watched, unstarted, excluded genres, media, libraries, visibility (`RowPolicy.visible` -> `visible_to`, the person's own token). |
| AI usage | Providers anthropic / openai / openai_compatible (Ollama, local) / google / none. Token accounting per run, person, row, step. No budgets. |
| Preview | `POST /api/runs {dry_run, user_ids, collection_ids}` runs the real engine for one person and row without writing; dry-run picks are not persisted. |

## Measurements that shape the design

Can a brief compile to TMDB tags/genres that fill a row?

| Theme (films, this library) | TMDB | In library | Unwatched per person (median / min) |
| --- | --- | --- | --- |
| psychological-thriller OR twist-ending tags, <=120 min | 1,240 | 78 | 76 / 67 |
| twist-ending tag AND Thriller genre, <=120 min | 69 | 7 | 7 / 6 |
| "lesser-known" sci-fi (50-1,500 votes, >=6.5) | 805 | 144 | 143 / 125 |
| dark-comedy tag | 2,003 | 184 | 179 / 152 |
| heist OR whodunit tags | 569 | 77 | 75 / 64 |

Tags fill rows but miss the heart of a fuzzy brief. An AI naming films from its own knowledge (52 titles for
"psychological thrillers with surprising endings"): 52 found on TMDB, 47 in this library, 36 in library and <=120
min, and **24 of those missing from the tag pool** (The Usual Suspects, The Others, Oldboy...). 11 of the named
films broke "under two hours".

What this settles:

1. **AI recall is the point of the feature.** Tags alone lose two thirds of the films a person means. Tags stay as
   a second source and the no-AI fallback.
2. **Hard rules are enforced in code.** The namer broke "under two hours" 11 times out of 47 while knowing the
   rule. Runtime, year, rating and votes come from TMDB, not from the AI.
3. **Watched history barely thins a theme** (78 -> 76). Per-person difference comes from ranking (#124: genre fit
   cut overlap from 48% to 13%).
4. **Tag noise is real** (dark comedy includes Life Is Beautiful; the vote band pulls in TV specials), so a
   minimum vote floor matters.
5. 47/52 reflects a 10k-film library. A small library or small local model names fewer hits, so the preview shows
   the count.

## Approach: brief -> stored theme; code fills every run

AI runs only when the owner saves or refines a brief, and when an exploring row moves to its next theme. It
returns a name, hard rules, TMDB tags/genres and ~60 named titles. The server checks every one against TMDB and the
library and stores the result as a theme. Each run fills the row like a custom season: in-library members,
unwatched, visible to that person, ranked by that person's taste. Zero AI calls per night. AI proposes, code
ranks and explains.

Rejected: the brief as a per-run AI source like `llm_web`. It would call the AI for every person on every run
whatever the cadence (45 people nightly here), and the row would drift between runs.

## Part A: AI instructions on any row

- The only AI prompt is AI web search's, in three shapes, one per backend (`curator/base.py`: `_WEB_SYSTEM`
  native, `_WEB_RAG_SYSTEM` SearXNG, `_WEB_PICK_SYSTEM` Exa final picks). Each splits into **guidance**
  (editable: what to favour, e.g. "strongly prefer titles released in {last_year} or {year}") and **mechanics**
  (locked: the year, "search before answering", exact title + year, released only, reply format). Without the
  year, two models returned nothing from 2024 or later (comments in `base.py`).
- A server-wide default (Settings, Defaults, Title sources, Web search) and a per-row choice: Use the default /
  Add to the default / Write your own. Placeholders `{recent_watches}`, `{top_genres}`, `{count}`, `{year}`,
  `{last_year}`. The editor shows "exactly what's sent". The field shows only while Web search is on.
- The instruction text goes into `pool_key` and the recipe, so a change rebuilds that row and two rows with
  different instructions never share a pool.
- Limits the editor states: other sources on the row don't read it; with Exa, per-seed searches are cached
  server-wide, so instructions steer only the final pick; AI web search runs every run for every person
  (measured on production: ~360k tokens a night for 46 people, Claude Haiku 4.5 + Exa, median ~7,800 a person).
- `collections.prompt` holds a row's AI instructions. (The old `collection_user_overrides.prompt` column was
  dropped in 0111.)

## Design

### The theme (`themes` table, `Theme` model)

A theme is a custom season without a date, plus hard rules and the brief it came from: `slug`, `name`, `emoji`,
`brief`, `origin` (`ai` | `manual` | `assistant`), `media`, `tags`, `genres`, `excluded_genres`, `collections`,
`picks` (each with `origin: ai|owner`), `rules` (`max_runtime`, `min_year`, `max_year`, `min_rating`,
`min_votes`), `content_hash`, `ai_tokens`, `stats`, `topped_up_at`.

- The membership half of `seasons.Season` and `load_titles` is shared by seasons and themes. `rules` apply to
  loaded members once per run (runtime from `TmdbClient.details`, cached 7 days; year/rating/votes are in
  discover results). Not person-specific, so one pass per theme per run.
- A `theme` source and theme filter mirror `season`; `pool_key` gains the theme; the recipe gains
  `theme=<slug>#<content_hash>`, so editing or switching a theme fully rebuilds the row.
- `{theme}` / `{theme_emoji}` placeholders are treated like `{season}` (title needs a run to render).
- Pick reasons: "Fits *Movie Night*, in genres you watch" (seedless), or with a seed match "like Memento, which you
  watched".

### Writing a theme from a brief (`server/services/theme_author.py`)

One `curator.complete` call with a JSON-only prompt. The AI gets the brief, the media type and, when refining, the
current theme. A theme for one person also gets that person's taste summary (`taste_summary` in
`curator/base.py`), so "within my preferences" is honoured. A shared theme gets no watch history. Names are never
sent. It returns name, emoji, rules, TMDB tag names, genre names, and up to ~60 `{title, year}`.

The server resolves tag names (`search_keywords`), genre names, and titles (`/search/movie|tv` + year -> best
match), drops what does not resolve, applies rules, and intersects with the library. One extra AI call per theme,
ever, extends the list (`topped_up_at`, `theme_rotation.top_up_themes`). Refining is the same call with the
current theme attached; the editor shows the diff (rules, +/- titles, new count) before saving. No chat log is
kept. With no AI provider the editor builds a theme by hand.

### The row

- **Entry:** the "Describe a row" template (kind `ai`), and row type "AI row" in the editor (`web/src/lib/row-kind-meta.ts`; template in `shortlist/server/catalogs/templates.py`). Fields on
  `Collection`: `theme_id`, `theme_mode` (`fixed` | `explore`), `explore_brief`, `theme_days`, `ai_paused`
  ("Pause AI for this row"), `ai_tokens`. Deleting a theme unlinks its rows, never deletes them.
- **Fixed:** the theme stays; the existing cadence refreshes picks inside it.
- **Explore:** every `theme_days` (default 7) the `themes.rotate` job writes the next theme from `explore_brief`,
  giving the AI the last N theme names to avoid (`theme_history`, states current/next/past). The next theme is
  written a day early (`theme_rotation.py:NEXT_LEAD_DAYS`) and shown as "Up next", where the owner can regenerate or edit it. A failed write keeps
  the current theme and logs an event; the row is never emptied for want of a theme. Each person gets their own
  theme from their taste: one AI call per person per interval. Explore is per person, never shared.
- New themed rows start disabled until the owner switches them on.

### The controls (every default is today's behaviour)

| Ask | Design |
| --- | --- |
| Rotation interval | Explore: `theme_days`. Fixed: `refresh_days` + `schedule`. |
| How much changes | Per-row `refresh_share` replaces the fixed third (`_KEEP_FRACTION`). Default: keep two-thirds. |
| No repeats for a period | Per-row `repeat_cooldown_days`: drop titles this person was shown in this row within N days, read from `picks` (dry runs excluded). Default off. |
| Less overlap with chosen rows | Per-row `avoid_rows` (collection slugs): drop titles currently in those rows for the same person. Opt-in; overlap stays accepted elsewhere (owner decision). |
| Preview with reasons | `POST /api/themes/preview`: rules, counts (named, resolved, in library, after rules, unwatched median), sample with origin badges. "Try it for <person>" is the existing scoped dry run. |
| Privacy, restrictions | Unchanged path: watched filter, excluded genres, `RowPolicy.visible` with the person's token, leak-safe delivery. |
| AI optional, metered | AI only on save/refine/next-theme. Tokens recorded on the theme and on the event. |

`refresh_share`, `repeat_cooldown_days` and `avoid_rows` are implemented generically in the engine but exposed
only on themed rows.

### Plex safety

- Rule 1: an ordinary row; delivered unpromoted, excludes merged, then promoted. A theme switch is a rename +
  rebuild, the season-switch path.
- Rule 4: no delete path added. Theme names go through the duplicate-title check (#137 decision 17), because
  collection titles are global tags (a rename onto an existing title 409s).

## Non-goals

- **MCP / ChatGPT authoring.** ChatGPT only reaches MCP servers at a public HTTPS URL, which means exposing a
  self-hosted Shortlist to the internet, and an unscoped owner API token. "Use ChatGPT" means an OpenAI API key,
  which is supported. (MCP assistant access now exists, off unless `SHORTLIST_MCP_URL` is set.)
- **Placeholders for titles not on the server.** v1 is library-only; the preview counts AI-named titles that are
  missing, and nothing is requested.

## Owner decisions

1. Row instructions: Use the default / Add to the default / Write your own guidance; Shortlist locks the year,
   "search before answering", exact title + year, released-only and the reply format.
2. Default and per row only; no per-person instructions.
3. AI row: the AI builds the list once per theme; Shortlist picks per person every run, with no AI.
4. Explore's "Whose taste" is each person's own.
5. Length, year and rating limits go on every row, under What goes in.
6. Reasons: the AI writes one line per title when building the list; Shortlist adds the personal hook.
7. Usage is shown per row and per step, plus "Pause AI for this row"; no token cap.
8. Names: "AI row"; template "Describe a row".

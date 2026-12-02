# Custom seasons for Seasonal rows (issue #137)

Status: shipped in v1.10.0. Covers: owner-defined seasons, date rules, library-only membership sources. It extends
[discussion-124-seasonal-rows.md](discussion-124-seasonal-rows.md), and every decision there holds unless this
file says otherwise.

## The ask

Where do the seasonal lists come from, and could owners add holidays such as St Patrick's, Thanksgiving, 4th of
July, New Year, Mother's Day and Father's Day?

## Measurements that shaped the design (a large production server, read-only)

| Question | Answer |
| --- | --- |
| How many library films does each holiday's own TMDB tag give? (10,030 films) | New Year's 31, Thanksgiving 15, 4th of July 8, Hanukkah 6, Easter 5, St Patrick's 2, Mother's Day 2, Diwali 0, Lunar New Year 0. Father's Day's tag (195439) holds 3 films on TMDB, none in this library. |
| Do broader tags fix it? | They fill the count with the wrong films. Mother's Day plus "mother-daughter relationship" etc. gives 235, but TMDB's top films there are Forrest Gump, Joker, The Shining and Black Swan. Father tags give 270 (Interstellar, Endgame). Irish tags give a usable 58 for St Patrick's (In Bruges, Banshees, Brooklyn). |
| Can a season read an owner's Plex collection? | Yes. 150 movie collections (43 smart). Members of smart and regular collections read in 0.05-1.4s (46-1,187 films), and every one carried a TMDB guid. |
| Can the editor search the library by title? | `section.search(title=..., maxresults=20)` takes 0.06s, and every result carried a TMDB guid. |
| Can the API count "in your libraries" without a run? | The engine's cached index (`index3:{section}:{signature}`) missed on every section because the library had changed since the last run. A full scan of 10,030 films takes 7.5s. |
| How does Kometa do it? | Hand-curated IMDb/MDBList lists, 19 holidays, fixed US date ranges. Its holiday template sets `delete_not_scheduled: true`, so a Kometa seasonal collection **does not exist** outside its window and is recreated, with a new ratingKey, each year. |

## Decisions

1. **Everything happens inside the Seasonal row editor.** There is no Seasons page. A season created there is
   saved server-wide, so any Seasonal row can tick it (owner's choice).
2. **Built-ins stay in code and are not editable.** Valentine's, Halloween and Christmas keep their definitions,
   row-level timing and recipes, so no existing row rebuilt when this shipped. Custom seasons live in the
   `seasons` table (`SeasonDef`, migration 0095).
3. **A season's films are the union of five sources, and only films in the owner's libraries are used.** The
   sources are TMDB tags, one optional TMDB genre (at the existing `DISCOVER_MIN_VOTES` floor), Plex collections,
   and films the owner picks by hand. Genres to leave out apply to tag and collection films, never to a film the
   owner picked by hand.
4. **Plex labels are not a source.** A Plex smart collection filtered on a label does the same job and takes
   seconds to make in Plex. One label on a large server matches 10,028 items, which takes 8.8s to read.
5. **Collections are referenced by section and title, never by ratingKey.** Kometa deletes a seasonal collection
   out of season and recreates it with a new ratingKey. A collection missing on a given night adds nothing that
   night and is logged. The editor says so.
6. **Shortlist only reads collections.** A foreign collection's items, title, labels and artwork are never
   written (plex-safety rule 4). The only access is `section.collections()` plus `collection.items()`.
7. **Four date rules** (`seasons.DateRule`): a fixed day (17 March), the nth or last weekday of a month (4th
   Thursday of November), N days from Western Easter (Mothering Sunday is -21, max +-63), or a whole calendar
   month (anchored on its last day, so an upcoming day event can interrupt it). Lunar and Hebrew calendars
   (Lunar New Year, Diwali, Hanukkah) are out: TMDB tags 0-6 such films here anyway. 29 February is refused.
8. **Custom seasons carry their own timing; built-ins keep the row's.** This revises #124 decision 8 for custom
   seasons only. Short holidays sit close together, and a 30-day lead would show "St Patrick's picks" from Feb 15.
   The row's control is labelled "Built-in seasons show from...".
9. **Ready-made seasons are presets that open the editor pre-filled.** Clicking Add never creates a season blind.
   Presets are defined in code (`seasons.PRESETS`). A preset already added is hidden, tracked by
   `seasons.preset`.
10. **The editor tells the truth about how many films there are, relative to the row it was opened from.** Fewer
    films than the row's size: "too few to fill this row". In a per-person row, fewer than 100: "people's rows
    will be much alike, works best in a shared row" (a heuristic: #124 judged 63 too few to make rows differ).
    Otherwise: enough. Saving is never blocked on count. Saving IS blocked when the season has no source at all.
11. **Editing a source rebuilds the row.** The recipe gains `season=<slug>@<anchor>#<content hash>` for custom
    seasons only (built-ins keep #124's recipe). A name or emoji change only renames the row.
12. **Deleting a season unticks it in every row, in one transaction.** It is refused, naming the rows, when any
    row has it as its only season. The editor lists "Also used by..." whenever another row uses the season.
13. **Names are unique across the catalogue (case-insensitive), built-ins included.** Row titles render
    `{season}`, so two seasons sharing a name would collide.
14. **Slugs are made from the name at creation and never change.** Rows store slugs, and the recipe carries the
    slug.
15. **A season that finds nothing keeps last season's collection hidden.** A library where a seasonal row builds
    nothing for tonight's season keeps the collection it last built, with that season's title and films.
    Promotion never shows a seasonal row's collection unless it was last BUILT for tonight's showing of the
    season (`slug@anchor` recorded per library in `deliveries.season`, migration 0096, else read from a
    per-person row's stored picks' recipe). It counts as tonight's only when the slug matches AND the recorded
    day is no further from tonight's day, either side, than tonight's window is wide (lead + after;
    `RowSeason.holds`). Why both sides: a slug-and-year comparison let a same-year earlier day through (Diwali
    moved from March to November), and a one-sided window check hid a row moved one day earlier. Another year's
    showing, or a season deleted and made again under its slug for a day further off, is also a mismatch. Any
    season edit that moves the day or window of a shown season queues a visibility pass, which judges the
    ledger's own record. A mismatch is treated as dormant: hidden, placement off. Nothing is deleted. A
    collection with neither record is promoted as before, so no row lost its place the night this shipped.
16. **The editor counts for its row.** `POST /api/seasons/preview` takes the row's `media` and `library_keys`,
    and the editor says "films", "shows" or "titles" to match. It returns films and shows separately (null for a
    type the row has no library of), and a row of both is "too few" when either half is, since each library is
    filled from its own type.
17. **A season's name cannot give two rows one title.** `POST`/`PUT` render every `{season}` row's template with
    the proposed name and emoji and run the row editor's duplicate-title check; a row PATCH that ticks a season
    checks the title it gives the row in that season.

## Engine

- `Season` (`engine/seasons.py`) carries `rule: DateRule`, optional own `lead_days`/`after_days`, `collections`
  (section key + title), `picks`, `builtin` and `content_hash` (`season_content_hash`).
- **Catalogue.** Every function that reads seasons takes a `catalogue: Mapping[str, Season]`, a required argument
  with no default, because a silent default would ignore custom seasons and hide rows. `BUILTIN_SEASONS` stays in
  code. The server builds built-ins + DB once per request, job, or run
  (`server/services/season_catalogue.py`), and the engine receives it as `EngineConfig.seasons`.
- `_windows` uses `season.rule.anchor(y)` and the season's own lead/after, falling back to the row's.
- **`load_titles(tmdb, plex, season, library_index)`:**
  - TMDB queries are as in #124.
  - **Collection members:** `PlexClient.collection_members(section_key, title)` returns the titles, or `None` when
    the collection is absent.
  - **Bare ids** (picks, collection members) not already covered by a TMDB result get `TmdbClient.details`
    (cached 7 days), adapted to exactly the keys the pool reads.
  - **Limits:** at most 1,000 Plex-sourced titles per season (`MAX_PLEX_SOURCED`), details fetched by 4 workers.
  - **Errors:** a 404 on details skips that title. Any other TMDB or Plex failure fails the season, and its rows
    keep what they have, as in #124.
- `discover_all(..., workers=1)`: pages after page 1 may be fetched concurrently. Only the API passes
  `workers > 1`.
- `TmdbClient.search_keywords(q)` calls `/search/keyword`. Each result's TMDB film count comes from page 1 of
  discover, fetched concurrently and cached.
- `PlexClient.list_collections()`, `collection_members()` and `search_titles()` are read-only.

## Server

- **API**, an owner-only router at `/api/seasons` (`server/api/seasons.py`), which replaced
  `GET /api/collections/seasons`: list (with `rule_label`, `next_dates`, timing, sources, `used_by`), `/presets`,
  `POST`, `PUT /{slug}`, `DELETE /{slug}` (decision 12), `/preview`, `/next-date`, `/tmdb-tags`,
  `/plex-collections`, `/library-search`.
- **Library index for the API:** read the engine's cache for the current signature, otherwise scan and hold it in
  process memory for 10 minutes per section and signature (`services/library_index.py`). The editor warms it when
  it opens.
- **Validation:** name 1-40 characters, emoji 1-8, valid month and day, nth in {1, 2, 3, 4, -1}, lead 0-90, after
  0-30, up to 20 tags, 10 collections, 200 picks, 1 genre and 5 left-out genres, at least one source.

## UI (`row-seasons-field.tsx`)

- The season list shows every season as a checkbox row (badge, rule label and next date, timing, lazy film count,
  a warning against this row's size and mode, Edit for custom ones). The last ticked season can't be unticked.
- "Built-in seasons show from [30] days before and stay [0] after" appears only when a built-in is ticked.
- A year strip draws the ticked seasons' windows from the server's `next_dates`, so date rules are never
  re-implemented in TypeScript.
- The season editor is a large `Dialog` (it sits under the row editor) with Name, When, Films and a summary
  panel (total, decision-10 verdict, per-source counts, sample, "Also used by"). Save also ticks the season in
  this row.

## Presets (tag ids verified against TMDB 2 Oct 2026)

| Preset | Date | Timing | Tags |
| --- | --- | --- | --- |
| New Year's Eve | 31 Dec | 7 before, 1 after | 613 new year's eve, 252123 new year |
| 4th of July | 4 Jul | 7 | 235503 independence day, 159743 fourth of july, 282190 4th of july, 190024 american revolution, 2407 fireworks |
| Thanksgiving (US) | 4th Thu Nov | 14 | 4543 thanksgiving |
| Thanksgiving (Canada) | 2nd Mon Oct | 7 | 4543 thanksgiving |
| St Patrick's Day | 17 Mar | 7 | 209352 st. patrick's day, 10310 leprechaun, 14985 ireland, 299594 irish, 4729 dublin, ireland. Leaves out Horror, which drops the *Leprechaun* slashers |
| Easter | Easter Sunday | 14 | 9921 easter, 9923 easter bunny |
| Mother's Day (US, CA, AU, NZ) | 2nd Sun May | 7 | 173983 mother's day |
| Mothering Sunday (UK, IE) | Easter -21 | 7 | 173983 mother's day |
| Father's Day (US, UK, CA, IE) | 3rd Sun Jun | 7 | 195439 father's day: 3 films on TMDB, so the note asks for a collection or picks |
| Father's Day (AU, NZ) | 1st Sun Sep | 7 | 195439 father's day: same |

## Non-goals

Plex labels as a source (decision 4), lunar and Hebrew calendars, editing built-ins, list sources (Trakt, MDBList,
IMDb lists), and AI-suggested tags.

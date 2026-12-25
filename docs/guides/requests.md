---
title: "Requests"
description: Let Shortlist ask Radarr or Sonarr for titles your people want that the library doesn't have yet, with an approval inbox and guardrails.
heading: Requests (Radarr and Sonarr)
updated: 2026-12-26
---

## Requests (Radarr / Sonarr, or Overseerr)

Off by default. When on, each run collects the titles your people would like that your library
doesn't have, then requests the best few.

You choose **where requests go** under Settings → Requests:

- **Radarr & Sonarr** (the default): Shortlist adds the title itself, using a quality profile and
  folder you pick.
- **Overseerr / Jellyseerr**: Shortlist files a request, and Overseerr fetches it using its own
  quality settings, folder rules and approvals. See
  [Requesting through Overseerr](#requesting-through-overseerr).

Set it up under **Settings → Requests**:

1. Turn on **Fill in the gaps automatically**.
2. For each app, open **Settings → Connections** and fill in its card with its **address** (e.g.
   `http://localhost:7878` for Radarr, `http://localhost:8989` for Sonarr) and **API key** (found in
   the app under _Settings → General_), then press **Test** and save. Radarr v3+ and Sonarr v4+ work,
   and each must be reachable from the Shortlist container. The Requests tab shows a **Go to
   Connections** button until an app is connected.
3. Pick a **Quality** profile and a **Save to** folder from the dropdowns. Shortlist reads these from
   the app.
4. Under **Approval**, turn on **Send the strongest titles automatically**. Titles that clear both the
   demand and rating bars are sent on their own. Everything else that clears the guardrails waits in your **Requests** inbox.
   Turn it off for a fully manual queue. While it's on, set **the most to send automatically in one
   run**, a hard cap across both apps. Titles you approve by hand in the inbox aren't capped.
5. Tune the **Guardrails**, the lowest bar a title must clear before Shortlist will ask for it, whether
   it goes out on its own or waits for you. Pick a **rating source**: TMDB (no extra setup), or IMDb,
   Rotten Tomatoes, Metacritic or Trakt (these read scores from **MDBList**, so add a free MDBList API
   key under Settings → Connections first). Then set a minimum rating, a minimum number of votes, the
   fewest people who must want it, and an optional **release-year window** (_on or after_ and _on or
   before_; leave either blank for no bound; a show is judged by its first-air year).
6. Optionally set a **tag** (default `shortlist`). Every title Shortlist requests gets this tag in
   Radarr or Sonarr, created there if it doesn't exist, so you can filter on it or hang tag-based
   rules on what Shortlist added. Leave it blank for no tag.

A requested title carries every tag that applies:

| Layer      | Where you set it                                                            | Tags                                                                                                             |
| ---------- | --------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Global     | Settings → Requests                                                         | Added to everything Shortlist requests.                                                                          |
| Per person | A person's page, **Tag Shortlist adds**                                     | Added to titles requested because that person wanted them (e.g. `sarah`), so you can route their picks.          |
| Per row    | A per-person row's editor, **Request tag**                                  | Added to titles requested for anyone in that row's audience (e.g. `picked-for-family`).                          |

Shared "Popular on this server" rows don't request missing titles, so they have no request tag.
Missing tags are created in Radarr/Sonarr on first use.

### How much of a show to grab

This setting sits below the Radarr and Sonarr cards and applies to either route.

- **Every season** (the default) takes the whole back catalogue. On a twelve-season show, that is
  twelve seasons of downloads the night it is added.
- **First seasons** or **Last seasons**, with **how many seasons**. _First seasons, 1_ is a taster you
  can extend in Sonarr later. _Last seasons, 3_ is the newest three that have started airing. A season
  that is only announced is skipped, using TMDB's air dates. Going straight to Sonarr, this works only
  when TMDB and Sonarr number the show's seasons the same. For a count above 1, Shortlist marks each
  season in Sonarr itself.
- Two more choices exist when requests go straight to Sonarr: **Pilot episode** (the first episode
  only) and **Add unmonitored**, which files the show so nothing downloads until you say so.

Anything other than _Every season_ turns Sonarr's **Monitor New Seasons** off for that show, so the
restriction holds when the next season airs. This applies only to shows Shortlist adds. A show Sonarr
already tracks is left as you have it.

### Requesting through Overseerr

If you run **Overseerr**, **Jellyseerr** or **Seerr**, point Shortlist at it instead of at Radarr and
Sonarr. What Shortlist asks for then shows up alongside everything your users request, and gets the
quality profile, folder and 4K routing you configured there.

1. In Settings → **Connections**, fill in the **Overseerr / Jellyseerr** card with its address (e.g.
   `http://localhost:5055`) and an **API key** (in Overseerr under _Settings → General_), and press
   **Test**.
2. In Settings → **Requests**, set **Where requests go** to **Overseerr / Jellyseerr**.
3. Pick **Request as**.

Your API key belongs to an admin, and admins normally auto-approve their own requests, so **Server
default** sends Shortlist's picks straight to Radarr/Sonarr. To review them in Overseerr first, create
a user called **Shortlist** with auto-approve off and choose it under **Request as**. Shortlist lists
the accounts already there and doesn't create one. On many servers every existing account can
auto-approve, so a new user is the only way to get a queue in Overseerr.

The picker lists every account on the instance, with accounts made for this first and people on your
server after them, and tells you which ones auto-approve.

**Request as a person** puts their name on every request, spends their Overseerr quota and notifies
them. A local account avoids all three. On many servers a person is the only account that doesn't
auto-approve, so the choice is yours.

How much of a show works here too. Under _First seasons_ or _Last seasons_, Overseerr gets explicit
season numbers, so a request can be "seasons 1 to 2". Seasons that air later follow Overseerr's own
**Monitor New Seasons** option on its Sonarr server (_All_ by default). **Pilot episode** and **Add
unmonitored** can't go through Overseerr. A show on a row set to one of them waits in the Requests
inbox with a note to pick first or last seasons. If TMDB can't be read for a show, it waits for the
next run.

Guardrails, the auto-send bar and the inbox work the same on this route. Two things differ:

- Tags don't travel. Overseerr's request API has no tags field, so the global **Tag added items**
  setting and the per-person tags disappear from the screen. The **Request as** account is the
  attribution instead.
- The blocklist is read only on newer builds. Overseerr, Jellyseerr and Seerr keep a blocklist ("never
  fetch this"). Shortlist reads it, never sends a blocklisted title on its own, and lands it in your
  Requests inbox flagged with why. Older builds serve no blocklist, so Shortlist applies none; turn
  those titles down in the inbox. A rejected title is never asked for again either way.

### A row of what they asked for

The **Your requests** row kind puts what each person asked for in Overseerr, once it's on Plex and
until they've watched it, in a private row of their own. It works whether or not Shortlist sends its
own requests. See [Your requests rows](#your-requests-rows).

### The Requests inbox

The **Requests** tab (in the sidebar) is your approval queue. Each run adds the wanted-but-missing
titles it didn't auto-send. A card shows the poster, title, year, rating, TMDB's synopsis and a
**why it's here** breakdown: one line per person and row that wanted it, with the reason (for example
"Sarah · Comedy Classics · because they watched Fawlty Towers"). **Details & title links** opens the
synopsis, the reasons and links to TMDB, IMDb and Trakt. Opening details or a link doesn't select the
title.

**Waiting**, **Sent** and **Rejected** are tabs. One toolbar narrows the list: movies or shows, a
search that finds a title by name or by who wanted it, **Filters** for a minimum rating, a minimum
vote count and a title's original language, and a sort by **Recent**, **Top rated** or **Most
wanted**. The language choice lists only the languages on the current tab, and titles with no
language on record are under **Unknown**. Active filters show as removable chips beside **Clear
filters**, and switching tabs clears them.

Each tab shows one page at a time. **Per page** sets 10, 25, 50, 100 or 200 titles, and Shortlist remembers it in this browser. **Clear all** and **Allow all again** act on every title the filters match, on every page.

Posters load from `image.tmdb.org`. A blocked host, or a title with no artwork, shows a placeholder
tile.

Each waiting title has **Send**, **Dismiss** and **Reject**. Tick several titles to use the same
buttons on the action bar; **Clear selection** unticks them. Tick the **N waiting** box at the top to select the page, then choose **Select all N waiting titles** to select every waiting title the filters match. Sending more than 25 titles asks you to confirm, then goes 25 at a time. **Stop** ends it after the batch in progress, and the titles not yet sent stay in Waiting. A title that is still mid-send, was already sent, or whose last send needs checking is skipped with the reason shown, and the rest still go.

For a title you're not sending:

- **Reject** is a permanent "no". The title is never re-queued or auto-sent by a later run, and moves
  to the **Rejected** tab. **Allow again** (or **Allow all again**) on that tab moves it back to
  Waiting.
- **Dismiss** is a "not right now". The title is removed from the list with no block, so if your
  people's taste turns it up again, it returns to Waiting.

A title already in the library stops appearing on its own. A title already sent (still downloading,
say) never uses another auto-request slot. Everything sent moves to the **Sent to Radarr & Sonarr**
log, with when it went, the app's answer (for example "added to Radarr") and the same why-it-was-wanted
breakdown. Each entry links to the title's page in Radarr or Sonarr. **Clear** hides an entry. The
title stays in Radarr or Sonarr and is never re-requested.
**Request again** moves an entry back to Waiting so you can send it again, for example after you removed the title
from Radarr or Sonarr. If auto-send is on, the next run may send it.

Other protections:

- Missing titles are collapsed across all your people, so three people wanting the same one is a
  single entry, and multi-person demand ranks it higher.
- A title already in Radarr/Sonarr is skipped, never re-added.
- A dry run logs what it would ask for and sends nothing.
- Every request and every skip is in the audit feed, and the run's detail page shows how many titles
  it requested.

### Why is a title still waiting?

The bar for sending on its own is higher than the bar for being requestable. Under **Settings →
Requests → Send the strongest titles automatically**, a title has to clear both **Send
automatically when wanted by** (3 people by default, counted within one row) and **Send automatically
when rated** (8.0 by default). A 7.9 wanted by twenty people still waits. Other reasons:

- On an exclusion list: a past delete in Radarr/Sonarr leaves the title on an import-exclusion list,
  and Shortlist never auto-sends one. The card says so. Clear it in Radarr/Sonarr first, then approve.
- In another language: if you've set a language preference (below), a title outside your languages
  has a higher bar before it is sent on its own. Below that bar it waits here, and the card shows the
  language as a chip.
- Over the per-run cap: **Most to send automatically in one run** caps how many go out at once. The
  rest wait.
- The run never rated it: when **Judge titles by** is anything other than TMDB, a run rates only as
  many titles as its rating-lookup budget allows (see below).
- A refusal that would repeat: when Sonarr or Radarr can't find a title, TMDB lists no seasons for a show
  yet, or the app refuses the request (a root folder that no longer exists, a missing permission, a spent
  quota), the title stays in the inbox with the reason, and auto-send leaves it alone for a week so it
  doesn't take a nightly slot from the titles below it. Changing where requests go, the quality profile,
  root folder or request-as account, or how much of a show to grab, lifts the wait. You can send it from the
  inbox at any time.
- The app didn't get it: it couldn't be reached, rejected the API key, or asked Shortlist to slow down.
  Nothing was sent, so the next run tries again.
- Already in Radarr/Sonarr: the card shows a **Downloaded / Downloading / Searching / Not monitored**
  badge if either app already tracks it, which normally means someone added it by hand after it
  landed here. A show added under **Add unmonitored** reads as Not monitored. Films drop off the list on the next
  run. Shows drop off only on Sonarr v4, because matching them back needs Sonarr's own TMDB id, which
  v3 doesn't report. On v3 the badge appears and the entry stays until you clear it.

### Nothing is being requested at all

First, check that the runs you are looking at covered everybody. **Wanted by at least** counts
different people, so a run over one person can never produce a title wanted by two. Smaller runs
don't raise the **Nothing is being requested** notification. Judge the settings on a nightly run over
everyone.

If full runs keep finishing with **0 requested** and the inbox stays empty, open the run and read the
**Requested** tile. A note in brackets after the number says which of these happened:

- "MDBList couldn't be reached": titles it hadn't already rated were not requested, and none were rated
  from TMDB instead. The next run tries again.
- "nothing cleared the demand or year limits": no title got as far as being rated. Loosen **Wanted by
  at least** and **Released on or after** in Guardrails.
- "rated 80 of 400" followed by "none good enough": the run ran out of rating lookups before it reached anything
  worth sending. Act on this one.
- "rated all 400" followed by "none cleared the rating limit": it rated everything and nothing was good enough.
  Lower the minimum-rating guardrail, named after whichever source you chose (**Minimum IMDb
  rating**, say).

No note means nothing was missing, or every missing title was already sent or rejected, so there is
nothing to fix. Titles waiting in your inbox show as "awaiting approval".

A run rates the most-wanted titles first but judges them on score. On a large library the most-wanted
missing titles are often the worst rated, and the ones that would pass sit further down, so a bigger
budget reaches them. For the "ran out of lookups" case, raise **Most to send automatically in one run** (the rating budget
is four times that number, never fewer than 100 lookups) or lower the minimum rating. The budget
applies only when **Judge titles by** is something other than TMDB. Already-known scores are reused
free for a week.

## Keeping concerts and other kinds out of auto-send

Concert films, music documentaries and stand-up specials often carry fan-inflated ratings, so they
can clear the auto-send bar easily. Open **Settings → Requests**, find **Don't request these
automatically**, and pick what to keep out. It has two panels, **Movies** and **Shows**. Each panel's
picks hold only its own kind:

- **Genres**: TMDB's genres, such as Documentary. The Shows panel offers TMDB's TV genres, including
  Reality, Talk, Kids and News. Genres are broad: Music also covers musicals like _A Star Is Born_.
- **TMDB tags**: the keywords TMDB attaches to titles. Search for one, or click a suggestion: for
  movies _concert film_, _live performance_, _music documentary_, _stand-up comedy_, _behind the
  scenes_; for shows _anime_, _adult animation_, _stand-up comedy_. A tag is usually more precise
  than a genre. The broad _concert_ tag, for one, is also on _A Star Is Born_ and _Almost Famous_.

A title with any genre or tag picked in its panel is never sent automatically. It waits in the
Requests inbox, marked **Held by your request filter**, and doesn't use an automatic slot. **Send**
still sends it.

To let some matches through, open **Send anyway if…** at the bottom of the panel. It appears once
you pick a genre or tag. A title your picks match still goes out on its own when it meets one of
these:

- **From a studio**: search TMDB's companies and add the ones you trust, such as A24. This matches a
  title's production companies. To add a studio from a held title, click the title in the preview,
  then **Let through** beside the studio.
- **Rated at least**: a matching title rated this high or higher on your request rating source goes
  out. Leave it blank to hold every match.

A title an exception lets through still has to clear the bars for sending on its own.

Under each panel's picks, a preview lists which titles waiting in your inbox would be held, and which
an exception would send. A story film in the movie list usually means a pick is broader than you
meant.

This applies only while **Send the strongest titles automatically** is on. If TMDB can't be read
during a run, the title waits and the next run checks it again.

## Limit non-English requests

Your request pool is what your library doesn't have. If your library already holds the popular English
titles, what's missing skews non-English, and the rating floor favours it further because TMDB's
audience rates anime and K-drama generously. The result is a nightly run that mostly asks for
subtitled titles.

**Settings → Requests → Guardrails → Language** sets a bar per language:

- **Any language**: one bar for everything. This is the default.
- **Prefer these**: titles in your languages keep the normal bars. Anything else has to be rated
  higher to be sent on its own. Below that bar it waits in your inbox with the reason on it.
- **Only these**: never ask for another language. Those titles are dropped rather than queued.

The second bar has no fixed default. It follows your minimum rating plus 1.5, so a 6.0 server starts
at 7.5 and an 8.0 server at 9.5. Type a number to pin it, and use "Reset to follow minimum rating" to
put it back.

- 8.5 on TMDB is a soft bar for anime, because plenty sits above 8.5 there. To make the bar bite,
  switch **Judge titles by** to **IMDb** first.
- Expect fewer requests. Cutting the mid-tier foreign titles frees slots, and the English titles below
  them move up. If nothing English is left above your minimum rating, the run sends fewer titles.

A foreign title that clears the higher bar still competes on its ranking. A title with no language
Shortlist can identify (only a non-TMDB source like Trakt produces one) counts as preferred.

## Different settings per row

Everything above is the server-wide default. Any per-person row can override most of it under
**Requests** in the row editor. A kids row can file into its own folder at a lower quality profile,
take only the first season of a show, stay English-only, ask for a lower rating and hold itself to one
title a night, while your main row carries on as it was.

The editor lists these under **Server defaults**. A setting marked "server default" follows
**Settings → Requests** and shows the current value. Press **Override** to set this row's own value
(the line then reads "overridden here"), and **Reset** to follow the global again.

The group only shows settings the row can use:

- Radarr's root folder and quality profile appear when requests go to Radarr and the row includes a
  movie library. Sonarr's equivalents, and "how much of a show to grab", need requests going to Sonarr
  and a show library.
- The request tag and "Tag requests with who they're for" appear only when requests go to Radarr/Sonarr, since
  Overseerr/Jellyseerr has no tags field.
- If requests are off, the group is replaced by a note with a link to Settings.

**Which libraries get requests** lists the row's libraries, each with a switch, all on by default. Turn
one off and the row stops asking for titles meant for it. With TV Shows off, a row in Movies and TV
Shows still asks for films but never for shows. Titles already in your inbox stay there, and what the
row recommends doesn't change. With every library off the row asks for nothing. When none of the
libraries left on holds movies (or shows), the row's Radarr (or Sonarr) settings are hidden.

**How many people must want it** is counted within the row's own audience, so only a row that more
than one person gets can reach it. Above 1 on a single-person row, the row never asks for anything,
and the editor warns you.

Server-wide only: the per-run request cap, and the rating source with its MDBList key.

### How rows share the limit

Rows split the run's limit evenly, and any row that can't fill its share hands it back to the rows
that can. With the limit at 10 and two rows:

```
Row A capped at 3, Row B uncapped
  even split -> 5 each
  A takes 3 (its own limit)
  A's spare 2 goes to B -> B takes 7
                           -------
                           10 total
```

Rows on the same schedule build together as one run and share one limit. Rows on different schedules
are different runs, each with the full limit, so three rows on three different times can ask for
three times as much in a day as the same three rows on one schedule.

### When two rows want the same title

It's requested once, by the first row in your row order whose settings it passes, so it lands in that
row's folder and the other row's slot frees up for its next pick. The Requests inbox shows every row
that wanted it.

### Shared rows

Shared rows never request titles.

## Your requests rows

Choose **Your requests** as a row's kind, or start from the _Your requests_ template. Each person gets
a private row of the titles they asked for that are now on Plex and that they haven't watched, newest
arrival first. No ranking and no AI: the row is the person's own requests that are on Plex and
unwatched. A title leaves the row once they've watched it, and a person with nothing ready has no row,
so theirs is taken off Plex.

### Where requests are read from

Two sources, both read whenever their address and key are filled in
under **Settings → Connections**, whether or not Shortlist's own requests are on:

- **Overseerr's request list** (Jellyseerr and Seerr too). A request counts once it's approved, and
  shows in the row once the title is on Plex.
- **Radarr and Sonarr requester tags.** Overseerr can stamp every title it sends with a tag naming
  who asked for it, like `12-sarah`. Shortlist reads those tags and traces them back to the person
  through Overseerr's user list. The tag stays on the title after the request is gone, so deleting a
  filled request in Overseerr is fine: the title stays in the row.

To get those tags, turn on **Tag Requests** in Overseerr under _Settings → Services_, on each Radarr
and Sonarr server it sends to. Only titles requested after that switch is on carry a tag. Earlier
requests are covered by Overseerr's own list while they're still in it. The editor's **Where requests
are read from** panel shows each source's state, whether Tag Requests is on for each server, how many
titles the tags credit to someone, and how many people on your server are linked to an Overseerr
account.

### Matching people to Overseerr accounts

An Overseerr account is linked to a person automatically when it signed in with the same Plex account.
When that doesn't fit, open the person's page, go to **Settings**, and pick their account under
**Overseerr account**. You need this when they use a local Overseerr account, when they are a managed
profile (which can't sign in to Overseerr), or when you request as one account and watch on another.
Overseerr has to answer when you choose an account.

If you later reset Overseerr and it gives that account to someone else, Shortlist ignores your choice
and says so in the row editor's **Where requests are read from** panel. On the person's page, pick
**Automatic**, then choose their account again (click **Change** if the list is hidden).

An account belongs to one person. If that person has left the server, you can choose the account for
someone else. Shortlist never guesses a match from a name or an email: a wrong guess would put one
person's requests in another person's private row. A tag that fits nobody, that two people could both
claim, or whose leading number is the Overseerr user ID of an account you chose for someone else, is
ignored and listed in the panel. The **Users** page has a **Requests** column that shows **Linked**
or **Not linked** (click it to choose their account), plus the tag they've been given by hand.

A tag that starts with a number is also ignored when Overseerr's account of that number is someone
else's, whether you typed the tag on a person's page or it fits a tag pattern. While Overseerr can't
be read, a tag you typed that starts with a number is ignored unless that number is the account you
chose for the person.

### Use my own tags

If you tag requests yourself in Radarr/Sonarr rather than through Overseerr, open
**Use my own tags** in the editor and give the row a **tag pattern** such as `req-{username}`.
`{username}` is their Plex username and `{name}` their name in Shortlist. Matching ignores case, and
spaces count as dashes, which is how Radarr and Sonarr store a tag. **Check** shows every tag the
pattern (or Overseerr) matched and who it belongs to, before anything is saved. For a tag that fits
no pattern, a person's page has **Tag on their requests in Radarr/Sonarr**, which credits that tag to
them. For Overseerr, choose their account instead. Overseerr's tags are still read alongside either.

### Titles Shortlist requests for you

Titles carrying Shortlist's request tag, or filed by the
**Request as** account, never count as anyone's request. Left at its default, Shortlist files its
Overseerr requests as the API key's own account, usually yours, so those titles count as that
account's requests and appear in its own Your requests row. Choose a dedicated Overseerr user under
**Request as** to keep them apart.

### Which requests show up

**Show titles that landed in the last** (default 90 days) drops older
arrivals. 0 keeps every title until they've watched it. The row also uses the same **Libraries**,
**How many titles** and schedule settings as any other row. A show counts as ready when the season they asked
for has landed (from Overseerr) or when it has episodes they haven't watched (from a tag). A title
their Plex restrictions hide from them stays out. A run's **How we picked** page has a **What they
asked for** step listing every request and where it ended up: in the row, not on Plex yet, that season
hasn't landed, already watched, landed more than N days ago, hidden by their Plex restrictions, or
past the row size.

### Updating as soon as a request lands

Each requests row has an **Update as soon as a request
lands** switch, on by default. Every 5 minutes Shortlist asks Overseerr which requests completed in
the last 24 hours, matches each requester to a person the way the row does, and runs that row for just
those people (**Runs** shows it as **A request landed**). It waits until nothing new has arrived for
10 minutes, and never more than 30. Each early update costs about as much as a scheduled run of that
row for those people, so there is at most one an hour. It never starts while another run is queued or
running, and is skipped when the row's own schedule is about to fire.

A request is normally handled by one early update. If the title isn't on Plex yet, or its season
hasn't landed, it is tried again in a later batch, up to 3 early runs within 24 hours, and then the
row's schedule picks it up. A title the row leaves out on purpose (already watched, hidden by their
Plex restrictions, row full) isn't retried. Requests made only through your own Radarr/Sonarr tags,
and shows whose seasons land one at a time (Overseerr completes the request only when every requested
season has landed), wait for the row's schedule. In safe mode early runs are dry runs.

A requests row is private the same way every per-person row is. See
[How rows stay private](../reference/concepts.md#how-rows-stay-private). A person's row is removed only
on a night every request source was read in full. If Overseerr or an Arr is down, every row stays as
it was.

## From your watchlist rows

Choose **From your watchlist** as a row's kind, or start from the _From your watchlist_ template. Each
person gets a private row of the titles on their own Plex watchlist that are now in your library and
that they haven't watched, in the order their watchlist lists them. Nothing is ranked or searched. A title
leaves the row once they've watched it, and a person with nothing to show has no row, so theirs is taken
off Plex.

It reads each watchlist through Overseerr, so Overseerr needs its address and key under
**Settings → Connections**. Each person must have signed in to Overseerr with Plex at least once,
because Overseerr reads the watchlist with that sign-in. Anyone who hasn't gets no row. Shortlist finds a
person's Overseerr account the same way Your requests rows do. An account you chose for someone on their
page is used only if it is a local Overseerr account or signed in with that person's own Plex account, so
nobody's watchlist reaches another person.

The row is rebuilt on every run, including for people who haven't watched anything lately. A title their
Plex restrictions hide from them stays out, and so does a placeholder that plays a trailer instead of the
film. A person's row is removed only on a run that read their own watchlist in full. If Overseerr is down,
every row stays as it was. If every watchlist reads empty on the same run and two or more of those people
had a row, every row also stays. If plex.tv fails for one person only, their watchlist reads empty and
their row is removed until the next run. The
row is private the same way every per-person row is. See
[How rows stay private](../reference/concepts.md#how-rows-stay-private).

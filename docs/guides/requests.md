---
title: "Request missing movies with Radarr, Sonarr or Overseerr"
description: Let Shortlist send titles your library doesn't have to Radarr, Sonarr or Overseerr. They come from what people watch or from their Plex Watchlists, and you can approve each one first.
heading: Requests to Radarr, Sonarr and Overseerr
updated: 2027-01-01
---

## Requests (Radarr / Sonarr, or Overseerr)

Off by default. When on, this is how a title gets requested:

1. Each time your rows run, they note the titles people would like that your library doesn't have.
2. A title goes on [the Requests page](#the-requests-page) when enough people would like it. With
   [Watchlist requests](#titles-from-plex-watchlists) on, it also goes there when a
   [**Titles to ask for** row](#show-them-in-plex) or the [picks email](#email-people-their-picks) shows it to someone.
3. It downloads when you press **Send**. If you allow it, it also downloads without asking you when someone adds it to
   their Plex Watchlist, or when many people would like it and it is rated highly.

Set it up under **Settings → Requests**. The tab has its own menu. **How it works** opens first, until you press
**Got it, start with Basics** or one of its **Set up** buttons.

1. On **Basics**, turn on **Find missing titles** and press **Switch on requests**. Nothing downloads without your OK
   unless you tick it there or set a row to [**Send automatically**](#different-settings-per-row).
2. Under **Where do requests go?**, keep **Radarr & Sonarr**, or pick **Overseerr / Jellyseerr** (see
   [Requesting through Overseerr](#requesting-through-overseerr) and skip steps 3 and 4).
3. In **Settings → Connections**, fill in the Radarr and Sonarr cards with each app's address (e.g.
   `http://localhost:7878` for Radarr, `http://localhost:8989` for Sonarr) and API key (in the app
   under _Settings → General_), then press **Test** and save. Radarr v3+ and Sonarr v4+ work, and each
   must be reachable from the Shortlist container.
4. Under **Requests → Download options**, pick a **Quality** profile and a **Save to** folder for each. Nothing is
   sent to an app until both are chosen.
5. On **Basics**, **What downloads without asking you?** sets what needs your OK. With nothing ticked, every title waits
   for you on the **Requests** page, except the strongest ones from a row set to
   [**Send automatically**](#different-settings-per-row). **Titles your rows find** sends the ones that clear both
   numbers under **Which titles → What counts as strongest**. **Most in one run**, beside those numbers, caps both apps
   together.
   **Titles someone asks for** needs [Watchlist requests](#titles-from-plex-watchlists).
6. Under **Which titles**, **Limits for every title** hold whoever wants the title: its language, and the genres and
   tags you always want to be asked about.
7. **Rules for titles your rows find** are the minimum a title nobody asked for must clear to be listed at all: the
   rating source, minimum rating, minimum votes, **Wanted by at least**, and an optional release-year range (a show is
   judged by its first-air year). IMDb, Rotten Tomatoes, Metacritic and Trakt scores come from
   **MDBList**, so add its free API key under Settings → Connections. Without it, TMDB scores are used.
8. Optionally change **Tag added items** under **Download options** (default `shortlist`), the Radarr/Sonarr tag put
   on every title Shortlist requests. Leave it blank for no tag.

A requested title carries every tag that applies:

| Layer      | Where you set it                                                            | Tags                                                                                                             |
| ---------- | --------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Global     | Settings → Requests → Download options                                      | Added to everything Shortlist requests.                                                                          |
| Per person | A person's page, **Tag Shortlist adds**                                     | Added to titles requested because that person wanted them (e.g. `sarah`), so you can route their picks.          |
| Per row    | A per-person row's editor, **Request tag**                                  | Added to titles requested for anyone in that row's audience (e.g. `picked-for-family`).                          |

**Also tag by person** (Settings → Requests → Download options) uses each person's name as their tag when you haven't set
one. Missing tags are created in Radarr/Sonarr on first use.

### How much of a show to grab

This setting is under Settings → Requests → Download options, and applies to either route.

- **Every season** (the default) takes the whole back catalogue.
- **First seasons** or **Last seasons**, with **How many seasons**. _First seasons, 1_ is a taster you
  can extend in Sonarr later. _Last seasons, 3_ is the newest three that have started airing. Going
  straight to Sonarr, announced seasons are skipped only when TMDB and Sonarr number the show's seasons
  the same.
- Sending straight to Sonarr adds two choices: **Pilot episode** (the first episode only) and
  **Add unmonitored** (nothing downloads until you say so).

Anything other than _Every season_ turns Sonarr's **Monitor New Seasons** off for that show. This
applies only to shows Shortlist adds. A show Sonarr already tracks is left as you have it.

### Requesting through Overseerr

If you run **Overseerr**, **Jellyseerr** or **Seerr**, send requests there instead. They then show up
with your users' requests and get the quality profile, folder and 4K routing you set there.

1. In Settings → **Connections**, fill in the **Overseerr / Jellyseerr** card with its address (e.g.
   `http://localhost:5055`) and an API key (in Overseerr under _Settings → General_), and press
   **Test**.
2. In Settings → **Requests** → **Basics**, set **Where do requests go?** to **Overseerr / Jellyseerr**.
3. Under **Download options**, pick **Request as**.

**Server default** is the API key's own account. That is usually an admin, whose requests are approved
automatically. To review them in Overseerr first, create a user there (for example **Shortlist**) with
auto-approve off and choose it. The list says which accounts approve automatically.

**Request as** a real person puts their name on every request, spends their Overseerr quota and
notifies them. A local account avoids all three.

_First seasons_ and _Last seasons_ work here too. Seasons that air later follow Overseerr's own
**Monitor New Seasons** option on its Sonarr server (_All_ by default). **Pilot episode** and **Add
unmonitored** can't go through Overseerr: a show set to one of them waits on the Requests page until
you pick first or last seasons. If TMDB can't be read for a show, it waits for the next run.

Your rules, the auto-send minimums and the Requests page work the same on this route. Two things differ:

- Tags don't travel, because Overseerr's requests have none. The tag settings disappear, and the
  **Request as** account shows who asked.
- Shortlist never sends a blocklisted title on its own. It waits on the Requests page, flagged. Older
  builds of Overseerr serve no blocklist, so reject those titles yourself.

### A row of what they asked for

A [Your requests row](#your-requests-rows) shows each person what they asked for once it is on Plex.
It works whether or not Shortlist sends its own requests.

### The Requests page

**Requests**, in the sidebar, lists the titles your library doesn't have that wait for you. With
[Watchlist requests](#titles-from-plex-watchlists) on, it has two lists:

- **Asked for**: titles on somebody's Plex Watchlist. The number in the sidebar and the alerts count only these.
- **Suggested**: titles Shortlist found that nobody has asked for yet. They come from your rows, a **Titles to ask
  for** row and the picks email. One moves to **Asked for** when somebody adds it to their Watchlist.

With Watchlist requests off there is one list, **Waiting**: the titles each run found and didn't send.

The arrow beside a title opens its details: the synopsis, votes, tags, links to TMDB, IMDb and
Trakt, who is shown it now, and why it's here, one line per person and row that wanted it, such as "Sarah in
Comedy Classics, because they watched Fawlty Towers".

Every list can be searched by title or person, filtered and sorted.
**Clear all** (Sent) and **Allow all again** (Rejected) act on every title the filters match, on every
page.

Each title has **Send** and **Reject**, and ticking several gives the same buttons
for all of them. To select everything, tick the box above the list, then **Select all**.
Sending more than 25 titles asks you to confirm, then goes 25 at a time. **Stop** ends it after the
batch in progress. A title that is mid-send, already sent, or whose last send needs checking is skipped
with the reason shown.

- **Reject** is permanent. The title leaves people's rows and emails, and no later run lists or sends it. **Allow
  again** on the **Rejected** tab puts it back on the list.
- **Dismiss** takes a title off the list for now. It comes back when a run finds it again, when someone else adds it to
  their Watchlist, or while it is still in somebody's row or email. A title that is listed only because people are
  shown it has no **Dismiss**: it leaves the list once nobody is.

A title already in the library drops off on its own. The **Sent** tab logs what went, when, and the
app's answer. **Clear** hides an entry, and the title is never re-requested. **Request again** puts it
back on the list, for example after you removed it from Radarr or Sonarr. If auto-send is on, the next
run may send it.

Three people wanting the same title make one entry, and more demand ranks it higher. A title already in
Radarr or Sonarr is never added again. A dry run sends nothing. **Activity → Changes on Plex** lists
each run's requests.

#### Show requests in your language

**Settings → Requests → Which titles → Requests page → Show titles in** sets the language of each card's title,
description and poster. Where TMDB has nothing in that language, from any region, you get English. A
title TMDB lists there under its original name keeps that name. Cards already listed are rewritten in
the background when you save, after any run in progress. The page's search finds the title shown. It
doesn't change what is requested or matched.

### Why is a title still waiting?

To be sent on its own, a title a run found has to clear both **Wanted by** (3 people by default, counted within one row) and
**Rated** (8.0 by default), under **What counts as strongest**. A 7.9 wanted
by twenty people still waits. A title from a Plex Watchlist has
[its own rules](#titles-from-plex-watchlists). Other reasons:

- A past delete left it on an import-exclusion list in Radarr or Sonarr. Clear it there, then approve.
- It is in another language and below the [higher rating](#limit-non-english-requests).
- The per-run cap was reached.
- The run ran out of rating lookups before it rated it (see below).
- Sonarr or Radarr couldn't find it, TMDB lists no seasons yet, or the app refused it (a missing root
  folder, a permission, a spent quota). Auto-send leaves it alone for a week. Changing where requests
  go, the quality profile, root folder, **Request as** account or how much of a show to grab lifts the
  wait. You can send it yourself at any time.
- The app couldn't be reached, rejected the API key, or asked Shortlist to slow down. The next run
  tries again.
- Radarr or Sonarr already tracks it. The card shows **Downloaded**, **Downloading**, **Searching** or
  **Not monitored**, and the title drops off on the next run.

### Nothing is being requested at all

Judge this on a run over everyone. **Wanted by at least** counts different people, so a run over one
person never produces a title wanted by two.

If full runs keep finishing with **0 requested** and the Requests page stays empty, open the run and read
**Requested**. The note after the number says what happened:

- "MDBList couldn't be reached": titles not already rated were not requested. The next run tries again.
- "nothing cleared the demand or year limits": loosen **Wanted by at least** and **Released on or
  after** in Rules for titles your rows find.
- "rated 80 of 400, none good enough": the run ran out of rating lookups. Raise **Most in one run** (the lookups are four times that number, never fewer than 100) or lower
  the minimum rating. This applies only when **Judge titles by** is not TMDB. Ratings are reused free
  for a week.
- "rated all 400, none cleared the rating limit": lower the minimum rating.

No note usually means nothing was missing, or every missing title was already sent or rejected. Titles
that wait for you show as "awaiting approval".

## Keeping concerts and other kinds out of auto-send

Concert films, music documentaries and stand-up specials often carry inflated ratings, so they clear
the auto-send minimums easily. Under **Settings → Requests → Which titles**, open **Always ask me about these** and
pick **Genres** or **TMDB tags** in the **Movies** and **Shows** panels. A tag is usually more precise
than a genre: the _concert_ tag, for one, is also on _A Star Is Born_ and _Almost Famous_.

A title with any picked genre or tag waits on the Requests page, marked **Held by your request
filter**, also when somebody asked for it. **Send** still sends it. Shortlist doesn't offer people these titles in the
row or the picks email. One already in somebody's row stays there until its 14 days are up.

To let some matches through, open **Send anyway if…** at the bottom of the panel:

- **From a studio** matches a title's production companies, such as A24. You can also click a title in
  the panel's preview, then **Let through** beside the studio.
- **Rated at least** lets through matches rated this high on your rating source.

A title let through still has to clear the minimums for sending on its own. If TMDB can't be read during a run, the title waits.

## Limit non-English requests

If your library already holds the popular English titles, what's missing skews non-English, and TMDB
rates anime and K-drama generously. **Settings → Requests → Which titles → Language** sets a rating per
language:

- **Any language** (the default): one rating for everything.
- **Prefer these**: other languages have to be rated higher to be sent on their own. Below that rating they
  wait for you.
- **Only these**: other languages are never requested or queued.

The higher rating is your minimum rating plus 1.5 (6.0 gives 7.5). Type a number to pin it, or use **Reset
to follow minimum rating**. Plenty of anime is rated above 8.5 on TMDB, so to make it count, set
**Judge titles by** to **IMDb**. A title with no known language counts as preferred.

## Different settings per row

Everything above is the server-wide default. Any per-person row can override most of it under
**Requests** in the row editor, for example a kids row that saves to its own folder, stays English-only
and asks for one title a night. A setting with a **Change** button follows Settings → Requests. Press
**Change** to set the row's own value, and **Use default** to follow the server again.

**Send automatically**, under **Approval**, sends the titles that clear both numbers under **Which titles → What counts
as strongest** without asking you, even with nothing ticked on **Basics**.

Settings the row can't use are hidden. With requests off, the section only links to Settings.

**Which libraries get requests** has a switch per library. Turn one off and the row stops asking for
titles for it. Titles already on the Requests page stay, and what the row recommends doesn't change.

**How many people must want it** is counted within the row's own audience. Above 1 on a single-person
row, the row never asks for anything.

Server-wide only: the per-run cap (a row can only ask for fewer), the rating source and its MDBList
key, minimum votes, the two automatic-send minimums and the request filters.

### How rows share the limit

Rows split the run's limit evenly, and a row that can't fill its share hands it back. With the limit at
10 and two rows:

```
Row A capped at 3, Row B uncapped
  even split -> 5 each
  A takes 3 (its own limit)
  A's spare 2 goes to B -> B takes 7
                           -------
                           10 total
```

Rows on the same schedule build as one run and share one limit. Rows on different schedules are
different runs, each with the full limit.

### When two rows want the same title

It's requested once, by the first row in your row order whose settings it passes. It lands in that row's
folder, and the other row's slot goes to its next pick.

### Shared rows

Shared "Popular on this server" rows never request titles.

## Your requests rows

Choose **Your requests** as a row's kind, or start from the _Your requests_ template. Each person gets a
private row of the titles they asked for that are on Plex and unwatched, newest arrival first. No
ranking and no AI. A person with nothing ready has no row.

### Where requests are read from

Two sources are read whenever their address and key are filled in under **Settings → Connections**,
even with Shortlist's own requests off:

- **Overseerr's request list** (Jellyseerr and Seerr too). A request counts once it's approved, and
  shows once the title is on Plex.
- **Radarr and Sonarr requester tags.** Overseerr can tag every title it sends with who asked, like
  `12-sarah`. The tag stays after the request is deleted, so the title stays in the row.

To get those tags, turn on **Tag Requests** in Overseerr under _Settings → Services_, on each Radarr and
Sonarr server. Only later requests are tagged. The editor's **Where requests are read from** panel shows
each source's state.

### Matching people to Overseerr accounts

An Overseerr account is linked automatically when it signed in with the person's Plex account.
Otherwise, open the person's page, go to **Settings** and pick their account under **Overseerr account**
(click **Change** if the list is hidden). You need this for a local Overseerr account, a managed profile
(which can't sign in to Overseerr), or when you request as one account and watch on another. Overseerr
has to be reachable when you choose. The **Users** page says **No Overseerr account linked** (**No local
Overseerr account linked** for a managed profile) under a person who has none. Click it to choose.

An account belongs to one person, unless that person has left the server. Shortlist never guesses from a
name or email, because a wrong guess would put one person's requests in another's private row. If you
reset Overseerr and it gives a chosen account to someone else, Shortlist ignores your choice and says so
in the **Where requests are read from** panel. On the person's page, pick **Automatic**, then choose
their account again.

These tags are ignored and listed in that panel: one that fits nobody or two people, and one starting
with a number that is another account's Overseerr user ID. While Overseerr can't be read, a tag you
typed that starts with a number is ignored unless it is the number of the account you chose for that
person.

### Use my own tags

If you tag requests yourself in Radarr or Sonarr, open **Use my own tags** in the editor and give the
row a **Tag pattern** such as `req-{username}`. `{username}` is their Plex username and `{name}` their
name in Shortlist. Matching ignores case, and spaces count as dashes. **Check** shows who each matched
tag belongs to before you save. For a tag that fits no pattern, fill in **Tag on their requests in
Radarr/Sonarr** on the person's page. Overseerr's tags are still read too.

### Titles Shortlist requests for you

Titles with Shortlist's request tag, or filed by a dedicated **Request as** account, never count as
anyone's request. With **Server default**, Shortlist files as the API key's account, usually yours, so
those titles appear in your own Your requests row. Choose a dedicated user to keep them apart.

### Which requests show up

**Show titles that landed in the last** (default 90 days) drops older arrivals. 0 keeps every title
until they've watched it. A show counts as ready when the season they asked for has landed (from
Overseerr) or when it has episodes they haven't watched (from a tag). A title their Plex restrictions
hide stays out. A run's **How we picked** page lists every request under **What they asked for**, with
why it is or isn't in the row.

### How many titles it holds

**How many titles** goes up to 200 in each library, where other rows stop at 40. The same goes for a size you set
for one person. The templates start at 20. The first run after you raise it can take about 10 minutes longer.
With many long lists, it can take several runs before every title is in order.

### Updating as soon as a request lands

Each requests row has an **Update as soon as a request lands** switch, on by default. Every 5 minutes
Shortlist checks Overseerr for requests completed in the last 24 hours and runs the row for just those
people (**Runs** shows **A request landed**). It waits for 10 quiet minutes, at most 30. There is at
most one early run an hour, none while another run is queued or running, and none when the row is about
to run on schedule. Each costs about as much as a scheduled run of the row for those people. Safe mode
makes them dry runs.

A title that isn't on Plex yet, or whose season hasn't landed, gets up to 3 early runs within 24 hours,
then waits for the schedule. Requests known only from your own tags, and shows whose seasons arrive one
at a time, also wait for the schedule.

A requests row is [private like every per-person row](../reference/concepts.md#how-rows-stay-private). A
person's row is removed only on a night every request source was read in full. If Overseerr, Radarr or
Sonarr is down, every row stays as it was.

## From your watchlist rows

Choose **From your watchlist** as a row's kind, or start from the _From your watchlist_ template. Each
person gets a private row of the titles on their own Plex watchlist that are in your library and
unwatched, in watchlist order unless [Plex sorts the row](rows/how-a-row-is-filled.md#who-sorts-this-row). A person with nothing to show has no row. It can
[hold up to 200 titles](#how-many-titles-it-holds) in each library.

Shortlist reads your own watchlist and your Plex friends' watchlists from Plex. For someone it can't
read that way (their list is private, or they are a managed Home account), it reads through Overseerr, so
fill in its address and key under **Settings → Connections**. That person must have signed in to Overseerr
with Plex at least once, or they get no row. Accounts are matched
[the same way as for Your requests](#matching-people-to-overseerr-accounts). An account you chose for
someone is used only if it is a local Overseerr account or signed in with that person's own Plex account,
so nobody's watchlist reaches another person.

The row is rebuilt on every run, and again within minutes when a title on someone's watchlist arrives in your
libraries. A title their Plex restrictions hide stays out, and so does a
placeholder that plays a trailer instead of the film. A person's row is removed only on a run that read
their watchlist in full. If Overseerr is down, or every watchlist reads empty while two or more of those
people had a row, every row stays. For someone read through Overseerr, a plex.tv
failure makes their watchlist look empty, and their row is removed until the next run. The row is
[private like every per-person row](../reference/concepts.md#how-rows-stay-private).

## Titles from Plex Watchlists

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

People can ask for a title you don't have by adding it to their Plex Watchlist. Under **Settings → Requests → Basics**,
with **Find missing titles** on, turn on **Watchlist requests**. What they add then waits for you under **Asked for** on
the Requests page.

To send titles without your OK, tick **Titles someone asks for** under **What downloads without asking you?** and
choose which:

- **Only if Shortlist suggested it**: Shortlist showed it in the picks email or the **Titles to ask for** row, to them or to anyone else,
  before they added it. Others wait for you.
- **Anything they add**.

How it works:

- A waiting title leaves the Requests page once nobody has it on their Watchlist, unless a row asked for it too. One from a hidden list read through Overseerr
  stays until you reject it.
- Titles already on a Watchlist when you change either setting wait for you, until someone else adds the same title.
- If someone's list looked empty (a hidden one looks the same) and Shortlist had never read titles on it, up to 5 titles that appear on it at once count as just added. A longer list, or one read through Overseerr, waits for you.
- A title suggested to someone else waits for you if it was added while the list was hidden or couldn't be read, or if the list is read through Overseerr.
- Each person has a weekly limit (5 by default). A title waiting only for that says so on the Requests page. The per-run limit (`requests.max_per_run`) also caps
  what one check sends.
- Only the Watchlist counts. A title added just to one of someone's Plex **Lists** asks for nothing.
- A title outside **Limits for every title** waits for you too: a genre or tag under **Always ask me about these**, or
  another language with **Only these** under **Language**. The minimum rating, votes, year and **Wanted by at least** don't hold back a title someone asked for.
- A title Shortlist suggested goes where the row that found it sends its requests, with that row's folder and
  quality. Any other title follows your main settings.
- A title you declined, sent before, excluded in Radarr or Sonarr, or had on your server before is left out.
- **Pause all** and safe mode send nothing.
- Shortlist never changes anyone's Watchlist.

Other tools do this too: see [Plex Watchlist requests](../plex-watchlist-requests.md).

If your account has Plex Pass, Shortlist notices a title you or a Plex friend adds within seconds. It also reads
every list every 30 minutes by default. People who aren't your Plex friends are only checked at each of those
scheduled reads.

Shortlist reads your own list and your friends' lists from Plex, and others
through Overseerr if they have signed in to it. A hidden list looks the same as an empty one, and the Requests page names who it can't read. They can change this in Plex under
Privacy.

### Email people about their requests

Shortlist can send someone two emails about a title they added to their Watchlist: one when it gets their request, and
one with a **Watch on Plex** button when the title is in your libraries.

1. [Connect an email account](#connect-an-email-account), if you have none yet.
2. Switch on **Find missing titles** and [Watchlist requests](#titles-from-plex-watchlists).
   Then go to **Settings → Requests → Email** and choose **We got your request**.
3. Turn on **Email people when we get their request**.
4. Choose **Ready to watch** and turn on **Email them when it's ready to watch**.
5. Press **Save email**.

Once the row is on, the two switches are also under **Settings → Requests → Titles to ask for**.

- They don't need the picks email to be on.
- Everyone gets them, also while **Who gets it** says **Nobody yet**. With **Choose people**, only the people you ticked
  do. Someone whose email you switched off on their page, someone who stopped the emails and an account with an age
  limit get neither.
- An email waits until that person has added nothing for 30 seconds, so titles added together share one.
- The first email goes once the title is on the Requests page or sent. It says when a title may still need approval.
- The second goes as soon as the title is there, but each person gets at most one every 30 minutes. Titles that arrive
  in between share the next one.
- Nobody is told about a title you hide from them in Plex, or one in a library they can't open.
- Turning the row off leaves the emails on. Their switches stay on the card.

#### Change what these two say and how they look

Choose **We got your request** or **Ready to watch** on the Email page. For **We got your request** the preview shows
the newest title that person is still waiting for. For **Ready to watch** it shows the newest of theirs that arrived,
which can be one they can't open and are never sent. Without a title it shows a sample. **Send this to me** sends what
you see to your own address.

On **Words**, an empty **Subject**, **Headline**, **What happens next**, **What it says** or **Button** box uses the
standard words, shown in grey. An empty **Your message** or **Closing line** is left out. The
[names and formatting](#write-your-own-words) are those of the picks email, except that `{title}` is the title they
asked for, or the first of several, and `{titles}` is all of them.

On **Look**:

- **Standard** has the picks email's style, colours, image, scores and links, and **Ready to watch** has its genres
  too. To change them for all three emails, choose **Picks**.
- **Own template** draws this email from [a template of its own](#use-your-own-template). **Start from** copies in the
  Standard look or your picks template.

### See who asked

The **Who asked** tab on the Requests page shows what people added to their Watchlists over the last 30 days,
90 days or all time. For each person it counts the titles Shortlist showed them, the ones they added, how many
of those are now in your library and how many they watched. Below that are the 50 newest adds.

Titles that were on someone's Watchlist the first time Shortlist read it are not counted.

## Titles from AI rows

With **Also ask for titles you don't have** on, an [AI row with a new list on a schedule](ai.md#ai-rows-with-a-new-list-on-a-schedule) adds up to 10 titles a list
to the Requests page, where they wait for you. **Try it** shows them without adding them.

## Show them in Plex

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

This is the same idea as the titles to request in the [email](#email-people-their-picks), inside Plex. Each person
gets a row of films and shows your server doesn't have. Pressing play on one shows an 8-second clip that says how to
ask for it. Adding the title to their Plex Watchlist asks for it.

### Turn it on

Go to **Settings → Requests → Titles to ask for** and press **Turn on**. If Shortlist finds no folder it
shares with Plex, it [shows you what to add](#if-shortlist-finds-no-shared-folder) first.

Shortlist puts the clips in your largest film library and your largest TV library. Press **Change** to pick others,
or **None** to leave films or TV out. Turning it on also:

- turns on **Find missing titles** and [**Watchlist requests**](#titles-from-plex-watchlists) if they are off, with
  requests waiting for your approval
- adds a **Titles to ask for** row, or switches yours on
- makes a folder called `.shortlist-clips` and adds it to those libraries

If you have an AI connected, it starts choosing titles for each person straight away.
Clips are made for titles your rows found missing. If none has run yet, they are made after your rows run, and then
the new row is built.

**Turn on** stays unavailable while one of these is in the way:

- Safe mode is on. Remove `SHORTLIST_DRY_RUN` and restart Shortlist.
- Plex keeps deleted titles. In Plex, open Settings, Library, and switch on **Empty trash automatically after every
  scan**.

### If Shortlist finds no shared folder

Shortlist and Plex need one folder they can both open, and Shortlist must be able to write to it. The settings page
shows the line to add to Shortlist's Docker setup. In Docker Compose it goes under `volumes`:

```yaml
    volumes:
      - ./config:/config
      - /plexmedia:/plexmedia
```

If Plex also runs in Docker, copy the line Plex has for that folder instead. The left side is the folder on your
computer. Restart Shortlist, then press **Check again**. If Shortlist can already open the folder under
another name, enter it under **Shortlist can already open it under another name**.

To keep Shortlist out of your media, make an empty folder for the clips instead and add it to both Docker setups, with
the same path after the colon in each, such as `/home/me/clips:/clips`.

### Which titles they get

Each person gets titles your libraries don't have, with at least 300 votes on TMDB. They come from what that person's
own rows found, unless you [let AI find them](#let-ai-find-the-titles).

- Titles waiting for you on the Requests page come first, for the people whose rows wanted them. When someone adds one
  to their Watchlist, it is sent if your [Watchlist requests](#titles-from-plex-watchlists) setting allows it.
  Otherwise the Requests page shows whose Watchlist it is on. In a full row, a waiting title takes the place of
  the one that person has had longest.
- Titles outside **Limits for every title** aren't offered. **Rules for titles your rows find** don't apply, because the
  person asks for each one themselves. Nobody is offered a title you declined, one they blocked or one already on their Watchlist.
- The row can have its own limits, under **What goes in** in its editor: **Released between** and **Lowest rating
  (out of 10)**, which is TMDB's. A title outside them leaves the row the next time titles are chosen, and stays on the
  Requests page.
- **Recent releases**, in the row's editor, sets how much release date counts, towards newer or older titles. It follows
  [your server's setting](title-sources.md#how-often-rows-rebuild-already-watched-and-cost) until you change it there.
  After a change, everyone's titles are chosen again.
- With [an AI connected](ai.md), it picks the titles for each person and words the reasons. The further
  **Recent releases** leans, the more firmly it is told to prefer newer or older titles. With many people that can take
  half an hour, and the clips are made after it. A row filled before you connected the AI is chosen again once.
- **Tell the AI what to look for**, in the row's editor, says what kind of titles to pick first, for example "Award
  winners and big new shows. Nothing scary." A row can still hold others when too few fit. Leave it empty to go by what
  each person watches. After a change, everyone's titles are chosen again.

Titles are chosen every night, at 02:00 by default. To see a change sooner, run **Choose titles to ask for** under
**Activity → Jobs**, wait for **Make clips** to finish, then run the row.

### Let AI find the titles

**Where its titles come from**, in the row's editor, has three choices. The last two need [an AI](ai.md#connect-an-ai).

- **Titles your rows found**: what the person's other rows found that your server doesn't have.
- **Titles AI finds**: the AI searches TMDB for titles your server doesn't have, going by what each person watched and
  by **Tell the AI what to look for**. Use it when you want a kind of title your rows don't look for.
- **Both**: your rows' titles, and the AI looks for more when someone has few left.

The AI looks before titles are chosen each night, at most once every 3 days for each person, and only for people who are
short of films or of shows. Someone who can open both libraries is short of films when fewer films are left than half
their row holds, and the same for shows. With one library, it is fewer than the row holds. When **Recent releases**
prefers newer titles, someone with too few new titles left is short too, and when new ones are all that is missing the
AI looks only for those. With **Recent releases** at 50%, new means 16 years old or less. At 80%, it means 10 years old
or less. For a row whose **Released between** ends before that, every title counts, old or new. It gives up to 30 titles
at a time, and Shortlist checks each one on TMDB and against your libraries, your limits and your download apps. When
that leaves someone with enough, their row is chosen again that night. The search stops after 45 minutes, and whoever it
didn't get to is looked for the next night.

Looking for one person can use up to 150,000 tokens and 4 web searches with
[Exa, SearXNG or Keenable](ai.md#exa-searxng-or-keenable), if you use one of them. The row's editor shows how many tokens
have been used so far.

A title only the AI found stays on offer for 60 days. If you change what the AI should look for, the titles it found
are dropped and it looks again. Under **Suggested** on the Requests page, the reason for such a title ends with "found
by AI".

### What people see

Each person's row is private. The clips are ordinary items at the end of the library's A to Z, so anyone who can open
the library can come across them there or in search. They stay off the shelves, except that a very small library may
show one under Plex's own **Recently Added**. Kometa and other tools may add clips to their own collections. Someone
who can open neither library doesn't get the row, and neither do accounts with a Plex restriction profile.

With Plex Pass, a title's page also has the real trailer when Plex has one.

A title Agregarr already has a trailer for in the same library is not offered.

To avoid a row of one or two clips, turn on **Hide the row when it has too few titles** in the row's editor. A person
with fewer than that in a library doesn't see the row there until enough titles fit again. With 5 set, someone
who can open both libraries gets 5 films and 5 shows first, where there are enough, and the best of either fill the
rest of the row. The row has to hold at least 10 titles for that. In a full row, the titles held longest make room. It
is off by default.

A title leaves someone's row when they add it to their Watchlist or block it, when it is sent, declined or excluded
on the Requests page, when it arrives in your libraries, when a title waiting for you takes its place, or 14 days
after it was first offered. The row changes on its next run. Its clip goes within a few minutes once the title is
sent or asked for in Overseerr, or when the real one arrives, and Plex then shows that as usual. If Overseerr counts a
clip as a film you have, Shortlist sets the film back to not available there.
Shortlist deletes only clips it wrote: a file you put in a clip's place stays.

Plex counts a clip played to the end as watching the real film or show. Shortlist marks it unwatched again for
that person, usually within a minute, so the real title doesn't arrive already watched. It leaves the title
alone if they had watched it before, or if your libraries already have it. While a row run is going, the reset
waits for the run to end. The play stays if the person isn't on the Users page. It also stays if they played the
clip again before the reset or pressed **Mark as watched** on it, because Plex can't tell that from a real watch.

To change what the clip says, open **Change what the clip says** and fill in **First line** and **Second line**.
Clips already made change the next time clips are made.

<figure class="shot">
  <img src="{{ '/images/trailers.webp' | relative_url }}" width="928" height="561" loading="lazy"
       alt="The Titles to ask for settings: a picture of the clip, the libraries it goes in, and the Turn on button.">
  <figcaption><strong>Settings → Requests → Titles to ask for</strong> before it is turned on.</figcaption>
</figure>

### Turn it off

Press **Turn off and remove the clips**. The row disappears for everyone, and Shortlist removes every clip, takes the
folder out of your libraries and deletes it. Nobody's Watchlist is touched.

## Email people their picks

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

Shortlist can email each person a few films and shows they'd like. You choose how many of each kind, and **None** leaves
one out:

- **Titles ready to watch** come from that person's own rows, favouring the libraries they watched lately. **Watch on
  Plex** opens the title on your server, or the Plex app on a phone.
- **Titles to request** are ones your server doesn't have. The button opens the title's Plex page, where they add it to
  their Watchlist, or opens it in Overseerr.

Most titles also show their IMDb and Rotten Tomatoes scores, each a link. The email is off until you set it up, and
starts with three titles to request.

With **Picks** chosen, the settings sit in four tabs, **What's in it**, **Words**, **Look** and **Sending**, beside a
preview of one person's email.

1. Open **Settings → Requests → Email** and [connect the account](#connect-an-email-account) it sends from.
2. On **Sending**, choose **Who gets it** and **When**: **Every week**, **Every 2 weeks** or **First of the month**, at
   the **Time** you set. **Custom** takes a schedule of your own, like "tuesdays at 7pm" or a cron. It goes once a
   week at most.
3. On **What's in it**, [choose the titles](#choose-whats-in-it). For titles to request, turn on
   **Find missing titles** and choose **How they request one**. **Plex Watchlist** needs
   [**Watchlist requests**](#titles-from-plex-watchlists). **Overseerr** needs the **Web address of Overseerr** (or
   Jellyseerr or Seerr) that people can open away from your home.
4. Change the [words](#write-your-own-words) and [the look](#change-how-the-email-looks) if you like.
5. Press **Save email**, then **Send a test to me** on **Sending**. It goes to your own address: the **Email address**
   on your page under **Users**, or your Plex account's if that is empty. A part with nothing for you yet shows a
   sample title.
6. Turn on **Send people the email** and press **Save email**. If you chose **Choose people**, tick each person in the
   list under **Who gets it**.

**Skip people who have gone quiet**, on **Sending**, leaves out anyone who has watched nothing since the day of their
last email. It is off until you turn it on.

To send one at any other time, press **Send now…**, tick who gets it and confirm. It goes even while **Send people the
email** is off and to people who have gone quiet, but never to someone who pressed **Stop these emails**. It changes
nothing about the schedule. With **Skip people who have gone quiet** on, it counts as their last email. Nothing is sent
while **Pause all people** is on.

If the preview has no titles yet, your rows may not have run since you set this up. It says when the next run is, and
**Run rows now** starts one.

<figure class="shot">
  <img src="{{ '/images/email.webp' | relative_url }}" width="928" height="1802" loading="lazy"
       alt="The Email settings: the account it sends from, a card for each of the three emails, and the picks email's four tabs beside a preview of one person's email.">
  <figcaption><strong>Settings → Requests → Email</strong>, with a preview for one person.</figcaption>
</figure>

### Connect an email account

All three emails go from one account, at the top of **Settings → Requests → Email**. Under **Send from**, pick
**Gmail**, **Yahoo**, **iCloud**, **AOL** or **Other**. The first four need your address and an app password, which is a
separate password the provider makes for one app.

For Gmail:

1. Turn on 2-Step Verification on your Google account.
2. Pick **Gmail**, press **Open Gmail's page** and make an app password.
3. Enter your Gmail address, paste the 16 letters (spaces are fine) and press **Connect**.

For the others, press the button to the provider's page, then:

- Yahoo and AOL: choose **Create app password**.
- iCloud: sign in, then choose **App-Specific Passwords**.

For **Other**, type your address. Shortlist looks up the mail server in its own list, then in
[Mozilla's public list](https://autoconfig.thunderbird.net/), sending only the part after the @. If it finds
nothing, type the server, port, encryption and user name yourself.

Outlook and Hotmail no longer accept a password here, so use another account for now.

The account is saved only once it signs in. The page then says **Sending from** with your address. To replace or remove
it, press **Change**. **Disconnect** also turns every email off.

What to know:

- Addresses come from each Plex account. Shortlist reads them when it sends and never stores them. Someone with no address gets nothing, and the list says so.
- To send someone's email elsewhere, type it in **Email address** on their page under **Users**. For two people who share one Plex account, type up to 5 addresses with `;` or `,` between them: they get the same email, and each can see the other's address on it. Shortlist stores what you type. They still need to be on your Plex server, and an age limit on Plex still applies.
- Titles ready to watch leave out what the person has watched or started, anything they blocked, and anything they can no longer see on Plex. They never come from a row that is the same for everyone, or from **Your requests**, **From your watchlist** and **Titles to ask for** rows.
- Titles to request are ones that person's own rows wanted and couldn't find, with at least 300 votes. With **Only these** under **Language**, for everyone or on the row that found it, a title in another language is left out. A title you declined, excluded or deleted, one already asked for or on their Watchlist, and anything they blocked is left out.
- Titles to request that wait for you on the Requests page come first. The rest follow **Recent releases** under **Settings → Defaults → Refresh & variety**.
- The same person isn't sent the same title to watch, or the same title to request, again for 60 days.
- Accounts limited by age rating on Plex, or with a restriction profile, get nothing, because Shortlist has no age rating for a title you don't have.
- With an AI provider set, it picks the titles to request and writes one short line for each. It is sent their recent titles without their name.
- In Overseerr, its own approvals and limits decide what happens. After a sign-in it opens its home page, so the email tells people to tap **Request it** again. The **Who asked** tab counts only titles added to a Plex Watchlist.
- If there is nothing of one kind, that part is left out. If there is nothing at all, no email goes. In safe mode nothing is sent.
- Someone who wants to stop can reply, or use the [stop link](#let-people-stop-the-emails-themselves) if you set one up. To stop them yourself, untick them under **Who gets it**, or switch them off on their page under **Users**.

### Choose what's in it

On the **What's in it** tab:

- **Titles ready to watch** and **Titles to request** set the most of each.
- **Movies or shows** is **Both**, **Movies** or **Shows**.
- **At least one of each**, with **Both**, swaps the last title when a part would be all movies or all shows. It needs
  two or more titles in that part, and is off until you turn it on.
- **What it's about** adds a sentence or two about each title, from your library or from TMDB. A title with no such
  text, or whose text holds a link, goes without. The email is then set closer: a bigger poster, smaller words and
  buttons, and each of its two parts in a panel.
- **Why it was picked** and **Genres** show under each title. Both are on until you turn them off.
- **Movie or Show label** marks each title, in an email that holds both.
- **Scores and links** shows each title's IMDb score and its Rotten Tomatoes critics' score. Each opens that site. Titles
  ready to watch show the scores Plex has. Scores of titles to request come from MDBList, so add its free API key under
  **Settings → Connections**. Without it, those titles have the IMDb link and no scores.

**Titles ready to watch** follow each person's last 20 watched titles. A library that holds more of them gets more of
the places, and a show counts as one title however many episodes they watched. Someone with fewer than 5 watched titles
gets the first title of every row before the second of any, in the order on the **Rows** page.

The preview beside these settings doesn't ask Plex what a person can see, so it can show a title the email leaves out.
If Plex can't say what a person can see, their email goes without titles ready to watch that time, and the send's result
says how many people that was. If Plex can't be reached, or can't answer for three people in a row, the send stops and
says so. Check that Plex is running, then press **Send now…**.

### Write your own words

On the **Words** tab you can set the **Sender name**, **Subject**, **Inbox line** (what an inbox shows after the
subject), **Headline**, **Your message**, **How to watch**, **How to ask** and **Closing line**. Titles ready to watch
and titles to request each have a **Section title** and a **Button**, up to 60 characters. A section title you write
shows even when the email has only one part.

These names work in the subject, inbox line, headline and every message box:

| You type | Each person sees |
| --- | --- |
| `{user}` | [what emails call them](#what-emails-call-people) |
| `{title}` | their first pick |
| `{titles}` | their picks, like "Heat, Alien and 3 more" |
| `{date}` | the day it is sent, like Jan 8 |
| `{month}` | the month, like January |

Put `{date}` or `{title}` in the subject so that it changes with each email: Gmail can join emails with one subject and
hide the end of the later ones.

Turn off **Use standard words for empty boxes** to leave out the opening line that counts the titles, and the lines for
**How to watch** and **How to ask** while their boxes are empty.

The buttons above **Your message**, **How to watch**, **How to ask** and **Closing line** format the words you select.
You can also type the marks:

| You type | The email shows |
| --- | --- |
| `**new this week**` | bold |
| `*slowly*` | italic |
| `[our page](https://example.com)` | a link that says "our page" |
| `- ` at the start of a line | a list item |
| `1. ` at the start of a line, then `2. ` on the next | a numbered list |
| `# ` at the start of a line | a heading |
| a line of only links, such as `[Watch](https://example.com) [News](https://example.com/news)` | buttons |

Each line you type is its own paragraph. Anything else stays as you typed it, and nothing you type is read as HTML.

### What emails call people

All three emails use the same name for a person. [What people are called](people-and-sharing.md#what-people-are-called)
says which one, and how to choose it.

### Change how the email looks

On the **Look** tab. **Style** and the two button colours show with **Standard** chosen, and the image with both looks.

- **Style** is **Light** or **Dark**.
- **Watch button** and **Request button** set the two button colours. Left standard, the request button is grey beside
  titles ready to watch, and the main colour on its own.
- **Image** adds a banner or a logo, as JPG or PNG up to 8 MB. **Full width** puts it across the top. **Left**,
  **Centre** and **Right** show it as a logo above the headline. It travels inside each email, so it works even when
  Shortlist can't be opened from outside your home.
- **Web address of this image** is for the same image online, as an `https` address. The email then links to it.
  Replacing or removing the image clears it.

### Use your own template

On **Look**, choose **Own template** to change anything about the email's page. It starts out like the
Standard email you have on screen, and follows it until you change the template. **What's in it** and **Words** still
decide the titles and the text, and a button you type in a message box keeps the **Watch button** colour. The subject
and the plain-text copy stay as they are.

To change it with AI, [connect one](ai.md#connect-an-ai), type what you want under **Tell the AI what to change**, such
as "Bigger posters and blue headings", and press **Change with AI**. It can take a few minutes, and **Undo** puts back the
template from before. The AI is sent your template, never your people or what they watch.

To change it yourself, edit the **HTML**:

- **Insert a value** lists every value you can use, with what it holds.
- **Versions** goes back to an earlier template. The last 10 you replaced are kept.
- **Start from Standard** begins again. On the other two emails, press **Standard** or **Your picks template** under
  **Start from**.

A mistake shows under the box with its line, and **Save email** is off until you fix it. Press **Send this to me**
under the preview and open the email in the mail apps your people use: each one draws a page differently.

<!-- {% raw %} -->

A value goes in double braces, and `{% for %}` repeats a part for each title:

```html
<h1>{{ headline }}</h1>
{% for t in ready %}
  <p>
    <img src="{{ t.poster }}" width="96" alt="">
    <b>{{ t.title }}</b> {{ t.why }}
    <a href="{{ t.link }}">{{ t.button }}</a>
  </p>
{% endfor %}
```

- `ready` holds the titles to watch and `ask` the ones to request. `{% for t in ready[0:1] %}` takes the first one and
  `{% for t in ready[1:] %}` the rest.
- `{% if ask %}` … `{% endif %}` shows a part only when there is something in it. Either list can be empty.
- In **We got your request**, `ask` holds the titles they asked for and `ready` is empty. In **Ready to watch**, `ready`
  holds the titles that arrived and `ask` is empty.
- `{{ banner }}` is your image's address, for an `<img>`.
- Put quotes around every value inside a tag, as above.
- Write styles in each tag's own `style`, except the ones for phones below. Mail apps drop scripts, and many drop web
  fonts.
- Without `{{ stop_link }}`, the [stop link](#let-people-stop-the-emails-themselves) is added at the end.

For a title to watch, `{{ t.link }}` opens it on your server. On a phone that page asks for a sign-in, so add a second
button that goes to `{{ t.phone_link }}` and opens the Plex app. **Start from Standard** has both. In a template of your
own, put this in the `<head>`:

```html
<style>
  @media (max-width: 480px) {
    .computer { display: none !important; }
    .phone { display: inline-block !important; }
  }
</style>
```

Then use two buttons, with your other styles on both:

```html
<a class="computer" href="{{ t.link }}" style="display:inline-block">{{ t.button }}</a>
<a class="phone" href="{{ t.phone_link }}" style="display:none;mso-hide:all">{{ t.button }}</a>
```

<!-- {% endraw %} -->

If your template can't be filled in for someone, they get the Standard email and the Jobs page says so.

### Let people stop the emails themselves

If Shortlist can be opened from outside your home, fill in **Web address of Shortlist** under **Settings → Requests
→ Email**, such as `https://shortlist.example.com`. Open it on your phone with Wi-Fi off to check that it works. Each email then
ends with a **Stop these emails** link. It opens a page with one button, and pressing it switches off every email to
that person, also the ones [about their requests](#email-people-about-their-requests). **Who gets it** then says **Stopped it themselves**, and you can tick them again. With an `https` address, mail
apps can also offer their own unsubscribe button.

If a sign-in proxy sits in front of Shortlist, let `/api/email/stop` through it.

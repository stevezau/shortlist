---
title: "Reference: how Shortlist decides things"
description: What "already watched" means, watched vs finished, why the owner sees every row, how a pick is chosen, and how rows are kept private.
heading: How Shortlist decides things
---

## Watched titles (and why one can still be recommended)

Shortlist excludes what someone has already watched. Each run reads every person's complete watched
set from your Plex server.

Titles marked as watched count, as well as titles played.

A title marked watched after the last run stays eligible until the next run reads again. See
[Troubleshooting](../guides/troubleshooting.md) for how to refresh on demand with **Activity → Jobs →
Sync watch history** (`POST /api/report/sync`), which writes nothing to Plex.

### What "already watched" means for a show

A movie is watched the moment it is played. For a show, Plex reports how many episodes a person has
watched, and `recommendations.watched_pct` decides how that is read:

| Cap | What it excludes | A show they're 2 episodes into |
| --- | --- | --- |
| `0.0` (default) | Every show they have started: at least one watched episode. This is Plex's own answer. | Excluded |
| above `0.0` | A ceiling on finished titles: at most that share of the row may be things they have completed. Unwatched titles still come first, unless the row has another order. The titles the row's suggestions start from are still left out. | Allowed (it isn't finished) |

A show also counts as started when none of its episodes in the library are watched but Plex still
records the show as played. That happens when the watched episodes are deleted. To make the show count as unstarted again, use **Mark as unwatched** on the whole
series in Plex. Unmarking episodes one at a time leaves the show's play count behind.

For the cap, a show is finished when its watched episodes reach `max(3, 15%)` of its episodes, or all of
them when it has fewer than three. If a row at 0% is too strict, set the cap above 0.

To lead a row with rewatches, turn on **Watch it again** on the row. That row is built from the
person's own finished titles. A series counts as finished there once
80% of its episodes are watched. The row skips anything they finished
within its cooldown (30 days by default). **Only series they haven't started** matters only on a row
whose cap is above 0%.

### Watched vs finished

The dashboard reports both. **Watched** is Plex's own flag: a film played, or a series with at least
one finished episode or a play Plex still records. **Finished** is a film played, or a series with every
episode watched. A series counts as watched from its first episode, so read Watched together with Finished. Lists
sort by Watched.

Shortlist uses four thresholds for a series:

| Where | Bar for a series | Question it answers |
| --- | --- | --- |
| Dashboard `watched` | 1 episode (Plex's own) | Did they start it? |
| Recommendation engine | `max(3, 15%)` episodes, or all of them | Are they engaged enough not to re-recommend it? |
| Watch it again row | 80% of its episodes | May it be shown to them again? |
| Dashboard `finished` | every episode | Did they see it out? |

## Why you see everyone's rows (and the watching account)

If you own the server, the **Recommended shelf** inside each library shows you every person's row, not
just yours. This is a Plex limitation: rows are hidden with each person's share filter, and the
owner has none. Your own **Home screen** is unaffected:
nobody else's row lands there.

**Users → You see everyone's rows** (`/watching-account`) offers three ways to deal with it:

1. **Take the rows off the Recommended shelf.** Everyone still gets their row on their Home screen, and
   nobody, including you, sees anyone else's. You lose the row inside Movies and TV Shows. One click.
2. **Leave it as it is.** **Dismiss** hides the alert and the note on Users.
3. **Use a watching account.** You move your watching to a separate account, keep the Recommended shelf and stop seeing everyone
   else's rows. Create a Plex Home user (Plex → Settings → Home → Add user), share the same libraries
   with it, and Shortlist copies your watch history across so its picks are right from the first run.

### What "copies your watch history" means exactly

The new account ends up matching yours:

- Per episode. A series you are 400 episodes into arrives 400 episodes in, and no further.
- Rewatch counts. A film you have seen three times arrives at three.
- Part-watched films and episodes land at the same position and show up in Continue Watching.
- It removes as well as adds. Anything watched on the target that you have not watched is
  un-marked, so the target ends up matching you. The web UI previews the removals by title and
  requires you to acknowledge them before the real run.
- It can be undone, unless that account cannot see all of your libraries. The target's complete
  state is saved before the first write, and **Undo** restores it, counts and positions
  included. If a library is unreadable for that account, the saved state cannot be complete and Undo is
  refused. The preview says so before you agree.
- Your own account is never written to. The copy uses only the target account's token.

Afterwards Shortlist re-reads the target and reports what did not land.

### Why copied watches keep their dates

Plex stamps every copied watch with today's date. Shortlist keeps the real dates, which its picks
depend on:

- Shortlist records the true watch date of each copied title, and every "how recently?" check uses it.
  If the new account watches that title again, the next watch sync takes the new date.
- Your play log is copied onto the new account with its original timestamps, per episode. These
  entries count as watches for recommendations. They are left out of how often your rows get
  watched, because nobody pressed play on a Shortlist row.
- Writes go oldest first. The dates can't be replicated, but the order can, and Continue Watching and
  "recently watched" sort on that order.

## How a pick is chosen (and why a row can be short)

Every candidate carries an affinity from 0 to 1: how strongly the source that produced it vouched for
it. A title several sources found keeps the strongest measured value.

- TMDB's `/recommendations` and `/similar` lists set it from which list suggested the title and how near
  the top it sat (`/recommendations` is worth more, and both decay down their list). It is then lowered,
  by up to half, the more of the title's genres the watched title doesn't have.
- `tmdb_discover`, `trakt` and your AI provider's own web search have no ranking of their own, so their
  titles sit at a neutral `1.0`.
- Similar titles in your library sets it from how near the title is among the 20 closest to the watched title, from 1.0
  down to 0.5. It is then lowered for genres the watched title doesn't have, as TMDB's lists are.
- A title that Exa, SearXNG or Keenable search found for a particular watched title, and that TMDB's
  lists did not suggest, gets the same genre lowering against that watched title, then 0.7 of the result.
- A title from a seasonal row's season or an AI row's theme, which neither TMDB's lists nor web search
  scored, sits between 0.5 and 1.0, by how far it stays inside the genres the person watches most.

The ranking score multiplies:

- the number of watched titles that suggested it, plus one
- its TMDB rating (5 when it has none)
- one plus the weight of the strongest of those watched titles (how much and how recently it was watched)
- its affinity

so a well-rated but distant title doesn't beat an obviously similar one. Four
[settings](settings.md#key-recommendations-recency) then adjust the score:

- Release date (`recommendations.recency`, on by default at 0.5): older titles score lower, or higher
  with a negative value.
- Avoid genres they skip (`recommendations.genre_avoidance`, off by default): lowers, by up to half, a title in
  genres the person watches less often than your libraries offer them.
- Franchise (`recommendations.franchise`, off by default): lifts, by up to half, a film in the same TMDB
  collection as one they watched.
- Cast (`recommendations.cast`, off by default): lifts, by up to half, a title that shares top-billed
  cast with what they watched.

Each source also gets a fair share of the titles that go forward, so one source cannot crowd out the rest.

A row is allowed to come up short. Every time it is built, refreshed or topped up, it leaves out titles
with an affinity under 0.35. A title that another source, a season or a theme also names is kept. The run
log says when a row comes up short and names the closest rejected title.

Each delivered pick records its sources and affinity (returned by `GET /api/users/{id}/rows` and the run detail),
and the UI shows them under the title, for example "suggested by TMDB, loosely related". At DEBUG, the
run log prints every pick with its seed, source and affinity.

For the four-step build of a row and where AI comes in, see [AI and cost](../guides/ai.md).

## How rows stay private

Each row is a Plex collection labelled `shortlist_<userslug>`. Every other account's share filter gets
exclusions for that label, merged into its existing share filter and never rebuilt, so only the row's
owner sees it. On a server with many people, [group labels](#group-labels) keep those filters short. If you
have set conditions of your own on an account's share filter (a content rating, or a label allow-list), Shortlist joins its exclusion to them with **and**,
so both apply. Shortlist also picks only titles that person can see, checking as them, so an allow-list
gives a row of the titles it admits and a narrow one gives a short row.

A run delivers rows unpromoted, merges all the exclusions, and only then promotes rows onto Home.
A collection is listed in the library's Collections tab, even unpromoted, for anyone whose filter
doesn't exclude it. So before it builds anything, a run merges the exclusions for each row it may be about to
create, a person's first or a new shared one. If plex.tv is failing at that point, the run tries again as soon as the
row is written, and the privacy step at the end of the run is the last chance. What is left is the few seconds between
Plex creating the row and storing its label, when nothing can hide it. An account that has only just joined your server is the
exception: see [When someone new joins](../guides/people-and-sharing.md#when-someone-new-joins). Rows Plex cannot hide
(the wrong media type for their library, or one that appears during the run without its label) are removed
first, and again just before the share filters are updated.

Every row also carries a constant `shortlist` label (Plex stores it title-cased, as `Shortlist`). It
hides nothing. Use it to tell Agregarr (_Exclude from Ordering (Plex Label)_) or Kometa to skip all
Shortlist rows in one entry. Existing rows pick it up the next time they are built.

Before Shortlist first edits an account's filters it saves them. **Uninstall** takes Shortlist's entries
out of each filter and leaves the rest. Plex Media Server **1.43.2.10687 or newer** is required, because older builds ignore
the label exclusion.

After writing the filters, a run looks at the Home screen of one account of each type (shared friend, managed
user) to see whether Plex is hiding the rows. It is a spot check: it reports a problem on the Privacy page and
doesn't take rows down. The page also shows the filter plex.tv holds for each account.

### Group labels

On a server with many shared people, one exclusion per person makes every share filter long. Group labels
keep filters short. Each person gets
a code, and each of their rows carries group labels that spell it. An account's filter excludes the
labels that differ from its own code, so any row with another person's code is hidden from it. On most
accounts a filter holds only a few group exclusions, however many people there are.

The exclusion for each person stays in an account's filter until Shortlist has
confirmed that Plex hides rows from that account with the group exclusions alone. It checks this on one run
and removes the person exclusions on a later run. If a private row is still visible after a removal, the exclusions go back and the run logs an
error. An account keeps one exclusion per person when Shortlist can't safely trim it. Examples are an account
left alone (see
[Leaving someone's Plex sharing alone](../guides/people-and-sharing.md#leaving-someones-plex-sharing-alone)),
an account with a restriction profile, an account whose share filter has an allow list (a label or content
rating), and an account Shortlist can't read or write.

When a run that writes to Plex has an account whose group exclusions haven't been checked yet, it creates a
collection titled "Shortlist privacy check" followed by a code, uses it to test the hiding, and removes it.
You may see it in Plex's Collections tab while a run is in progress. The audit log lists it as "Privacy check".

Set `privacy.group_labels` to `off` to go back to one exclusion per person. See
[Settings](settings.md#key-privacy-group-labels).

## Why shelf order is set from the bottom up

Moving rows around one at a time eventually makes Plex stop applying moves. So Shortlist sends every
row to the end of the shelf in your wanted order. This repositions every row on that shelf, including
other tools' rows. Their order relative to each other is preserved. See
[Row placement](../guides/rows/placement.md).

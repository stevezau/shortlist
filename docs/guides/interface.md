---
title: The web interface
description: What every page in the Shortlist web interface does, and what each number on the dashboard means.
heading: The web interface
updated: 2026-12-26
---

The sidebar has Dashboard, Rows, Users, Privacy, Runs, Requests, Activity and Settings. The activity
indicator shows running, queued and recent background work. The bell holds notifications and actions
that need you. The screenshots use sample accounts and titles.

The button at the top of the sidebar folds it down to icons, and Shortlist remembers the choice in this
browser. Help & docs, Have an issue?, Star on GitHub and Buy me a coffee are icons at its foot.

After you update Shortlist, the next page you open shows **What's new**, the release notes since you
last read them. Close it and it stays closed until the next release.

## Dashboard

- A status strip across the top shows **Last run**, **Next run**, **Privacy** and **Plex**. **Last
  run** sums up the night's scheduled runs when more than one ran.
- When an account has a Plex restriction profile (or a filter Plex fails on) that Shortlist can't
  hide rows from, a one-line callout under the strip names it.
- Below that is the impact report: what Shortlist delivered versus what people watched, for a window
  you choose (7, 30 or 90 days, or all time; 30 by default). **Watched from rows** shows its change
  against the previous equal period.
- Beside the window selector, **Sync now** refreshes the numbers. **Watch sync** appears there only
  when live watch tracking is down or hasn't started.
- Before the first run, a first-run panel replaces the report, with **Run now** and **Dry run first**.
  A dry run writes nothing to Plex.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-dashboard.webp' | relative_url }}"><img src="{{ '/images/preview-dashboard.webp' | relative_url }}" alt="The dashboard with the Last run, Next run, Privacy and Plex status strip and the Impact report" loading="lazy"></a></figure>
</div>

[What each figure means](#reading-the-dashboard) is at the bottom of this page.

## Rows

Create, edit and reorder your rows. The list shows each row with a collage of its posters, who sees
it and how it differs from the defaults. The switch turns a row on or off, **Run now** runs it, and
the overflow menu holds Edit, Runs, Rename on Plex, and Remove or delete. See
[Rows and templates](rows.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-rows.webp' | relative_url }}"><img src="{{ '/images/preview-rows.webp' | relative_url }}" alt="The Rows list, each row with a poster collage, an on/off switch, Run now and an overflow menu" loading="lazy"></a></figure>
</div>

The row editor is one page, described in [Rows and templates](rows.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-row-editor.webp' | relative_url }}"><img src="{{ '/images/preview-row-editor.webp' | relative_url }}" alt="The row editor with a jump list, the Live on Plex strip and the save bar" loading="lazy"></a></figure>
</div>

## Users

Everyone the server is shared with, plus you. Turn people on, off or paused, set per-person
overrides, and see who Plex restricts. Shortlist never changes a Plex restriction profile. See
[People and sharing](people-and-sharing.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-users.webp' | relative_url }}"><img src="{{ '/images/preview-users.webp' | relative_url }}" alt="Users roster with On, Paused and Off states, Restricted pills and a Privacy column" loading="lazy"></a></figure>
</div>

## Privacy

The page opens with an enforcement panel: **Plex was applying the share filters when last checked**, **Plex is
ignoring the share filter**, or a note that Plex hasn't been checked recently. **Verify now** starts
a run of every row to measure again.

Under it, a who-sees-what grid lists each Plex account against the rows, read live from plex.tv,
accounts with a problem first. Each account gets one verdict: "Sees it", "Rule stored, not applied",
"Rule refused by Plex", "Left alone" or "Not checked". **Read again** in the page header re-reads
plex.tv.

The **Policy** panel holds **Disabled people see no rows at all**. It saves as you flip it and updates everyone's
share filters straight away.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-privacy.webp' | relative_url }}"><img src="{{ '/images/preview-privacy.webp' | relative_url }}" alt="The Privacy page with its enforcement panel, a who-sees-what grid of Plex accounts and the Policy panel" loading="lazy"></a></figure>
</div>

## Runs

A run's page opens on its rows, each with what happened for every person. The summary strip includes
**Privacy**: how many accounts the run could confirm hid every row that wasn't theirs. Accounts it
couldn't check (such as a PIN-protected account with a restriction profile), accounts whose share
filter couldn't be saved, and accounts you left alone are never counted as hiding. They are named
under the count.

- **Not fully measured**: the run didn't record those accounts.
- **OK · N warnings**: the run finished but left an account able to see other people's rows. The
  callout names the accounts.
- **Not measured**: a dry run, which writes no share filters to measure.
- **Failed**: the run failed.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-run-live.webp' | relative_url }}"><img src="{{ '/images/preview-run-live.webp' | relative_url }}" alt="A run's summary strip with Privacy and each person's progress" loading="lazy"></a></figure>
</div>

While a run is going, the page shows who it is working on and who is done. Open a person to see
their steps (watch history, candidates, AI, writing to Plex) and what a Plex write is changing.
The **Log** tab streams every step as it happens and follows the newest line until you scroll up or
turn **Follow** off. A reload replays it. Warnings and errors appear in the same log, highlighted (errors
also under the **Errors** filter), when the run finishes or on a reload. Per-person diffs are grouped
by row, then library ("added X to Movies, Y to TV Shows"), each library showing its ranked picks.
Errors have copy-for-GitHub buttons, and the page shows LLM token usage.

### How we picked

Open a person and click **How we picked** to read the pipeline for them, per library:

1. The watch history they started from.
2. Every candidate source's query and what it returned. Each title is tagged with whether it made
   the shortlist or why it fell out (already watched, not in your libraries, lost the ranking cut).
3. How the shortlist was ordered: the code score plus the two fair-share passes.
4. What was delivered, and why.

The AI web-search card shows the exact Exa queries and the prompt the model searched from. It marks
each proposed title kept or dropped, or struck through when it matched no real title. Long lists of
returned titles expand in place.

To block a title a row searched from, select **Edit titles**, then **Block title**. A failed change shows an error and **Try again**.

A person with too little history to search from gets the same page, showing the highest-rated titles
from the server as their fallback. If their rows are set to skip instead (see
[Rows → People without enough watch history](rows/how-a-row-is-filled.md#people-without-enough-watch-history)),
it shows why no row was built and how many titles they have watched so far.

## Requests

The approval inbox for titles your picks wanted but the library doesn't have. **Send** approves a
title to Radarr or Sonarr, **Reject** stops it coming back, and **Dismiss** removes it for now. See
[Requests](requests.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-requests.webp' | relative_url }}"><img src="{{ '/images/preview-requests.webp' | relative_url }}" alt="Requests with direct Send, Dismiss and Reject actions" loading="lazy"></a></figure>
</div>

## Activity

One page with five tabs: **Jobs**, **Job history**, **Log**, **Changes on Plex** and **Errors**.

### Jobs

Every background job, one per line: its name, how the last run went, when the next one fires (or
**Not scheduled**), and a button.

**Upkeep** holds the jobs you start yourself, each with a **Run** button:

| Job                              | What it does                                    |
| -------------------------------- | ----------------------------------------------- |
| **Sync people from Plex**        | Pull the roster from plex.tv and Tautulli       |
| **Sync watch history**           | Re-read everyone's watched set                  |
| **Check and fix rows on Plex**   | Preview, then fix, rows left on the wrong shelf |
| **Privacy sync**                 | Re-merge every share filter                     |
| **Back up the database**         | Write a backup to `/config/backups`             |
| **Clear out old records**        | Drop run history past the limit you set         |
| **Pick new row themes**          | Give AI rows set to Explore their next theme    |
| **Show and hide rows for today** | Apply each row's day schedule and seasons       |

A tag on the line says what a job changes on your server: **Can delete** on the row check and on the
jobs that remove a row no share filter can hide, **Changes Plex** on the others that write, **Deletes data** on the one that removes
Shortlist's own old records. Untagged jobs only read, or only touch Shortlist's own records.

**Automatic** holds the jobs Shortlist queues for itself when something changes: removing a disabled
person's rows, hiding a paused one's, tidying up after a row edit. They have no button.

Open a job for its settings (the frequency picker on scheduled jobs, backup retention and the restore
list), what the last run reported, and **Previous runs**. See [Schedules](schedules.md).

### Job history

Every job run, newest first, filterable by All, In flight or Failed. Open a row for what the job was
asked to do, what came back, how long it took, and the error if it failed.

A failed job is retried and survives a container restart. If it finally gives up, it reaches the
notification bell.

### Log

What this instance has been doing, with a level filter (this level and louder), a text filter, live
follow, **Copy**, and **Download .zip** for attaching to a bug report. Tokens, API keys and passwords
are stripped before anything reaches the page or the zip, but nicknames are not. See
[what leaves your server](troubleshooting.md#start-here-have-an-issue). The file keeps the last 10
files of 10 MB and always records at DEBUG, whatever the console level in Settings → System.

### Changes on Plex

The audit trail of every write Shortlist made to your server, newest first, with a filter and a Real
or Dry run mode on each line.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-activity.webp' | relative_url }}"><img src="{{ '/images/preview-activity.webp' | relative_url }}" alt="The Activity page on its Changes on Plex tab, listing each write to Plex with a Real or Dry run mode" loading="lazy"></a></figure>
</div>

### Errors

Errors from outside a run, newest first: a people sync that would not remove anyone, a theme that could not be
written, a backup restore or a request pass that failed. The bell's "errors in the last day" alert opens this tab.
A run's own errors are on the Runs page, and a job that gave up is on **Job history**.

### How long history is kept

**Clear run history** on the Runs page permanently deletes the run list and step-by-step logs. Your
Plex rows, saved picks and watched-pick counts are kept, and new plays still count. Shortlist keeps
delivered titles and audiences separately from run history.

If delivery history is missing or its timing can't be verified, run the affected rows again to
record their delivered titles and resume matching new watches. Existing watched-pick counts are kept.

Set how long each history is kept in Settings → System:

- **Runs kept** (three months by default) covers the browsable run detail and finished jobs in
  **Job history**. The newest job of each kind is always kept.
- AI rows set to Explore keep each person's last six past themes. Older ones are deleted by **Clear out
  old records**, and deleting a row or removing a person deletes the themes written for them. Themes
  you built yourself, and drafts never used, are kept.
- **Change log kept** covers the record of what Shortlist changed on Plex and in these settings. It
  defaults to **Forever**.

Two other records have their own rules:

- **Play history** (what was played and when, for every account on your server, including people who are
  switched off) is kept for six months, or as long as **Runs kept** if that is longer. Watch history
  copied to your watching account is kept.
- **Picks** are never removed by age. They are deleted when you remove someone who has left your server,
  or clear a deleted row's history on the Dashboard.
- **Cached posters** go once nothing has used them for 30 days (text) or 400 days (AI). Uploaded images are never
  removed.

The nightly **Clear out old records** job applies these limits. Current row membership and watch tracking
are unaffected.

## Settings

Four tabs: **Connections**, **Defaults**, **Requests** and **System**, each with its own address
(`/settings/connections` and so on). The search box finds a setting by name. Every connection can be
re-tested in place. Switching tabs keeps unfinished edits. See
[Finding and saving settings](../reference/settings.md#finding-and-saving-settings) for what each
tab holds.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-settings.webp' | relative_url }}"><img src="{{ '/images/preview-settings.webp' | relative_url }}" alt="Settings with Connections, Defaults, Requests and System tabs and a search box" loading="lazy"></a></figure>
</div>

Each row's run schedule lives in that row's editor. See [Schedules](schedules.md).

## Reading the dashboard

Dashboard figures cover the window selected at the top (30 days by default). A pick can be credited only while
its row still shows it, so counting every pick ever delivered would measure how long Shortlist has been
installed.

**Watched from rows** is the picks people started in the window, with the number delivered beside it
("· 100 delivered"). The two counts don't form a fraction such as "41 of 100": watches are counted by when they
happened, deliveries by when the pick was made. A pick delivered last month and watched this week
counts, as long as the row was still showing it.

A watch is credited only when the title was in one of that person's rows at the time. Shortlist
matches the play's time against the recorded delivery and audience, even if the play arrives after a
later rebuild. A title a row swapped out before they watched it doesn't count. Once credited, a pick
stays credited, and finishing a series months later upgrades it from started to finished.

**Finished** is the picks they saw out: a film played, or a series with every episode watched. A
series counts as watched from its first finished episode, so TV rows look better than movie rows on Watched
alone. Read Watched with Finished. A big Watched with a small Finished means people are sampling.

Under the figure, a line says what became of the rest: "N gave up part-way" for picks started and
abandoned, and "N still going" for picks in progress. Each appears only when it isn't zero. Plex's
watched flag can't tell an unopened pick from one abandoned after three minutes, so Shortlist tracks
it live. A film counts as given up after 24 hours with no play, and the clock restarts if they come
back. A series is never counted as given up.

Giving up counts only what Shortlist saw happen live, so it starts empty and fills in once watch
tracking is running. Titles not played since then are in neither count.

**People watching** is how many people watched at least one title from their rows in the window, out
of everyone currently enabled. It counts people, where **Watched from rows** counts titles.

**Average time to watch** is the average days from a title first being recommended to first being watched,
over titles first watched in the window. A dash means nothing has been watched yet.

Each person counts from their first pick, so viewing from before they had a row is left out, and
people with no picks yet aren't counted. The dashboard shows what people watched from their rows. It can't show that a row caused the watch.

**Who's watching** has a **By person / By row** switch, and the page remembers your choice in this
browser. It shows counts, sorted by watched, with the finished count beside each. People and rows with
nothing in the window fold away behind a disclosure, and so do rows you have since deleted. Their
picks still count in the totals above.

A deleted row's picks are history, so they stay by default. To remove them (a throwaway test
row, say), expand the disclosure and choose **Delete their history**. That permanently removes those
picks from every total that counts them, here and on each person's page, and can't be undone. Rows
that still exist are never affected.

**Requests** shows on one line how many titles were sent to be
downloaded in the window, how many of those were watched since, and how many await approval, with
links to **Review** and the **Send log**. A figure that is zero is left out.

**Worth a look** at the bottom of the page lists what isn't working: people who got picks and watched
none, rows that delivered 20 or more picks and landed nothing (one line per row, across libraries),
and requested titles nobody has watched. It hides itself when there is nothing to show.

**Most watched** is a shelf of posters: the titles with the most watchers in the window, each with its
rank and the faces of a few people who watched it. Hover for the watcher count.

**Recently watched** lists the newest watches. Each line shows the poster and title, whether it was
**Watched** (a film), **Started** or **Finished** (a series), the person, the row it came from, and
how long ago. Older watches are on each person's page.

**Watches per week** always shows the last 16 weeks, whatever window is selected. The solid part of
each column is what got finished and the faded part is what is still going. A past week's solid part
can grow later, when someone finishes a series they started back then.

---
title: The web interface
description: What every page in the Shortlist web interface does, and what each number on the dashboard means.
heading: The web interface
updated: 2026-12-26
---

The screenshots use sample accounts and titles. The bell at the top holds notifications and actions that
need you. After an update, **What's new** shows the release notes once.

## Dashboard

- The status strip shows **Last run**, **Next run**, **Privacy** and **Plex**.
- When Shortlist can't hide rows from an account, a callout under the strip names it.
- The impact report compares what Shortlist delivered with what people watched, over 7, 30 (the default)
  or 90 days, or all time. **Sync now** refreshes the numbers.
- Before the first run you get **Run now** and **Dry run first** instead. A dry run writes nothing to Plex.
- After the first run, **Get more from Shortlist** lists things still to set up. **Hide** removes one and
  **Hide all** removes the card. It goes away when everything listed is done.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-dashboard.webp' | relative_url }}"><img src="{{ '/images/preview-dashboard.webp' | relative_url }}" alt="The dashboard with the Last run, Next run, Privacy and Plex status strip and the Impact report" loading="lazy"></a></figure>
</div>

[What each figure means](#reading-the-dashboard) is at the bottom of this page.

## Rows

Create, edit, reorder, run and switch your rows on or off. See [Rows and templates](rows.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-rows.webp' | relative_url }}"><img src="{{ '/images/preview-rows.webp' | relative_url }}" alt="The Rows list, each row with a poster collage, an on/off switch, Run now and an overflow menu" loading="lazy"></a></figure>
</div>

The [row editor](rows.md#editing-a-row):

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-row-editor.webp' | relative_url }}"><img src="{{ '/images/preview-row-editor.webp' | relative_url }}" alt="The row editor with its section menu across the top and the on/off switch, Rename on Plex and Run now beside the row's name" loading="lazy"></a></figure>
</div>

## Users

Turn people on, off or paused, set per-person overrides, and see who Plex restricts. See
[People and sharing](people-and-sharing.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-users.webp' | relative_url }}"><img src="{{ '/images/preview-users.webp' | relative_url }}" alt="Users roster with each person's titles watched, rows, picks watched, last run and on/off switch" loading="lazy"></a></figure>
</div>

## Privacy

The panel at the top says whether **Plex was applying the share filters when last checked**, **Plex is
ignoring the share filter**, or it was **Not checked recently**. **Verify now** runs every row, then checks
the Home screen as one shared and one managed account, but not the Collections tab or Related shelves.

**Who sees what** is read live from plex.tv (**Read again** re-reads it). Accounts with anything to report
are listed, problems first. Accounts that hide every other person's row are counted on one line; press
**Show them** to see their names. Open an account to see each row:
"Own", "Hidden", "Sees it", "Rule stored, not applied", "Rule refused by Plex", "Left alone" or "Not
checked".

Under **Policy**, **Disabled people see no rows at all** saves as you flip it and updates everyone's share
filters.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-privacy.webp' | relative_url }}"><img src="{{ '/images/preview-privacy.webp' | relative_url }}" alt="The Privacy page with its enforcement panel, a who-sees-what grid of Plex accounts and the Policy panel" loading="lazy"></a></figure>
</div>

## Library

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

Search your own library by title, person, genre or description, or have your AI look further and make a weekly row from
what it picks. See [Search your library](title-sources.md#search-your-library).

## Runs

**Run selected rows** rebuilds only the rows you choose. Its **Dry run** button shows what would change and writes
nothing to Plex.

If a run failed, or some of its people or rows did, a line above the list says when and links to it. It goes once a
later run rebuilds the same rows for the same people, or when you press **Dismiss**. That also clears the bell's alert
and covers any earlier failed run. The runs stay in the list.

A finished run with several people opens on **Rows**, one line for each row in the run. Open a row to see who got
it, or a shared row to see its titles. **People** shows one person at a time: their titles in order, what is new, and
**How we picked** for the reasons. Click a title for its TMDB, IMDb and Trakt links. A run still going opens on
**People**, with failures first and then whoever it is working on.

In the summary strip:

- **Result** says **OK**, **Failed**, or **OK, N warnings** when the run finished but left an account able
  to see other people's rows.
- **Privacy** counts the accounts the run could confirm hid every row that wasn't theirs. Accounts it
  couldn't check, couldn't save, or that you left alone aren't counted, and are named underneath. **Not
  measured** means a dry run or a run that never checked. **Not fully measured** means some of the check is
  missing.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-run-live.webp' | relative_url }}"><img src="{{ '/images/preview-run-live.webp' | relative_url }}" alt="A finished run with its summary strip and one line for each row it built" loading="lazy"></a></figure>
</div>

While a run is going you can open a person to see each step and their rows so far. The panel at the top counts the
people done, in progress and waiting, and says how long the last successful run of the same people and rows took. The **Log**
tab streams the run; warnings and errors appear there when the run finishes or you reload. Errors have
copy-for-GitHub buttons.

### How we picked

Open a person and click **How we picked**. Each library leads with what was delivered and why. The steps
behind it are folded, with what each found in its heading: the watches Shortlist started from, what each
source returned and why each title made it or fell out, and how the list was ordered. The AI web search
shows the searches and the prompt.

To stop one of those watches shaping their picks, open the watched step, select **Edit titles**, then
**Block title**.

## Requests

Titles your picks wanted but the library doesn't have. **Send** passes one to Radarr, Sonarr or Overseerr,
**Reject** stops it coming back, and **Dismiss** removes it for now. See [Requests](requests.md).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-requests.webp' | relative_url }}"><img src="{{ '/images/preview-requests.webp' | relative_url }}" alt="Requests with direct Send, Dismiss and Reject actions" loading="lazy"></a></figure>
</div>

## Activity

Five tabs: **Jobs**, **Job history**, **Log**, **Changes on Plex** and **Errors**.

### Jobs

Every background job, with when it last ran and when the next one is due. Open a job for what it changes,
its frequency and previous runs, and for backups and restore. [Schedules](schedules.md) says what the timed
jobs do.

If jobs have failed and not succeeded since, a line at the top says how many. **See what failed** lists them
and **Dismiss** clears the line and the bell's alert.

**Upkeep** holds the jobs you can start yourself:

| Job                              | What it does                                    |
| -------------------------------- | ----------------------------------------------- |
| **Sync people from Plex**        | Pull the roster from plex.tv and Tautulli       |
| **Sync watch history**           | Re-read everyone's watched set                  |
| **Check and fix rows on Plex**   | Preview, then fix, rows left on the wrong shelf |
| **Privacy sync**                 | Re-merge every share filter                     |
| **Index your libraries**         | Read changed libraries and their scores, and work out which titles are alike |
| **Read Plex Watchlists**         | Read everyone's Watchlist, and request titles if you chose that |
| **Suggest changes to rows**      | Check how rows are used                         |
| **Choose titles to ask for**     | Pick titles for the **Titles to ask for** row, with the AI if you have one, then make their clips |
| **Send the picks email**          | Send the email to whoever is due one            |
| **Remove finished movie nights** | Delete movie nights that are over               |
| **Back up the database**         | Write a backup to `/config/backups`             |
| **Clear out old records**        | Drop run history past the limit you set         |
| **Pick new row themes**          | Give Explore rows their next theme and scheduled AI rows a new list |
| **Show and hide rows for today** | Apply each row's day schedule and seasons       |

**Other background work** holds the jobs Shortlist queues itself, such as removing a disabled person's
rows.

### Job history

Every job run, newest first. Open one to see its result or error. A failed job is retried, even after a
restart, and reaches the notification bell if it gives up.

### Log

Shortlist's own log. **Download .zip** to attach it to a bug report. Tokens, API keys and passwords are
stripped, but people's names are not: see [what leaves your server](troubleshooting.md#start-here-have-an-issue).
The log file always records full detail, whatever level you set in Settings → System.

### Changes on Plex

Every write Shortlist made to your server, newest first, with dry runs marked. Uninstall previews are left
out. Select a line to see the recorded change.

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-activity.webp' | relative_url }}"><img src="{{ '/images/preview-activity.webp' | relative_url }}" alt="The Activity page on its Changes on Plex tab, listing each write to Plex" loading="lazy"></a></figure>
</div>

### Errors

Errors from outside a run, such as a failed backup restore or people sync. A run's own errors are on the
Runs page. **Clear errors** hides every error up to the newest one listed, here and in
the notification bell. Nothing is deleted. **Show cleared errors** brings back the ones you cleared.

### How long history is kept

**Clear run history** on the Runs page permanently deletes the run list and logs. Your Plex rows, saved
picks and watched counts are kept. If delivery history is missing, run the affected rows again so new
watches can be matched.

In Settings → System:

- **Runs kept** (three months by default) covers run detail and **Job history**. The newest job of each
  kind is always kept.
- **Change log kept** covers what Shortlist changed on Plex and in settings. It defaults to **Forever**.

The nightly **Clear out old records** job applies these, and:

- Play history for every account, including people switched off, is kept for six months, or as long as
  **Runs kept** if that is longer. Watch history copied to your watching account is kept.
- Picks are never removed by age, only when you remove someone who has left your server or clear a deleted
  row's history on the Dashboard.
- AI rows set to Explore keep each person's last six past themes. Themes you built, and unused drafts, stay.
- Unused text posters go after 30 days and AI posters after 400. Uploads are never removed.

## Settings

Four tabs: **Connections**, **Defaults**, **Requests** and **System**, plus a search box. **Requests** has its own menu:
How it works, Basics, Which titles, Download options, Email and Titles to ask for. See
[Finding and saving settings](../reference/settings.md#finding-and-saving-settings).

<div class="preview-gallery">
  <figure><a href="{{ '/images/preview-settings.webp' | relative_url }}"><img src="{{ '/images/preview-settings.webp' | relative_url }}" alt="Settings tabs and a search box" loading="lazy"></a></figure>
</div>

## Reading the dashboard

Figures cover the window selected at the top (30 days by default).

A watch is credited only when the title was in one of that person's rows at the time. A title swapped out
before they watched it doesn't count. Once credited, a pick stays credited, and finishing a series later
upgrades it from started to finished.

- **Watched from rows** is picks started in the window. Under it is the share of everything enabled people
  watched in Plex that had been in one of their rows, then how many more or fewer titles they watched from rows
  than in the period before.
- **Finished** is picks seen out: a film played, or a series with every episode watched. A series counts as
  watched from its first finished episode, so read the two together.
- Under Finished, "gave up part-way" counts films started and left for 24 hours, and "still going" counts
  picks in progress. A series is never counted as given up. Only plays Shortlist saw live count, so this
  starts empty.
- **People watching from rows** is how many enabled people watched at least one title from a row.
- **Typical time to watch** is the days from a title joining someone's row to them first watching it. Half of the
  titles took longer and half took less. A title that left the row and came back counts from its return. Shared
  rows aren't included.

People with no picks yet aren't counted, and viewing from before someone had a row is left out. The
dashboard can't show that a row caused a watch.

**Who's watching** switches between **By person** and **By row**. Deleted rows fold away but still count in
the totals. To drop a throwaway test row's picks, expand it and choose **Delete their history**. That
removes them from every total and can't be undone.

The chart under the figures follows the window: **Watches per day** for 7 and 30 days, **Watches per week**
for 90 days, and weeks or months for all time. Days start at midnight in the server's time zone (`TZ`). A past bar's finished part can grow
when someone finishes a series.

**Most watched from your rows** is the titles the most people watched in the window, with the row or rows each
came from. A long window changes slowly, because a new title has to catch up with weeks of watching.

**Recently watched** is titles watched from a row, newest first by that person's latest play. A series started
months ago moves back to the top when they play another episode.

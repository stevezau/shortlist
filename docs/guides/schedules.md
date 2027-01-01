---
title: "Schedules and runs"
description: Every row runs on its own schedule. How to set it, how to write a custom one, and which background jobs matter.
heading: Schedules and runs
updated: 2027-01-01
---

## Schedules

**Activity → Jobs** lists every timed job with its next run. Open a job to change its frequency. Under it,
**Rows** lists the row schedules. Change a row's schedule in the row editor.

Jobs you can tune:

- **Sync watch history** re-reads what everyone has watched. Un-marking a title in Plex takes effect on the
  next sync, and any credit it gave a pick is withdrawn.
- **Privacy sync** (every 30 minutes) updates every account's share filter. It also runs
  [when someone new joins](people-and-sharing.md#when-someone-new-joins) your server. It builds no rows.
- **Check and fix rows on Plex** (05:45) repairs rows left on the wrong shelf. You can set it to **Off**;
  **Run** still works.
- **Show and hide rows for today** (midnight, and when you change a row's days or seasons) puts each row on
  or off Plex's shelves. A hidden row keeps its titles.
- **Pick new row themes** (01:30) gives each person on an AI row set to Explore their next theme. You can
  set it to **Off**. See [AI and cost](ai.md).
- **Choose titles to ask for** (02:00) picks titles for each person's
  [Titles to ask for row](requests.md#show-them-in-plex), with your AI if you have one, then makes their clips. If the row
  lets [AI find the titles](requests.md#let-ai-find-the-titles), it looks for them first. While Plex is
  down it waits.

Shortlist also checks Overseerr every 5 minutes for rows with **Update as soon as a request lands** on. See
[Your requests rows](requests.md#your-requests-rows).

## Row schedules

Open a row (Rows → Edit) and set its **Schedule**: **Nightly** or **Weekly** (pick a time), **Custom**, or
**Off** to run it only by hand. New rows, and the row a new install starts with, run at 03:30 server time.
To skip a person, pause them.

- A row run that falls due while Shortlist is busy starts when it can, and isn't queued twice.
- Other jobs that are more than 30 seconds late are skipped, and the bell shows "A scheduled job didn't
  run".
- A run due while Shortlist was stopped is not replayed.
- A scheduled run that fails outright, usually because Plex is down, starts again once Plex answers. That happens at
  most twice, and only within 8 hours of when it started.

Schedule your auto-updater for after your rows finish. If the container restarts during a scheduled run,
Shortlist runs it once more for the people it hadn't reached (**Resumed after a restart** on Runs). It
doesn't do this for runs you started by hand or runs over 20 hours old, and shared rows wait for the next
full run. Rows that were built but not yet on Home are shown once share filters are updated (**Show rows a
restart left hidden** on Jobs). If a filter can't be written, nothing is shown, and it keeps trying for
about two hours.

### Refresh after a watch

Under a row's **Schedule**, turn on **Refresh when someone watches** to change it soon after someone in its
audience finishes something. It is off by default.

- **When they finish**: a film, an episode, the last episode they had left of a season, or of a whole show.
- **Genres**: any, only the ones you pick, or all except the ones you pick.
- **From**: the libraries this row uses, ones you choose, or any library.
- **Only if it was in this row**: a title from anywhere else changes nothing.
- **At most once every**: 10 minutes, 1 hour, 6 hours or a day. An AI row with a new list on a schedule starts at 12 hours. A shared row can refresh at most once an
  hour, so a quick change doesn't point to who watched.

On a row with both films and shows, a film updates only the film libraries and a show only the show libraries.
AI rows with a new list on a schedule, and rows named after a watched title update both, because one watch changes the whole row.

A refresh changes only the titles, order and name of rows already in Plex. **Last refreshes** lists what each
one did.

### Writing a custom schedule

Every **Custom** schedule box takes either:

- **Plain English**: `every 30 minutes`, `every 4 hours`, `every 4 hours at 17 past`, `hourly`,
  `nightly at 3:30am`, `daily at 21:15`, `mondays at 9pm`, `weekdays at 6am`, `weekends at 10am`,
  `every night at 3am`. After `every evening` or `every night`, a time up to 12 needs `am` or `pm`. An
  interval must divide evenly into the hour or day, so `every 45 minutes` and `every 7 hours` are refused.
- **A five-field cron expression** (minute, hour, day of month, month, day of week): `0 */6 * * *` is every
  six hours, `0 4 * * 1` is Mondays at 4am, `0 4 * * sat-sun` is weekends at 4am. If you set both a day of
  the month and a day of the week, it runs on either.

The line underneath shows what it will do. Nothing saves until it parses. Times are in the server's time
zone.

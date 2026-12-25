---
title: "Schedules and runs"
description: Every row runs on its own schedule. How to set it, how to write a custom one, and which background jobs matter.
heading: Schedules and runs
---

## Schedules

**Activity → Jobs** lists every timed job with its next run. Open a job to change its frequency.
Underneath, **Rows** lists the rows that build on a schedule, grouped by the cron they share. Rows
that share a cron are one trigger. Edit a row's schedule in the row editor.

Jobs you can tune:

- **Sync watch history** re-reads every person's watched titles in every library. A run's own
  history top-up does the same, so Run now sees the same thing. Un-marking a title takes effect on
  the next sync: it leaves the person's watched set and any credit it gave a pick is withdrawn.
  Sweeping a library that has disappeared from your server runs weekly instead.
- **Privacy sync** runs every 30 minutes by default. It re-merges every account's share filter and
  builds, delivers and promotes nothing. Someone you have just shared your server with stops seeing
  other people's rows within half an hour. A pass that changes nothing takes seconds and doesn't
  appear under **Recent** in the header's activity menu. One that fails, changes something, or was started by a setting you changed does.
- **Check and fix rows on Plex** runs nightly at 05:45, after the rows build and the privacy pass. It
  repairs rows left on the wrong shelf. Its frequency picker offers **Off**, and **Run** works by hand
  with the schedule off.
- **Show and hide rows for today** runs at midnight by default, and again whenever you change which
  days or seasons a row appears in. It puts each row on or off Plex's shelves to match its day
  schedule and seasons. A hidden row keeps its titles, so it comes back without being rebuilt, and
  everybody's share filters are re-merged before anything is shown.
- **Pick new row themes** runs daily at 01:30 by default. It gives each person on an AI row set to
  Explore their next theme and changes nothing on Plex. Its frequency picker offers **Off** too. The other jobs can't be switched off.
  See [AI and cost](ai.md).

Shortlist also checks Overseerr every 5 minutes for rows with **Update as soon as a request lands**
on. That check has no schedule to set. See [Your requests rows](requests.md#your-requests-rows).

## Row schedules

Every row runs on its own schedule. Open a row (Rows → edit) and set its **Schedule**: **Nightly**
or **Weekly** (pick a run time), **Custom** for anything else, or **Off** to run that row only by
hand. New rows default to nightly at 03:30 server time. To skip a person entirely, pause them on
their detail page.

- A row run starts when it can, even if Shortlist was busy when it fell due.
- A row run whose schedule comes round again while one is still waiting to start is not queued twice.
- Other jobs on Jobs that start more than 30 seconds late are skipped until their next time, and the
  bell shows "A scheduled job didn't run".
- A run that was due while Shortlist was stopped is not replayed.

If the container restarts part-way through a scheduled run (Watchtower replacing it, a host reboot),
Shortlist starts one resumed run for the people the run never reached, on the same rows. It shows on
Runs as **Resumed after a restart**. It happens once. Runs you started by hand and runs more than 20
hours old are not resumed, and shared rows rebuild on the next full run. Schedule your auto-updater
for after your rows finish.

A run can also restart after it built rows and before it put them on Home. Shortlist then updates
everyone's share filters and shows those people's rows, for any run that wrote to Plex. This is
**Show rows a restart left hidden** on Jobs. If a share filter can't be written, nothing is shown, and the job
keeps trying for about two hours.

### Writing a custom schedule

Every **Custom** schedule box in Shortlist (a row's schedule, and the watch-history, user-sync and
backup pickers on Jobs) takes either form:

- **Plain English**: `every 30 minutes`, `every 4 hours`, `every 4 hours at 17 past`, `hourly`,
  `nightly at 3:30am`, `daily at 21:15`, `mondays at 9pm`, `weekdays at 6am`, `weekends at 10am`, `every night at 3am`. After `every evening` or `every
  night`, a time up to 12 needs `am` or `pm`. An interval has to divide
  evenly into the hour (minutes) or the day (hours), so `every 45 minutes` and `every 7 hours` are not accepted.
- **A cron expression** with five fields: minute, hour, day-of-month, month, day-of-week. `0 */6 * * *` is every six hours; `0 4 * * 1` is Mondays at 4am; `0 4 * * sat-sun`
  is weekends at 4am. As in standard cron, when you set both a day of the month and a day of the week,
  it runs on either: `0 4 1 * 1` is every Monday and the 1st of every month.

Whichever you type, the line underneath shows what it will do and what gets saved. Nothing saves
until it parses. Times use the server's time zone.

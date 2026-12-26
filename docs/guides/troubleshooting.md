---
title: "Troubleshooting and backups"
description: The common failures and what causes them, plus what Shortlist backs up and what it can't restore.
heading: Troubleshooting and backups
---

## Start here: "Have an issue?"

**Have an issue?** in the sidebar runs 22 read-only checks against your own server. For most problems
below it names the cause: which library refused someone's token, which setting applied, why a row is
short, whether Plex matches what Shortlist delivered. It changes nothing.

If someone can see a row or watch history that isn't theirs, don't open a public issue.
[Report it privately](https://github.com/stevezau/shortlist/security/policy).

- The checks are off until you switch them on, and they switch themselves off after 24 hours. They
  read share filters and per-person tokens, so they stay closed when you aren't debugging. Filing a
  bug doesn't need them on. Attaching the diagnostics does.
- Each card at the top runs every check that question needs. Answers stack up on the page, so you
  can copy them all into one report.
- Every check has a **Copy for support** button, and the text it will copy is shown on screen first.
  A check that fails to run offers its failure to copy instead.
- The last section opens a pre-filled GitHub issue and gives you the full diagnostic to attach, as a
  paste or as a file when a chat app would truncate it.

Masked in the report, in every log file and in a run's **Copy for GitHub issue**: passwords, Plex
tokens, API keys, e-mail addresses, IP addresses and your server's machine id. A URL keeps only its scheme and port (`https://<host>:32400`).

Kept: library, row and title names, error messages, counts, timings, settings values, migration
state and Plex usernames. Replace usernames yourself before posting if you'd rather not publish them. A username that is an
e-mail address is masked, but the short name made from it (as in `shortlist_<name>`) still spells it out, so replace that too.

Nicknames are not masked in the log files. If a row template uses `{user}`, every delivery line
carries the nickname:

```
delivery:deliver - jsmith: delivered 'Picked for Dad' to 'Movies' (20 items, label shortlist_jsmith)
```

**Activity → Log → Download .zip** is the same log files with the same filtering. Logs are free text, so skim the
report before posting it anywhere public.

To get a report from someone else, send them to `/issue`: switch the checks on, type the title,
press Copy.

## Troubleshooting

### Shortlist can't reach Plex

You see "Shortlist could not reach Plex at …" on a run, or on the Plex card under Settings → Connections.
Shortlist tries the server address from where it runs, which in Docker is inside the container, not your
desktop. Change the address under Settings → Connections, then press **Test**. The usual causes:

- `localhost` or `127.0.0.1`. Inside a container that is the container itself, even when Plex is on the
  same machine. On Docker Desktop (Windows or Mac) use `http://host.docker.internal:32400`. On Linux use
  the machine's own network address, such as `http://192.168.1.10:32400`.
- An address ending in `.plex.direct` that starts with your public IP. It only works while your internet
  connection is up and your public IP is unchanged, so an outage or router restart can break it. Use an
  address on your own network instead.
- `https://` with an IP address or hostname. Plex's certificate only covers its own `.plex.direct` name,
  so use `http://` for anything else. If Plex has **Settings → Network → Secure connections** set to
  _Required_, it refuses plain `http://`. Set it to _Preferred_.
- The wrong port. Plex listens on `32400` unless you mapped it to something else.
- "… sent Shortlist on to …". The address you saved redirected to a second address, and the second one
  failed. The message names both.

To check an address from where Shortlist runs, ask the container (swap in your container's name and the
address): `docker exec shortlist curl -s http://192.168.1.10:32400/identity`. A line of XML means
Shortlist can reach it. An error means the container can't, whatever a browser on your desktop says.

### Runs are slow on a big TV library

A smart collection in Plex can add several seconds to every row change in a TV library with tens of thousands of episodes. Shortlist names the collection on the run page and in a notification when it finds one.

To fix it, open the smart collection in Plex Web, edit it, and change its rule **Episode Unwatched** to **Unwatched Episodes**. It keeps the same shows. If Kometa made the collection, change `episode_unplayed: true` to `unplayed_episodes: true` in your Kometa config instead, or Kometa puts the old rule back.

Plex re-checks every smart collection in a library after each change to any collection. A rule on episodes makes that check read every episode, so on a large library each check takes seconds. The same rule on shows is much cheaper.

### A run says "skipped" and no collections were made

A skip always comes from configuration, and the run page says which. The two common ones:

- Every enabled row is a shared row, so there is no per-person row to build for anybody. Add one under
  Rows.
- A shared row can't reach its threshold. It is built only from titles several people have watched, so
  it needs at least 2 enabled users with viewing in common and skips below that. Make it a per-person
  row if you want one person to get it.

### A person says they can see someone else's row

Work down this list:

1. Check they aren't badged **Sharing untouched** in Users. That means you asked Shortlist to leave their
   Plex account alone, so it writes no exclusions for them. Turn **Manage their Plex sharing settings**
   back on for them.
2. Run Shortlist again (Run now). Every run re-merges the exclusions into each account's share filters. A filter
   may hold group exclusions instead of one per person, which is normal (see
   [Group labels](../reference/concepts.md#group-labels)).
3. Check whether the share was edited by hand in plex.tv. Shortlist re-merges but never deletes filter
   conditions it didn't add.
4. Confirm Plex Media Server is 1.43.2.10687 or newer. Older builds ignore the exclusion.

### Rows not appearing for anyone

Promoted rows land in Plex's hub order, so people may need to scroll or pin the row with "Manage Home
Screen" on their client. Press **Check and fix rows on Plex** (Activity → Jobs) to confirm the rows are
where they should be.

### A row is missing and you didn't switch it off

A row set to **Only on these days** is hidden on the other days. Check its **Hidden today** badge on the
Rows page. See [Show a row only on some days](rows/placement.md#show-a-row-only-on-some-days).

A new row is also skipped for a person while another of their rows still has its name in that library. The log
names both, and the run says so when the person got nothing else. Give one of the two rows a different name.

### Rows sit at the bottom of the Recommended shelf and never move

Open the row's **Placement** and check what it is anchored to. A collection you anchor to must be on one
of the library's own Plex shelves: in Plex, open the library → **Manage Recommendations**. If that
collection has every toggle off, turn one on or pick another anchor. Plex's own rows, such as "Recently
Added", always work. A row set to **Don't place this row** also stays at the bottom. Until you fix it,
Shortlist leaves the rows where they are.

To see the library and anchor, search **Activity → Log** for `hub order`. The change log records it at
`/api/events/log?scope=run.hub_unplaced` after a nightly run, or `?scope=shelf.unplaced` after **Check and
fix rows on Plex**.

A row that hasn't been built in that library yet sits there too, and the log says there is nothing to
place yet. Run it once. See [Row placement](rows/placement.md#row-placement-recommended-shelf).

### Rows keep drifting to the bottom of the Recommended shelf

Something else on your server is reordering that shelf. It is one server-wide list, and any tool that
manages it (Kometa, Agregarr, Plex-Meta-Manager) moves Shortlist's rows along with everything else.
Shortlist puts its rows back only [after a run and once a night](rows/placement.md#row-placement-recommended-shelf).
If the other tool runs more often than that, or right after, it wins and the rows move back.

When the same row has to be put back three or more times in a day, a **"Something else is reordering your
shelf"** alert appears in the bell. There are two ways out. Pick by which tool you want in charge:

1. Tell the other tool to leave Shortlist's collections alone. Look for a per-collection "active" or
   "managed" switch or an exclusion list, and exclude everything labeled `shortlist_*`. In Agregarr that
   is `shortlist` in **Settings → General → Exclude from Ordering (Plex Label)** (see
   [If you also run Agregarr](rows/placement.md#if-you-also-run-agregarr)). Exclude by label or pattern
   if you can. A per-collection exclusion has to be redone for every Plex user you add, because each one
   creates a new row the other tool will find.
2. Let the other tool own the shelf. Go to Settings → Defaults → Row placement and turn off **Let
   Shortlist order the Recommended shelf**. Shortlist stops touching the order. Rows are still built,
   delivered and kept private.

### A watched title keeps getting recommended

Run the **"They keep seeing something they've watched"** check on the Have an issue? page. It names the
cause. The three causes, most common first:

1. Shortlist has no watched record for that person at all. This is usually a library that has never been
   readable with their token, and it looks identical to someone who watches nothing. The check says which
   library.
2. You're looking at the wrong account. Watched state in Plex is per person, so a title ticked off on your
   account says nothing about theirs.
3. Timing. The watched set is read per run, so a title marked watched after the last run stays eligible
   until the next one. **Activity → Jobs → Sync watch history** re-reads everyone's set immediately and
   writes nothing to Plex. Any run after that drops the title. A row also re-picks its titles only on a
   rebuild night (every 8 days by default), so a change can take until then to show. The **Next refresh of
   each row** check gives the date.

A show you have only started already counts as watched for a row left at 0%, so two episodes in is enough
to keep it out. See
[what "already watched" means for a show](../reference/concepts.md#what-already-watched-means-for-a-show).

### The log says watch dates are ahead of this host's clock

Shortlist ignores a watch date more than a day ahead of the clock on the machine it runs on, and logs
"more than a day ahead of this host's clock". It logs once per library, and once each for watch state and play
history, until Shortlist restarts. A title with such a date still counts as watched but has no watch date, and a
play-history entry with one is skipped. Check that this machine's clock matches the Plex server's, then run
**Activity → Jobs → Sync watch history**.

### A run is cut off when the container stops

When Shortlist is asked to stop, it tells any run to stop too. The run finishes the people it is working on, updates
share filters and then ends, which usually takes longer than the 10 seconds Docker waits before it kills a container.
Give it more time with `stop_grace_period: 2m` under the service in your compose file, or `--stop-timeout 120` on
`docker run`. A scheduled run that was cut short is finished after the next start.

### Everything broke, get me out

Settings → System → Danger zone → **Uninstall** removes Shortlist's entries from every user's
share filters, keeping your own, and deletes every shortlist-labeled collection. Kometa's and other tools'
collections are never touched.

### Did anything drift out of sync?

Settings → System → **Plex audit** lists every shortlist-labeled collection read from
Plex and flags any whose person or row no longer exists in Shortlist.

## Backups

Shortlist copies its whole database to `/config/backups` nightly at 3 AM by default (Activity → Jobs
→ Back up the database), before every upgrade and before any restore. It keeps the newest 10, or the
number you choose there. The copy made before the latest upgrade is also kept for 7 days, even when
that number is 1 or 2.

A backup holds settings and connections, rows and their audiences, the people Shortlist tracks, run
history and each run's picks, the request inbox, and the copies of each person's original Plex share
filters that Uninstall reads. Those copies are the only record of how your server's sharing
looked before Shortlist touched it. Everything else you could rebuild by hand.

- A restore takes effect when you restart the container. Shortlist saves a copy of the current
  database, then swaps the backup in as it starts. Until then it keeps running on the current
  database, and Back up the database shows that a restore is waiting, with a button to cancel it. A
  restore still waiting a day later is dropped.
- Restoring also restores who could see which rows. If you have narrowed a shared row's audience
  since the backup, restoring widens it again and those people see the row after the next run.
  Shortlist warns you before and after, but doesn't undo it. Check Rows before restarting.
- If the backup before an upgrade can't be written, Shortlist doesn't start the upgrade, leaves the
  database unchanged and says why in the container log. Free some disk space or fix the permissions
  on the config folder, then restart.
- Older backups are removed before an upgrade only once the upgrade has succeeded. If it keeps failing,
  Shortlist keeps the first and the newest copy it took before upgrading that version, and no copies
  between them.
- A backup made by a newer Shortlist can't be restored. Update Shortlist, then restore it.
- Restoring a backup disconnects [single sign-on](single-sign-on.md), removes the API token and disconnects every
  AI assistant. Sign in with Plex, then set up again whichever of the three you use.
- Backups sit beside the database in the `/config` volume. They survive recreating the container but
  not losing the volume. Copy them off the host if that matters to you.

### Go back to an older version

An older version can't read the database after an upgrade. Put the old database back before you start
it. Shortlist 1.18.1 and earlier, started on the upgraded database, back it up and crash at every
restart, keep only 10 backups and so delete the copy you need.

1. Copy the `pre-migration` file dated when you upgraded (the earliest, if there are several) out of
   `/config/backups` to somewhere safe.
2. Stop the container.
3. Copy that file over `/config/shortlist.db`.
4. Delete `/config/shortlist.db-wal` and `/config/shortlist.db-shm`.
5. Start the older version.

Versions after 1.18.1 refuse a newer database at start and change nothing in it. To stay on the newer
one, start it again.
- `/config/secret.key` is not in a backup. It encrypts your Plex token, AI keys and the other passwords and
  keys you saved, so restoring a database without that same file leaves them unreadable and you have to re-enter them.
  Keep a copy of it alongside your backups.

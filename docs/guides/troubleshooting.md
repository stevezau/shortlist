---
title: "Troubleshooting and backups"
description: The common failures and what causes them, plus what Shortlist backs up and what it can't restore.
heading: Troubleshooting and backups
---

## Start here: "Have an issue?"

**Have an issue?** in the sidebar runs read-only checks against your own server. Pick the problem you have. For
most problems below it names the cause. It changes nothing.

In the [`:dev` image](../getting-started.md#release-channels) until the next release: with an AI connected, you can also
describe the problem there in your own words, and [Ask Shortlist](ai.md#ask-shortlist) looks for the cause.

If someone can see a row or watch history that isn't theirs, don't open a public issue.
[Report it privately](https://github.com/stevezau/shortlist/security/policy).

- The checks are off until you use one, and switch off again after 24 hours. If the page shows **Switch on the
  checks**, select it first.
- Every check has a **Copy for support** button. The last section opens a pre-filled GitHub issue and
  gives you the full diagnostic to attach.
- To get a report from someone else, send them to `/issue` to press **Copy the summary** at the bottom.

Masked in the report, in every log file and in a run's **Copy for GitHub issue**: passwords, Plex tokens,
API keys, e-mail addresses, IP addresses and your server's machine id. A URL keeps only its scheme and
port (`https://<host>:32400`).

Kept: library, row and title names, error messages, counts, timings, settings and Plex usernames.
Replace usernames yourself if you'd rather not publish them, including the short form in labels like
`shortlist_<name>`, which still shows when the username is a masked e-mail address.

Names are not masked in the log files. If a row name uses `{user}`, the lines that name the row carry the name
[on their rows](people-and-sharing.md#what-people-are-called), which can be their nickname:

```
delivery:deliver - jsmith: delivered 'Picked for Dad' to 'Movies' (20 items, label shortlist_jsmith)
```

**Activity → Log → Download .zip** is the same log files with the same filtering. Skim them before
posting anywhere public.

## Troubleshooting

### Shortlist can't reach Plex

You see "Shortlist could not reach Plex at …" on a run, or on the Plex card under Settings → Connections.
Shortlist connects from where it runs (in Docker, inside the container). Change the address on that card,
then press **Test**. The usual causes:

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

### You reinstalled or replaced Plex

A reinstalled Plex is a new server to Shortlist, so it refuses the new address. Sign in to Plex on the new server,
then in Shortlist go to **Settings → System → Danger zone** and choose **Connect a replacement…**. The same Plex
account must own both servers. You see what is missing on the new server before you connect it, and Shortlist saves
a backup first. Your rows, people, settings and watch history stay, and the rows are built on the next run.

- Give the libraries on the new server the same names as before.
- Share the new server with your people again in Plex.
- A row is switched off if none of its libraries has a match on the new server.
- The [Titles to ask for](requests.md#show-them-in-plex) row is turned off. Turn it on again.
- If the old server is still running and has Shortlist's rows, [uninstall](../faq.md#what-if-i-uninstall) first.
  Uninstalling switches every row off, so turn them on under **Rows** after connecting.
- Posters in older run history may stay blank.
- If the old server ever comes back, delete its old Shortlist collections there by hand.

If you restored Plex from a backup and it is still the same server, you only need to change its address under
**Settings → Connections**.

### Runs are slow on a big TV library

A smart collection with a rule on episodes can add several seconds to every row change in a large TV
library. Shortlist names it on the run page and in a notification.

To fix it, edit the smart collection in Plex Web and change its rule **Episode Unwatched** to
**Unwatched Episodes**. It keeps the same shows. If Kometa made the collection, change
`episode_unplayed: true` to `unplayed_episodes: true` in your Kometa config instead, or Kometa puts the
old rule back.

### A run says "skipped" and no collections were made

The run page says why. The two common causes:

- Every enabled row is a shared row, so there is no per-person row to build. Add one under Rows.
- A shared row can't reach its threshold. It is built only from titles several people have watched, so it
  needs at least 2 enabled users with viewing in common. Make it a per-person row if you want one person
  to get it.

### A person says they can see someone else's row

Work down this list:

1. Check Users doesn't say **Sharing untouched** under their name. That means Shortlist leaves their Plex
   account alone and hides nothing from them. Turn **Manage their Plex sharing settings** back on.
2. Press **Run now**. Every run re-merges each account's share filter. A filter may hold group exclusions
   instead of one per person, which is normal (see
   [Group labels](../reference/concepts.md#group-labels)).
3. Check whether the share was edited by hand in plex.tv. Shortlist never deletes filter conditions it
   didn't add.
4. Confirm Plex Media Server is 1.43.2.10687 or newer. Older builds ignore the exclusion.

### Rows not appearing for anyone

Plex shows a library's rows on someone's Home screen only if they have made that library a
[favorite](https://support.plex.tv/articles/manage-favorite-libraries/), the heart beside its name in their Plex app.
Older apps call this pinning the library. Each person does it once for each library.

New rows can also sit low on the screen, so people may need to scroll. Press **Check and fix rows on Plex** (Activity → Jobs) to confirm the rows are
where they should be.

### A row is missing and you didn't switch it off

A row set to **Only on these days** is hidden on the other days, and says **Hidden today** on
the Rows page. See [Show a row only on some days](rows/placement.md#show-a-row-only-on-some-days).

A new row is also skipped for a person while another of their rows still has its name in that library.
The log names both rows. Give one of them a different name.

### Rows sit at the bottom of the Recommended shelf and never move

Open the row's **Placement** and check what it is anchored to. An anchor collection must be on one of the
library's Plex shelves: in Plex, open the library → **Manage Recommendations**. If the collection has
every toggle off, turn one on or pick another anchor. Plex's own rows, such as "Recently Added", always
work. A row set to **Don't place this row** also stays at the bottom. Until you fix it, Shortlist leaves
the rows where they are.

To see the library and anchor, search **Activity → Log** for `hub order`, or look under
**Activity → Changes on Plex**.

A row that hasn't been built in that library yet sits at the bottom too, and the log says it
`is not placed this run`. Run it once. See
[Row placement](rows/placement.md#row-placement-recommended-shelf).

### Rows keep drifting to the bottom of the Recommended shelf

Something else on your server is reordering that shelf, such as Kometa, Agregarr or Plex-Meta-Manager.
Shortlist puts its rows back only
[after a run and once a night](rows/placement.md#row-placement-recommended-shelf), so a tool that runs
more often wins.

When a row has to be put back three or more times in a day, the bell shows **"Something else is
reordering your … shelf"**, naming the libraries. Pick which tool you want in charge:

1. Tell the other tool to leave Shortlist's rows alone. In Agregarr, add `shortlist` under
   **Settings → General → Exclude from Ordering (Plex Label)** (see
   [If you also run Agregarr](rows/placement.md#if-you-also-run-agregarr)). In other tools, exclude
   `shortlist_*` labels. Exclude by label if you can: a per-collection exclusion has to be redone for
   every new Plex user.
2. Let the other tool own the shelf. Go to Settings → Defaults → Row placement and turn off **Let
   Shortlist order the Recommended shelf**. Rows are still built, delivered and kept private.

### A watched title keeps getting recommended

Run the **"They keep seeing something they've watched"** check on the Have an issue? page. It names the
cause. The three causes, most common first:

1. Shortlist has no watched record for that person, usually because their token has never been able to
   read the library. It looks the same as someone who watches nothing. The check says which library.
2. You're looking at the wrong account. Watched state in Plex is per person.
3. Timing. A title marked watched after the last run stays until the next one.
   **Activity → Jobs → Sync watch history** re-reads everyone's history now and writes nothing to Plex. Any
   run after that drops the title. If the row's **Already-watched titles** is above 0%, the title can stay
   until the row's next refresh night (every 8 days by default): the **Next refresh of each row** check gives
   the date.

A show you have only started already counts as watched for a row left at 0%, so two episodes in is enough
to keep it out. See
[what "already watched" means for a show](../reference/concepts.md#what-already-watched-means-for-a-show).

### The log says watch dates are ahead of this host's clock

Shortlist ignores a watch date more than a day ahead of the clock on the machine it runs on, and logs
"more than a day ahead of this host's clock" once until it restarts. The title still counts as watched
but has no watch date, and a play-history entry with such a date is skipped. Check that this machine's
clock matches the Plex server's, then run **Activity → Jobs → Sync watch history**.

### A run is cut off when the container stops

On stop, a run finishes the people it is working on and updates share filters first. That usually takes
longer than the 10 seconds Docker waits before it kills a container. Give it more time with
`stop_grace_period: 2m` under the service in your compose file, or `--stop-timeout 120` on `docker run`.
A scheduled run that was cut short is finished after the next start.

### Shortlist can't download a plan's program

Signing in to an [AI plan](ai.md#use-an-ai-plan) stops with "Shortlist couldn't download … program" or "couldn't
save … program". Check that the server can reach the internet and that the config folder has 1 GB free, then click
**Start again**.

### A plan's program won't run

You see "Shortlist couldn't run … program". The config folder may not allow programs to run. Remount it without
`noexec`, or move it to a disk that allows them, then sign in again.

### The processor is too old for a plan's program

You see "… program needs a newer processor than this server has". That plan can't run on this server. For
ChatGPT, click **Sign in another way**, which needs no program. Otherwise use an
[API key](ai.md#connect-an-ai).

### ChatGPT asks you to enable device code sign-in

Turn on **Enable device code sign-in for Codex** in ChatGPT under **Settings → Security**. Then click **Cancel** in
Shortlist and start the sign-in again, so you get a new code. On a work account, your workspace's admin turns it on.

### GitHub Copilot refuses the request

You signed in, but Shortlist says "GitHub Copilot refused the request". Open
[your Copilot settings](https://github.com/settings/copilot) and check that you have a Copilot plan and that Copilot
CLI is turned on. If your Copilot comes from an organisation, its owner decides whether Copilot CLI is allowed. Then
open **Settings → Connections** and click **Test** on the **AI** card.

### An AI plan signed you out

AI features stop until you act. Open **Settings → Connections** and click **Sign in again** on the **AI** card, or
change to another AI.

### Everything broke, get me out

Settings → System → Danger zone → **Uninstall** removes Shortlist's entries from every user's
share filters, keeping your own, and deletes every shortlist-labeled collection. Kometa's and other tools'
collections are never touched.

### Did anything drift out of sync?

Settings → System → **Plex audit** lists every Shortlist collection on Plex and flags any whose person or
row no longer exists.

## Backups

Shortlist copies its whole database to `/config/backups` nightly at 3 AM by default (Activity → Jobs →
Back up the database), before every upgrade and before any restore. It keeps the newest 10, or the number
you choose there. The copy made before the latest upgrade is also kept for at least 7 days.

A backup holds settings and connections, rows and their audiences, the people Shortlist tracks, run
history, the Requests page, and the copies of each person's original Plex share filters that Uninstall
reads. Those copies are the only record of your sharing before Shortlist.

- A restore takes effect when you restart the container. Until then, **Back up the database** shows that
  it is waiting, with a button to cancel it. A restore still waiting a day later is dropped.
- Restoring also restores who could see which rows. If you have narrowed a shared row's audience since
  the backup, those people see the row again after the next run. Check Rows before restarting.
- If the backup before an upgrade can't be written, Shortlist doesn't upgrade and says why in the
  container log. Free disk space or fix the permissions on the config folder, then restart.
- If an upgrade keeps failing, Shortlist keeps only the first and newest copies taken before it, and
  removes older backups once it succeeds.
- A backup made by a newer Shortlist can't be restored. Update Shortlist first.
- Restoring disconnects [single sign-on](single-sign-on.md) and your [AI plan](ai.md#use-an-ai-plan),
  removes the API token and disconnects every AI assistant. Sign in with Plex, then set up again whichever you use.
- `/config/secret.key` is not in a backup. It encrypts your Plex token, AI keys and other saved passwords
  and keys, so without the same file you have to re-enter them. Keep a copy with your backups.
- Backups sit in the `/config` volume, so losing the volume loses them. Copy them off the host if that
  matters to you.

### Go back to an older version

An older version can't read the database after an upgrade, so put the old database back first. Versions
up to 1.18.1, started on an upgraded database, crash at every restart and can delete the copy you need.

1. Copy the `pre-migration` file dated when you upgraded (the earliest, if there are several) out of
   `/config/backups` to somewhere safe.
2. Stop the container.
3. Copy that file over `/config/shortlist.db`.
4. Delete `/config/shortlist.db-wal` and `/config/shortlist.db-shm`.
5. Start the older version.

Versions after 1.18.1 refuse a newer database at start and change nothing in it. To stay on the newer one,
start it again.

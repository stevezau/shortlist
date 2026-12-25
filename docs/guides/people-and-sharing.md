---
title: "People and sharing"
description: The Users page in Shortlist, turning people on, off and paused, per-person settings, leaving one account's Plex sharing alone, people who leave the server, and accounts Plex restricts.
heading: People and sharing
updated: 2026-10-03
---

<figure class="shot">
  <img src="{{ '/images/user-detail.webp' | relative_url }}" width="1440" height="1400" loading="lazy"
       alt="A person's page in Shortlist: sarah, with tabs for Rows, Runs, Settings and Watched, and her Picked for You row listing the reason for each pick">
  <figcaption>Open a person on the <strong>Users</strong> page for their history, their picks and their settings.</figcaption>
</figure>

Everyone the server is shared with, plus you (badged `owner`).

Search the roster by name and filter **All**, **Active**, **Paused**, **Off** or **Needs attention**.
Active means enabled, not paused and not blocked by a Plex restriction profile. A paused person can
still have their Enabled switch on.

Each person shows their account type, request-link status and picks watched (how many different
picks they watched in the last 30 days; hover for when they last watched one). **Status** shows
Active, Paused, Off or Restricted. **Requests** says whether the person is linked to an Overseerr
account. For someone who isn't, it links to their **Settings** tab, where you can choose their
account by hand. **Privacy** says whether the account is hiding every row, is missing its share
filter, is left alone by your choice, or is the server owner.

Open a person for **Rows**, **Runs**, **Settings** and **Watched**.

## Keeping the list current

**Add people** pulls the roster again after you invite someone new. If it finds somebody who no
longer has access to the server, Shortlist turns them off and cleans up their rows. Their history is
kept, so you can switch them back on if they return.

## Turning people on and off

Enable or disable each person, or use **Enable all / Disable all**. Select specific people to
**Pause rebuilding** or **Resume rebuilding** without changing their Enabled setting.

- **Off** removes their rows from Plex and rewrites the share filters so they stop seeing the shared
  rows too. Turning them back **on** undoes the second half straight away, and their own row returns
  on the next run.
- **Pause** keeps their row but skips them on runs. It takes their rows off every shelf, and
  **unpause** puts them straight back. Neither waits for a run. A row they muted, or one you switched off, stays
  hidden, and so does one Shortlist can't match to its settings until the next run.

## Per-person settings

Open a person to see their recent watch history (distinct titles, with season and episode numbers
for TV), their picks grouped by row, and a **Run now** button to rebuild just that person. You can
mute a row, resize it, or set its watch-history depth just for them.

The Settings tab has **Nickname**, **Sonarr and Radarr tags**, **Plex sharing** and **Blocked
titles**. Nickname and tag fields save when you leave them. Saving a nickname also renames existing
Plex rows and doesn't change privacy. A blocked title stays in watch history but stops shaping
recommendations. Unblock it from the same section.

## Privacy and your watching account

The **Privacy** page shows what Shortlist knows about each Plex account's share filter, including the
read time, exceptions and failures.

**Watching account** lets you move your own watching to a separate Plex account. Shortlist previews
what will be copied, asks you to confirm, and can undo the copy. Copying doesn't give the account a row:
make sure it is switched on under **Users** afterwards. An account that already has a row of its own can't
be picked.

## Leaving someone's Plex sharing alone

To keep a person's row private, Shortlist adds exclusions to every other account's share filter (see
[How rows stay private](../reference/concepts.md#how-rows-stay-private)). That can fight a restriction
you set yourself, most often an **allow only** label list on a child's account.

Open that person, go to **Settings → Plex sharing**, and turn off **Manage their Plex sharing
settings**. Shortlist takes back out the exclusions it added and never touches that account again.
Their row in Users is badged **Sharing untouched**, and the Privacy page shows them as left alone by
your choice.

- That account can then see other people's rows, unless its own Plex restrictions already keep it
  away from them, as an allow-only list does.
- Every other account still hides this person's row.
- This differs from switching someone **off**. Off means no row for them and still rewrites their
  filters. If you have also left their sharing alone, that wins. A person can have a row and
  untouched sharing.
- A **shared row limited to certain people** keeps its hiding entry on every other account,
  including a left-alone one. Later changes to who a shared row is for don't reach a left-alone
  account. Turn management back on to pick those up.

## When someone leaves your server

When you remove a person from your Plex share (or delete a Plex Home user), the daily user sync
switches them off, deletes their rows from the server, and badges them **Left the server** in Users.
That differs from an account you switched off.

Two limits stop that sweep from acting on a bad read of plex.tv, because it deletes collections and
runs unattended. An **empty** roster is ignored, and if **more than half** your enabled accounts
appear to vanish at once, nothing happens and an error is recorded. Both are more likely a truncated
plex.tv response than a real mass departure.

A departed person stays in the list until you press **Remove**, which also deletes what Shortlist
recorded about them:

- pick history, run history and the copy of their watch history
- their row settings and theme history
- their nickname, friendly name, avatar and Overseerr link
- their name on the Requests page

It keeps:

- their account name, request tags and whether you manage their sharing, so a re-invite picks them up
- the shared rows you chose them for
- the copies of their share settings and watch state from before Shortlist changed them, so uninstall
  and undo still work
- the activity log

You don't have to clean up their share filters. Once two reads agree their row is gone from the
server, the next privacy pass drops the leftover `label!=` entry from everyone else's filters. With
[group labels](../reference/concepts.md#group-labels) on, those entries come off only after Shortlist has
verified the group labels on a later run.

## Accounts Plex restricts

Accounts with a Plex **restriction profile** (Younger Kid, Older Kid or Teen) are badged with the
profile's name. Younger Kid accounts see no collections, so no row is built. Older Kid accounts can
see collections, but Plex refuses the share filter Shortlist writes for any profiled account. Such an
account can see rows built for other people, and nothing Shortlist writes can hide them. Every run
checks each profiled account with its own token, then badges it here and on the person's page and
raises a dashboard alert.

To fix it, do one of these:

- Set **Restriction Profile → None** in Plex → Settings → Users & Sharing. The normal filter then
  applies and hides everyone else's rows. You can still limit them by rating or label there, which
  Plex allows only once the profile is None.
- Turn the person **off** in Shortlist. They get no rows, so there is nothing of anyone else's to find.

A Plex Home account with no profile is an ordinary user and gets a row and a share filter like
anybody else.

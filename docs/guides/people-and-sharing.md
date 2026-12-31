---
title: "People and sharing"
description: The Users page in Shortlist, turning people on, off and paused, per-person settings, leaving one account's Plex sharing alone, people who leave the server, and accounts Plex restricts.
heading: People and sharing
updated: 2026-12-27
---

<figure class="shot">
  <img src="{{ '/images/user-detail.webp' | relative_url }}" width="1440" height="1400" loading="lazy"
       alt="A person's page in Shortlist: sarah, with tabs for Rows, Runs, Settings and Watched, and her Picked for You row listing the reason for each pick">
  <figcaption>Open a person on the <strong>Users</strong> page for their history, their picks and their settings.</figcaption>
</figure>

Everyone on your Plex friends list and in your Plex Home, plus you (marked **Owner**). Anyone with their own
Plex profile picture shows it beside their name; the others show their initials.

Filter the list to **All**, **Needs attention**, **On**, **Paused** or **Off**. Privacy
problems are written under a person's name, such as a missing share filter or "Not checked". If plex.tv or
your rows couldn't be read, a line above the list says so. **No Overseerr account linked** means Shortlist hasn't matched the
person to one. Click it to choose.

Open a person for **Rows**, **Runs**, **Settings** and **Watched**.

## Keeping the list current

Press **Add people** after you invite someone new. It also turns off anybody who no longer has access and
cleans up their rows. Their history is kept, so you can turn them back on if they return.

## When someone new joins

Plex gives a new account an empty share filter, so at first they can see other people's rows. Shortlist
notices when they join and hides the rows, usually within half a minute. If rows are being built at that
moment, it waits for that to finish. It can't hide rows from [accounts Plex restricts](#accounts-plex-restricts).

This needs **Enable Plex Media Server debug logging** in Plex, under Settings → General → Show Advanced. It is on
by default. With it off, a new account can wait up to 30 minutes for the next **Privacy sync**.

To hide other people's rows from the first second, put these two labels on the invite. In Plex, exclude them
under the invite's restrictions, for both movies and TV. Invite tools that can set exclude labels, such as Wizarr,
can add them to every invite.

```text
shortlistgroup_0_0
shortlistgroup_0_1
```

- Shortlist swaps them for the right ones when that person gets a row of their own.
- They need [group labels](../reference/concepts.md#group-labels), which are on by default.
- A shared row limited to certain people is not covered. It can show until the next **Privacy sync**.
- If the invite also sets an age rating or other labels, some invite tools join them in a way that hides
  nothing until Shortlist corrects it.

### Turn new people on automatically

Someone new starts switched off. To give each new person rows without doing it by hand, turn on **Turn new people
on automatically** on the **Users** page.

- It covers people who join after you turn it on. Anyone already listed on the **Users** page stays as they are,
  including someone who left and came back.
- A Plex friend you haven't shared this server with is listed too, and stays off when you share it.
- [Accounts Plex restricts](#accounts-plex-restricts) stay off.
- Their rows appear after the next run.
- If **Who gets it** for the picks email is **Everyone**, they get it too. If the
  [emails about requests](requests.md#email-people-about-their-requests) are on, they get those too. With **Choose
  people**, they get neither until you tick them.
- If Watchlist requests are on, titles they add to their Watchlist count as requests.

## Turning people on and off

Switch each person on or off, or use **Enable all** / **Disable all**. **Select people** lets you **Pause
rebuilding** or **Resume rebuilding** for several at once.

- **Off** removes their rows from Plex and updates share filters so they stop seeing shared rows too (see
  [Privacy](interface.md#privacy) to change that). Turning them back on restores the shared rows straight
  away, and their own row returns on the next run.
- **Pause** takes their rows off every shelf and skips them on runs. Unpausing puts the rows straight back,
  without waiting for a run. A row you switched off for them stays hidden.

## Per-person settings

On the **Rows** tab you see their picks. **Run now** rebuilds just that person. You can
[change a row's size and AI web search settings](title-sources.md#any-row-can-override-all-of-this) for them.

To hide a row from one person, open **Users**, choose them, and switch the row off on their **Rows** tab. Everyone else
keeps theirs. A row that is the same for everyone isn't listed there. To leave someone out of it, open it on the
**Rows** page and change its **Audience**.

The **Settings** tab has [**Names**](#what-people-are-called), the Overseerr account, **Sonarr and Radarr tags**, **Plex sharing**
and [**Blocked titles**](title-sources.md#blocking-a-watch). Name and tag fields save when you leave
them.

## What people are called

There are two readers. **You** see each person on Shortlist's screens and alerts. **They** see the name on their rows,
posters and emails.

You see the first of these that is filled in:

1. **Nickname**, which you type on their page.
2. Their Tautulli name.
3. Their Plex username.

They see the first of these:

1. **Name they see**, which you type on their page.
2. The name you chose for that place under **Settings → Defaults → What people are called**: **Plex username**, or
   **Name in Shortlist**, which is the name you see.

There are two places to choose for. **Name on rows and posters** starts as **Name in Shortlist**, and **Name in emails**
starts as **Plex username**.

To stop people reading your notes, such as "Quinn (Otto's mate)", set both choices to **Plex username**. To give one
person a proper name and keep your note, type it under **Name they see**.

When the name on someone’s rows changes, Shortlist renames the rows on Plex that have `{user}` in their name. It
doesn’t change privacy. A description or poster that names them changes on the next
run, and so does a row name that also has `{top_seed}` or `{theme}`.

## Privacy and your watching account

The [Privacy page](interface.md#privacy) shows who can see which row.

**Watching account**, on the Users page, moves your own watching to a separate Plex account. Shortlist
previews what will be copied, asks you to confirm, and can undo the copy. Copying doesn't give the account
a row: check it is switched on under **Users** afterwards. An account that already has a row of its own
can't be picked.

## Leaving someone's Plex sharing alone

To keep a person's row private, Shortlist adds exclusions to every other account's share filter (see
[How rows stay private](../reference/concepts.md#how-rows-stay-private)). That can fight a restriction
you set yourself, most often an **allow only** label list on a child's account.

Open that person, go to **Settings → Plex sharing**, and turn off **Manage their Plex sharing settings**.
Shortlist takes back out the exclusions it added and never changes that account again. It is marked
**Sharing untouched**.

- That account can then see other people's rows, unless its own Plex restrictions keep it away from them,
  as an allow-only list does.
- Every other account still hides this person's row.
- Switching someone **off** is different: they get no row, and their filters are still rewritten. If you
  have also left their sharing alone, their filters are not rewritten.
- A **shared row limited to certain people** stays hidden from the others, including a left-alone account.
  Later changes to who a shared row is for don't reach a left-alone account. Turn management back on to
  apply them.

## When someone leaves your server

When you remove a person from your Plex share (or delete a Plex Home user), the daily user sync switches
them off, deletes their rows from Plex and marks them **Left the server** in Users.

As a safeguard against a bad reply from plex.tv, nothing happens if it returns an empty list, or if more
than half your accounts appear to vanish at once. An error is recorded.

A departed person stays in the list until you press **Remove**, which also deletes what Shortlist recorded
about them:

- pick history, run history and the copy of their watch history
- their row settings and theme history
- their nickname, friendly name, the name they see, avatar and Overseerr link
- their name on the Requests page

It keeps:

- their account name, request tags and whether you manage their sharing, so a re-invite picks them up
- the shared rows you chose them for
- the copies of their share settings and watch state from before Shortlist changed them, so uninstall
  and undo still work
- the activity log

You don't have to clean up their share filters. Shortlist removes the leftover entry from everyone else's
filters on a later privacy sync.

## Accounts Plex restricts

Accounts with a Plex **restriction profile** (Younger Kid, Older Kid or Teen) are marked with the
profile's name. Plex refuses the share filter Shortlist writes for these accounts. Younger Kid accounts see no
collections. A profile that does see collections, such as Older Kid, can see other
people's rows. Shortlist checks each one on every run and raises a dashboard alert.

Shortlist builds no row and makes no AI list for an account with a restriction profile.

To fix it, do one of these:

- Set **Restriction Profile → None** in Plex → Settings → Users & Sharing. The share filter then hides
  everyone else's rows. You can still limit them by rating or label there.
- Turn the person **off** in Shortlist. They get no rows.

A Plex Home account with no profile is an ordinary user and gets a row and a share filter like
anybody else.

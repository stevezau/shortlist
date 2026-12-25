---
title: "FAQ: per-user Plex collections and privacy"
description: How Shortlist makes a Plex collection visible to only one user, what the server owner can see, whether it conflicts with Kometa, and how to uninstall cleanly.
heading: FAQ
updated: 2026-12-02
---

## How is this private? Plex doesn't have per-user collections.

Not directly. Plex hides things by **label**, so Shortlist gives each person's row a label of its own
and tells every other account to hide that label. The row is then hidden from other supported accounts
by their Plex share filters.

Every run does this in the same order:

{% include privacy-order.html %}

Your existing share filters are saved first. The in-app **Uninstall** flow previews restoring that
saved copy and reports any accounts it cannot restore.

This needs **Plex Pass** on the admin account and a recent Plex Media Server. See
[Requirements](getting-started.md#requirements).

## Why do I get two rows, one under Movies and one under TV Shows?

A Plex collection can only live in one library, and Plex applies its hiding rules per library. Someone
who watches both films and TV gets one row in each, both carrying the same label. A row containing the
wrong type for its library can't be hidden, so Shortlist keeps them apart.

Your row size applies to each library separately: a row of 15 can hold up to 15 films and 15 shows. A
library with at least one pick gets a row, and a library with none gets nothing.

## Does Shortlist change share filters for people I haven't enabled?

Yes. Plex shows a collection to anyone who isn't told to hide it, so every account your server is shared
with needs the exclude, or they would see those private rows. You can leave one account alone per person
in Users if their own Plex restrictions clash with Shortlist's.

Shortlist reads each filter, adds only its own entries and leaves the rest as it was. The original is
saved first, and [the in-app Uninstall flow](#what-if-i-uninstall) previews restoring it.

## Someone has an "allow only" label or rating list. Do they still get a row?

Yes. An allow list shows only what it names, and a row carries only its owner's Shortlist label, so on its
own the allow list would hide the row. Shortlist adds that one label to their allow list, and nobody
else's. It also builds their row only from titles their restrictions let them see, so the row isn't
half-empty. Everything else their restrictions hide stays hidden.

## Do I get a row myself?

Yes. Plex's user list never includes the server owner, so Shortlist adds you separately, badged
`owner`. Switch yourself on and you get a row built from your own history.

## What can the server owner see?

On your Home screen, only your own rows. Plex keeps "on the owner's Home" and "on a friend's Home" as two
separate switches, and Shortlist sets a person's row only on their own side.

You see everyone's rows in the library's **Collections** tab, and on its **Recommended shelf** if you
leave _Everyone else → Recommended shelf_ on for a row. Rows are hidden through the share each person has
with your server, and you have no share with yourself, so there is nothing to hide them behind.

Under **Users → You see everyone's rows** you can take the rows off the library shelf, leave it alone, or
move your own watching to a separate Plex Home account. The last option copies your watch history across,
including rewatch counts and anything you are part-way through. See
[the reference](reference/concepts.md#why-you-see-everyones-rows-and-the-watching-account).

## Does the AI invent recommendations I don't have?

No. A row only ever holds titles that are in your library. With AI web search on, the AI can also
suggest titles you don't have. Those reach your request list only if you turned requests on and they
pass its rules. With the provider set to **None**, no AI is involved.

## What does the AI do, and do I have to pay?

No, you don't have to. Shortlist runs with no AI and no key. Most titles come from the free TMDB sources,
and the choosing and ranking is ordinary code with no per-title cost.

The AI has one paid job: an optional web search for what to watch next, which finds well-reviewed titles
TMDB doesn't return. It is off by default. See [AI and cost](guides/ai.md) for the breakdown and cost
controls.

## Which web-search backend should I use?

You pick one in **Settings → Connections → AI & Web search**:

| Option                              | Works with                         | Trade-off                                                 |
| ----------------------------------- | ---------------------------------- | --------------------------------------------------------- |
| Your AI provider's own search (default) | Claude, GPT, Gemini only       | no extra signup; unavailable on local models              |
| **[Exa](https://exa.ai) key**       | **every provider, local included** | one extra free-tier signup; billed per search             |
| **[SearXNG](https://docs.searxng.org)** | **every provider, local included** | free and self-hosted; you run and maintain it         |
| **[Keenable](https://docs.keenable.ai)** | **every provider, local included** | hosted; works without a key; rate limited per IP; logs queries and IPs |

A model on your own hardware can't reach the internet by itself, so it needs Exa, SearXNG or Keenable.
[AI and cost](guides/ai.md#exa-searxng-or-keenable) compares the three and covers the one SearXNG
setting you have to turn on.

## Will it fight with Kometa?

No. Shortlist changes the contents, names and artwork only of collections carrying its own `shortlist_*`
label. Kometa overlays and your own collections are left alone. Placing rows can move other shelves, and
their order relative to each other is kept. Kometa's collections are the same for everyone, and
Shortlist's are different for each person. See [Kometa in the tools comparison](plex-recommendation-tools.md#kometa).

## What information is sent to the AI?

It depends on the AI features you use:

- AI web search: up to 20 titles the person watched recently (for a shared row, titles several people
  watched), plus your [AI instructions](guides/rows/what-goes-in.md#ai-instructions). Exa, SearXNG or
  Keenable get one search for each watched title.
- **History for AI web search** set wider than Recent only: also long-time favourites, older watches,
  how many times a film was watched, how many episodes of a show they have seen, and their Plex star
  ratings.
- [AI rows](guides/ai.md#an-ai-row): your description and instructions, the current theme (name, genres,
  tags, rules and titles), the names of recent themes, and recent titles when the theme is written for
  one person.
- AI image posters: the poster's text and art style. The text includes the person's name if it uses
  `{user}`.

Account IDs, email addresses and the dates or times something was watched are not sent.

## What if I uninstall?

Open **Settings → System → Danger zone → Uninstall** before removing the container. Review the preview,
then confirm the cleanup. It restores the saved share filters and deletes Shortlist's collections, and
reports what succeeded and what needs attention. Deleting the Docker container alone does not remove its
rows or share filters from Plex.

An account that has left your server can't be restored, because Shortlist can no longer reach its
settings on plex.tv. The report lists those accounts and the uninstall finishes regardless.

To preview a run, start the container with `SHORTLIST_DRY_RUN=1`. Every run then logs what it would
change and writes nothing to Plex.

## Managed users and kids' accounts?

Both can get rows. Shortlist only merges label rules into share filters and never changes their parental controls.

## What if a Plex update breaks label hiding?

Shortlist re-applies the share filters every run, but it doesn't detect a Plex update that breaks label
hiding. Stay on the minimum Plex Media Server version in [Requirements](getting-started.md#requirements)
or newer, and watch the README for advisories.

{% include faq-jsonld.html %}

---
title: "FAQ: per-user Plex collections and privacy"
description: How Shortlist makes a Plex collection visible to only one user, what the server owner can see, whether it conflicts with Kometa, and how to uninstall cleanly.
heading: FAQ
updated: 2026-12-26
---

## How is this private? Plex doesn't have per-user collections.

Not directly. Plex hides things by **label**, so Shortlist gives each person's row a label of its own
and tells every other account's share filter to hide it. The server owner and accounts with a Plex
restriction profile [can't be restricted](plex-per-user-collections.md#two-things-to-watch-out-for).

Every run does this in the same order:

{% include privacy-order.html %}

Your existing share filters are saved first, so [Uninstall](#what-if-i-uninstall) can take Shortlist's
entries back out.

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
with needs the exclude, or they would see those private rows. Shortlist adds only its own entries and
leaves the rest of each filter as it was.

If someone's own Plex restrictions clash with Shortlist's, open them on the **Users** page and turn off
**Manage their Plex sharing settings**. That account can then see other people's rows.

## Someone has an "allow only" label or rating list. Do they still get a row?

Yes. An allow list shows only what it names, and a row carries only its owner's Shortlist label, so on its
own the allow list would hide the row. Shortlist adds that one label to their allow list, and nobody
else's. It also builds their row only from titles their restrictions let them see, so the row isn't
half-empty. Everything else their restrictions hide stays hidden.

## Do I get a row myself?

Yes. Plex's user list never includes the server owner, so Shortlist adds you separately, marked
`owner`. Switch yourself on and you get a row built from your own history.

## What can the server owner see?

On your Home screen, only your own rows. Plex keeps "on the owner's Home" and "on a friend's Home" as two
separate switches, and Shortlist sets a person's row only on their own side.

You see everyone's rows in the library's **Collections** tab, and on its **Recommended shelf** if you
leave _Everyone else → Recommended shelf_ on for a row. Plex can't hide anything from the account that
owns the server.

On the **Users** page, select **Watching account**. You can take the rows off the Recommended shelf, leave
it alone, or move your own watching to a separate Plex Home account. The last option copies your watch
history across, including rewatch counts and anything you are part-way through. See
[the reference](reference/concepts.md#why-you-see-everyones-rows-and-the-watching-account).

## Does the AI invent recommendations I don't have?

No. A row only ever holds titles that are in your library. With AI web search on, the AI can also
suggest titles you don't have. Those reach your request list only if you turned requests on and they
pass its rules. With the provider set to **None**, no AI is involved.

## What does the AI do, and do I have to pay?

No, you don't have to pay. Shortlist runs with no AI and no key: titles come from the free TMDB sources
and [your own libraries](guides/title-sources.md#from-your-library), and ordinary code chooses and ranks them. An AI model is optional and off by default. It can search the
web for titles, write AI rows from your description and draw row posters. An
[AI plan](guides/ai.md#use-an-ai-plan) does the text jobs with no API key. It can't draw posters. See
[AI and cost](guides/ai.md) for how to control the cost.

## Which web-search backend should I use?

With an API key, Claude and GPT can use their own search, with nothing extra to set up. Gemini needs nothing extra either, but it
answers from what it already knows and doesn't search. An AI plan, OpenRouter and a model you run
yourself need Exa, SearXNG or Keenable.
[AI and cost](guides/ai.md#the-source-that-uses-ai) compares the options.

## Will it fight with Kometa?

No, once two Kometa settings are checked. Shortlist changes the contents, names and artwork only of collections
carrying its own `shortlist_*` label. Kometa overlays and your own collections are left alone. Kometa's
collections are the same for everyone, and Shortlist's are different for each person.

- **`delete_collections`**: with `configured: false` or `managed: false`, Kometa deletes collections it didn't
  make, Shortlist's rows included. Use `configured: false` together with `managed: true` and it deletes only its
  own. A deleted row comes back the next time Shortlist rebuilds it.
- **`auto_sort_hubs`** and **`hub_priority`**: with either one set, Kometa sorts every collection on the shelf,
  Shortlist's rows included, so the order changes each time either tool runs. Let one tool order the shelf: remove
  both from Kometa, or turn off **Let Shortlist order the Recommended shelf** under
  [row placement](guides/rows/placement.md#row-placement-recommended-shelf).

See [Kometa in the tools comparison](plex-recommendation-tools.md#kometa).

## What information is sent to the AI?

It depends on the AI features you use. With an [AI plan](guides/ai.md#use-an-ai-plan), what you use
it for goes to that plan's company.

- AI web search: up to 20 titles the person watched recently (for a shared row, titles several people
  watched), plus your [AI instructions](guides/rows/how-a-row-is-filled.md#ai-instructions). Exa, SearXNG or
  Keenable get a separate search naming each watched title it looks up (10 recent ones by default).
- **History for AI web search** set wider than Recent only: also long-time favourites, older watches,
  how many times a film was watched, how many episodes of a show they have seen, and their Plex star
  ratings.
- [AI rows](guides/ai.md#an-ai-row): your description and instructions, the current theme (name, genres,
  tags, rules and titles), the names of recent themes, and recent titles when the theme is written for
  one person.
- [AI rows with a new list on a schedule](guides/ai.md#what-the-ai-can-look-at): what you asked for and your changes, and titles from
  your libraries. With **What people here watch** on, also titles two or more people watched in the last 30 days and,
  for a list that is the same for everyone, how many people have watched a title, when two or more have. For a list
  for each person, also what they watched (when, how much, how often and their
  ratings), the genres they watch most and, if you turn it on, titles on their Watchlist. A web search can name
  a title they watched.
- [Library search](guides/title-sources.md#search-with-your-ai), once you turn it on: the words you type, the filters you set, and the names of
  your genres and countries.
- [**Look further with AI**](guides/title-sources.md#look-further) on the Library page: your search, titles from your libraries,
  titles two or more people watched in the last 30 days, and how many people have watched a title, when two or more have.
- [A Library search for one person](guides/title-sources.md#pick-for-someone): your search, titles from your libraries,
  titles two or more people watched in the last 30 days, and what that person watched, the genres they watch most and
  titles on their Watchlist, without their name. A web search can name a title they watched.
- [Ask Shortlist](guides/ai.md#ask-shortlist): your questions, and what it reads to answer them. Questions about
  people include their names and what they watched, and questions about problems include recent alerts and errors.
- AI names similar titles: one watched title at a time, and titles from your libraries.
- [Movie night](guides/rows.md#movie-night-together): the mood you typed and the films that qualify, never
  who is watching.
- The [picks email](guides/requests.md#email-people-their-picks): the person's recent titles and
  the titles your server doesn't have.
- [**Titles to ask for** rows](guides/requests.md#show-them-in-plex): the person's recent titles and the titles your server doesn't
  have. If you [let AI find the titles](guides/requests.md#let-ai-find-the-titles), also what you asked for, what they
  watched (when, how much, how often and their ratings), the genres they watch most, titles they were shown before, which
  of the titles it names you already have and why others can't be offered. A web search can name a title they watched.
- [Suggestions](guides/rows.md#suggestions): your row names and the trending titles you own.
- [Ideas for rows](guides/rows.md#ideas-from-your-ai): counts of what is in your libraries, what people here
  watch and when, what is on their Watchlists and how many played from each row, titles from your libraries, and your
  rows' names and AI requests. Nobody is named, and nothing is said about
  what only one person watched. If only one person gets rows, it is all about them, with the last titles they watched.
- AI image posters: the art style, and the poster's text when nothing in it is about one person. Text
  using `{user}`, `{top_seed}` or a person's own theme is not sent: the AI draws the artwork and
  Shortlist adds the words itself.

Ask Shortlist sends people's names, and what they watched when your question is about that. The alerts and errors
it reads can name people too. Nothing else sends names. Plex account IDs are never sent, and an email address goes
only as the part before the @. Only Ask Shortlist, **Look further with AI**, a Library search for one person, AI rows with a
new list on a schedule, AI finding titles to ask for and ideas for rows send anything about when something was watched.

## What if I uninstall?

Open **Settings → System → Danger zone → Uninstall** before removing the container. Review the preview,
then confirm the cleanup. It removes Shortlist's entries from each share filter, keeping everything you
set yourself, including changes made after installing. It deletes Shortlist's collections and the clips
it wrote with their folder, and reports what succeeded and what needs attention. Deleting the Docker container alone does not remove its
rows or share filters from Plex.

An account that has left your server can't be changed, because Shortlist can no longer reach its
settings on plex.tv. The report lists those accounts and the uninstall finishes regardless.

To preview a run, start the container with `SHORTLIST_DRY_RUN=1`. Every run then logs what it would
change and writes nothing to Plex.

## Managed users and kids' accounts?

Both can get rows. Shortlist never changes their parental controls. Plex refuses label filters on an
account with a restriction profile (Younger Kid, Older Kid or Teen), so Shortlist can't hide other people's
rows from it. The **Privacy** page shows what it can see.

## What if a Plex update breaks label hiding?

Shortlist re-applies the share filters every run, then looks at the Home screen of a few accounts to see
whether Plex is hiding the rows. If it isn't, the **Privacy** page says **Plex is ignoring the share
filter**. That is a spot check, and it doesn't take the rows down. Stay on the minimum Plex Media Server
version in [Requirements](getting-started.md#requirements) or newer.

{% include faq-jsonld.html %}

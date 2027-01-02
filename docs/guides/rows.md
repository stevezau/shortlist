---
title: "Rows and templates"
description: Start a row from a template, choose what kind of row it is, and name it. What fills each kind, seasonal rows and where a row sits on Plex each have their own page.
heading: Rows and templates
updated: 2026-12-26
---

A row is one Plex collection per person (or one shared by everyone, for Popular on this server),
rebuilt on its own schedule. This page covers starting a row and the choices every row makes. More
detail:

- [How a row is filled](rows/how-a-row-is-filled.md): Because you watched and Watch it again rows, people
  with too little history, title order, limits and AI instructions.
- [Seasonal rows](rows/seasonal.md): rows that follow holidays, film days and your own dates.
- [Where a row shows](rows/placement.md): Home and the Recommended shelf, placement next to other
  collections, posters, descriptions and sort titles.
- [Requests](requests.md#your-requests-rows): Your requests rows and per-row request settings.

## Suggestions

Once a week Shortlist checks how your rows are used and lists changes at the top of the **Rows** page.
Nothing changes until you accept one. The panel is hidden when there is nothing to suggest.

A row is only looked at once it has been delivered for 21 days without a break of more than a week, and at
least 5 people have it. Rows that are
off, seasonal or shown only on some days are left out.

| Suggestion | When it appears | What the button does |
| --- | --- | --- |
| Show it to fewer people | Under 1 in 5 of its people played something from it in the last 30 days. | **Choose people** opens who gets the row. |
| Turn it off | Nobody played anything from it in the last 30 days. | **Turn off** switches the row off. |
| Refresh it weekly | It refreshes less than weekly and has had no new title for 14 days, although people play from it. | **Refresh weekly** sets the row to refresh every 7 days. |
| Add a row | You have at least 5 titles that are trending on TMDB. Needs a connected AI. | **Try it** opens a new [AI row](ai.md#ai-rows-with-a-new-list-on-a-schedule) filled in. It is saved only when you press **Add row**. |

**Not now** hides a suggestion for 90 days. **Check now** checks again straight away.

The reasons are Shortlist's own counts. With an AI connected, it does one thing: it suggests a
new row, with one small AI call. It gets your row names and the trending titles you have. It never gets a
person's name or what anyone watched.

While Picked for You is your only row, the panel also offers [**Choose your rows**](#choose-your-rows).

**Choose people** and **Try it** save nothing by themselves, so the suggestion stays until you save the
change or a later check finds it no longer applies.

To stop the weekly check, turn off **Weekly suggestions** under **Settings → System**.

## Choose your rows

**Rows → Suggest rows** suggests rows for your server in two ways: [ideas from your AI](#ideas-from-your-ai), if
one is connected, and two questions. Setup shows the two questions.

### Ideas from your AI

Press **Find ideas**. Shortlist counts what is in your libraries and what people here watch, and your
[AI](ai.md#connect-an-ai) suggests up to 6 rows from that. It takes a minute or two.

- Each idea shows why it suits your server, titles from your libraries it could hold, and **What Shortlist counted**.
- **Set up this row** opens a new row with the idea filled in. Nothing is saved until you press **Add row**.
- An idea is either an [AI row](ai.md#ai-rows-with-a-new-list-on-a-schedule) that is the same for everyone, or a row
  picked for each person, which needs no AI.
- **Find new ideas** looks again and leaves out the ideas you were shown lately.

It works on a new server too: with little watched yet, the ideas come from what is in your libraries. Shortlist
must have read your libraries first: press **Check now** on the **Library** page.

One search uses about 100,000 tokens. With an [AI plan](ai.md#use-an-ai-plan) that counts towards your plan. See
[what is sent](../faq.md#what-information-is-sent-to-the-ai).

### Answer two questions

1. Say who uses your server and what they would like to find. Both are already answered for you.
2. Under **Posters**, keep **Shortlist’s** text posters or pick **Plex’s own**.
3. **Remove** any row you don't want. Each row says how many titles it holds and how often they change.
4. Press **Show me real titles**. Shortlist does a dry run and shows one person's rows. Pick someone else from
   **Person**.
5. Press **Put these rows on Plex**. In setup the button is **Use these rows**, and they go on Plex at the
   first run.

In setup you can skip the preview: press **Use the suggested rows**, or **Use these rows** once you change
something.

The preview leaves out an AI row's titles: the AI makes its list when the row is first built. **Show me now**
makes one straight away, and uses AI tokens.

If you go to another page without pressing the last button, the rows made for the preview are deleted. If you
close or reload the tab, they stay, switched off.

## Starting from a template

**Rows → Add a row**: pick a kind of row (and a template, if it has more than one), name it, choose who
gets it, then press **Add row**. Every field stays editable afterwards, and **Set every option yourself**
opens the full editor instead.

There is a template for each of the [row kinds](#row-kinds), plus:

- _Fresh finds_: refreshes every night, nothing they've watched.
- _From the vault_: never re-picked on a schedule. Only titles they watch are replaced, and watched titles
  stay out whatever the global setting says.
- _Weekly films_: ten films per person, refreshed weekly.
- _More TV to watch_: series they have never opened.
- _Because you just finished_: follows the newest film or show each person finished, and
  [refreshes a few minutes after](schedules.md#refresh-after-a-watch). It offers the rest of the series, then
  titles with a similar story or the same people, then what is popular on your server. A person who has
  finished nothing gets no row.
- _AI row_: say what the row should be, then choose whether it [keeps the same list](ai.md#an-ai-row) or gets
  [a new one every few days](ai.md#ai-rows-with-a-new-list-on-a-schedule). Without a connected AI you choose the genres and titles of a kept list yourself.

<figure class="shot">
  <img src="{{ '/images/templates.webp' | relative_url }}" width="1200" height="1400" loading="lazy"
       alt="The Add a row page: the row kinds to pick from, starting templates, the name each person sees, and a preview of the row on Plex.">
  <figcaption><strong>Rows → Add a row</strong>: the kinds, the templates and the preview.</figcaption>
</figure>

Templates start with **Everyone** as the audience. Popular on this server and Seasonal start as **Shared**
(one row for all); the rest start as **Per person**. You can change either before saving. Popular starts
with 20 titles watched by at least three people.

## Movie night together

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

One row for the people watching together, hidden from everyone else.

1. On **Rows**, add a row and pick **Movie night together**.
2. Choose two or more people.
3. Optionally say what you are in the mood for. This needs a connected AI. The AI is not told who is watching or what they have watched, and AI web search and AI names similar titles are not used.
4. Choose how long to show it: tonight, Sunday, next Sunday or a date within 30 days.
5. **Preview** shows the films and writes nothing to Plex. **Create row** makes it.

Every film is one that none of them has seen and all of them can watch. If Shortlist cannot read what someone has watched, it says who and adds no films. After the last evening, Shortlist removes the row from Plex at about 06:00. You can change when it ends, or end it early, on the row's page.

The page names accounts that may see the row anyway: ones whose [sharing you leave alone](people-and-sharing.md), and a Plex Older Kid profile. As the owner you can always find it in the library.

<figure class="shot">
  <img src="{{ '/images/movie-night.webp' | relative_url }}" width="1440" height="918" loading="lazy"
       alt="The Movie night page: two people picked, a box for the mood, when the row ends, and twelve films neither of them has seen.">
  <figcaption><strong>Movie night together</strong>: the people, the mood, the end and the films.</figcaption>
</figure>

For each person's own films every week, use the **Weekly films** template.

## Editing a row

Jump between sections with the menu across the top. The on/off switch, **Rename on Plex** and **Run now**
beside the row's name apply straight away. Everything else is a draft until you press **Save changes**,
which appears once you change something. Leaving the page with unsaved changes asks first. Removing or
deleting a row is in **Danger zone**.

**Rated by** saves immediately and affects every row and Requests.

Under **Who gets it**, **Everyone** means everyone with Shortlist enabled. **Choose people** picks
recipients.

## Row kinds

In the editor, choose **Per person** or **Shared**, then **Change kind of row**.

- **Picked for You**: titles they haven't seen, matched to what they like.
- **Because you watched**: more like one thing they watched recently, named after it, like "Because you
  watched Dune". It uses one recent watch.
- **Watch it again**: favourites they've already finished.
- **Your requests**: what they asked for, once it's on Plex. Each title leaves once they've watched it. See
  [Your requests rows](requests.md#your-requests-rows).
- **From your watchlist**: what's on their own Plex watchlist and is now in your library, in watchlist
  order. Each title leaves once they've watched it. It rebuilds on every run. Overseerr covers people whose
  list Plex doesn't show you. See [From your watchlist rows](requests.md#from-your-watchlist-rows).
- **Titles to ask for**: films and shows your libraries don't have. Turning it on under **Settings → Requests →
  Titles to ask for** adds one, and it builds only in the libraries you choose there. You can't change a row to or from
  this kind. See [Show them in Plex](requests.md#show-them-in-plex).
- **Seasonal**: appears only around the holidays you pick. See [Seasonal rows](rows/seasonal.md).
- **Popular on this server**: what many people here are watching. Everyone sees the same row.

The default row can't be Seasonal. If its name (**Settings → Defaults → Row defaults**) uses
`{top_seed}`, it can only be a Because you watched row until you change the name.

### Switching a row's kind

You can switch a saved row's kind at any time. A dialog lists what changes, and nothing applies until you
confirm and then save. Switching between **Per person** and **Shared** works the same way.

What happens on Plex when you save:

- **Per person to Popular on this server** removes everyone's own copy right away. The shared row is built
  the next time the row runs, if enough people have watched titles in common.
- **Popular to a per-person kind** removes the shared row right away. Nobody has the row until the next run.
- **Switching to Seasonal** applies the season dates straight away, so outside them the row is hidden.
- **Switching away from Seasonal** puts a hidden row back straight away, with last season's titles.
- **Every other switch** waits for the next run.
- **A switched-off row** isn't on Plex, so nothing changes until you turn it on. While **Pause all people**
  is on (Settings → System → Run speed), anything that waits on a run waits until you resume.

A new name is stored with the switch. The rename screen renames the row on Plex straight away, a name using
`{top_seed}` appears on the next run, and a switch to or from Popular uses it when the row is rebuilt. A
switch to a per-person kind is refused if another per-person row has the same name in a shared library.

## Naming a row

A row's name can be plain text ("Hidden Gems") or use a placeholder that fills in when the row is built:

- `{library_name}`: the library the row is built in. The default name, `✨ {library_name} Picked for You`,
  becomes "✨ Movies Picked for You" in your Movies library.
- `{user}`: the person's name. Their nickname, Tautulli name or Plex username, unless you choose otherwise. See
  [what people are called](people-and-sharing.md#what-people-are-called).
- `{top_seed}`: the title that most drove their recommendations, as in "Because you watched The Bear".
- `{season}` and `{season_emoji}`: [seasonal rows](rows/seasonal.md) only, such as "🎃 Halloween".
- `{theme}` and `{theme_emoji}`: the name and emoji of the list, on [AI rows](ai.md#naming-an-ai-row) only.

Shortlist refuses the save for `{season}` on a row with no seasons, and for `{theme}` on a row that isn't an AI
row. Don't use `{top_seed}` on **Popular on this server**: it saves, but the row is never built.

Two rows can share a name only if they never build in the same library, because Plex would merge them into
one collection. A row set to "every library of this type" counts as reaching libraries you add later.

`{top_seed}` uses the strongest pick that came from something the person watched. Picks from trending,
popular or web search sources don't count, and if none counts, the watch the row was built from is used.
Each library is named after its own watch: the Movies row after a film, the TV row after a show. See
[A row in more than one library](rows/how-a-row-is-filled.md#a-row-in-more-than-one-library).

By default a row is built from a person's 30 most recent watches, so the title it is named after is only
one of them. To tie the row to one watch, see
[Because you watched rows](rows/how-a-row-is-filled.md#because-you-watched-rows). For people with too little
history, see [People without enough watch history](rows/how-a-row-is-filled.md#people-without-enough-watch-history).

Renaming a row renames its Plex collection in place, so it keeps its shelf position and privacy.

### Row names in your language

Choose your language under **Settings → Defaults → Language for row names**. Shortlist then uses it for:

- the rows you have that still have the name Shortlist gave them. Most are renamed on Plex within a few minutes,
  and a row named after a title they watched changes on its next run. Names you typed stay, and a movie night keeps
  its name
- the name every kind of row starts with when you add one, such as "👥 Populært på denne server: Film" in Danish
- the name AI gives a row's list, from the next list it makes
- `{season}` in every seasonal row, from its next run ([season names](rows/seasonal.md#season-names-in-your-language))

You can choose Danish, Dutch, French, German, Italian, Norwegian, Polish, Portuguese (Brazil), Spanish or
Swedish. Shortlist's own screens and emails stay in English.

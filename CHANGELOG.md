# Changelog

All notable changes to this project are documented here. This project follows
[Conventional Commits](https://www.conventionalcommits.org/) and
[Semantic Versioning](https://semver.org/).

## [Unreleased]

**Upgrade notes.**

- Each text poster is drawn again on its row's next run. A row whose title the poster font can't draw keeps the picture it has: to get Plex's own back, set **Poster** to **Plex default**. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Weekly row suggestions are on after the upgrade, and so is the **Similar titles in your library** source unless you saved your own list of where picks come from.
- The first read of your libraries takes several minutes. The Docker image is about 320 MB bigger once unpacked: it now holds the model that finds titles alike, and the tools that make the clips for a **Titles to ask for** row. ([#168](https://github.com/stevezau/shortlist/issues/168))
- An older version of Shortlist can't read the database after this upgrade. An old version started on the upgraded database crashes and soon deletes the `pre-migration` backup file. To go back, do this in order:
  1. Copy the `pre-migration` file from `/config/backups` somewhere safe.
  2. Stop the container.
  3. Copy it over `shortlist.db`.
  4. Delete `shortlist.db-wal` and `shortlist.db-shm`.
  5. Only then start the old version.
- A run where only some people failed now sends the webhook alert **A run finished with failures** instead of **A run failed**. If you had **A run failed** ticked, the new alert is ticked for you.
- If you choose Trakt as the rating source for requests, check your minimum rating, because it now applies.
- In the picks email, a line of **Your message** or **How to ask** that starts with `- `, `1. ` or `# ` is now a list item or a heading, and `**words**`, `*words*` and `[words](https://example.com)` are bold, italic and a link. Reword such a line to keep it as it was. ([#404](https://github.com/stevezau/shortlist/issues/404))
- Scripts that call the API: an unknown field, an out-of-range value or a value of the wrong type is now refused with 422; `GET /api/system/debug` is gone; `preview_titles` (from `GET /api/users`), `last_run_id` (from rows), `due_at` (use `next_due_at`) and the `season`, `episode` and `episode_title` watch history fields are no longer returned, and the report's `avg_days_to_watch` is now `median_days_to_watch`, and `avg_days_to_watch_delta` is gone. An AI assistant plan or queued assistant run made before the upgrade must be prepared again.

### Added

- **Keep out titles already in** now works on ordinary rows for each person, such as Picked for You and Because you watched, not only AI rows. ([#455](https://github.com/stevezau/shortlist/pull/455), [#459](https://github.com/stevezau/shortlist/pull/459))
- A **Titles to ask for** row can be hidden when it has too few titles: turn on **Hide the row when it has too few titles** on the row. With 5 set, a row of 10 or more gets 5 films and 5 shows first for anyone who can open both libraries, where there are enough. Off by default. ([#455](https://github.com/stevezau/shortlist/pull/455), [#461](https://github.com/stevezau/shortlist/pull/461))
- Choose whether rows and emails call people by their Plex username or their name in Shortlist, or type the **Name they see** on a person's page. ([#436](https://github.com/stevezau/shortlist/issues/436))
- Turn on **AI assistants** under Settings → Connections, with no container setting and no restart. **Connect an app** gives you the text to paste for Claude Code, Codex and others, and an app on your home network can connect without `https://`. `SHORTLIST_MCP_URL` still works and takes the place of the address in Settings.
- **Settings → Requests** has its own menu, one page at a time, and opens with **How it works**. **Don't request these automatically** is now **Always ask me about these**, and covers titles people ask for too.
- **Turn new people on automatically**, a switch on the Users page, and a webhook alert when someone joins your Plex server. ([#382](https://github.com/stevezau/shortlist/issues/382))
- **OpenRouter**: sign in under setup or Settings → Connections to use Claude, GPT, Gemini or Grok models from one account. OpenRouter charges by use. ([#375](https://github.com/stevezau/shortlist/pull/375))
- After setup, **Good things to do next** and a **Get more from Shortlist** list on the Dashboard show what is left to set up. Hide any item, or the whole list. ([#375](https://github.com/stevezau/shortlist/pull/375))
- **AI plan**: sign in with ChatGPT, Claude or GitHub Copilot in setup or under Settings → Connections, no API key. It does every AI text job, including a list for each person, one list at a time and within your plan's limits. It can't draw AI posters, and AI web search needs Exa, SearXNG or Keenable. ChatGPT and GitHub Copilot show a short code to enter on their page; for ChatGPT you first turn on one switch in its security settings. ([#376](https://github.com/stevezau/shortlist/pull/376), [#386](https://github.com/stevezau/shortlist/pull/386))
- **Ask Shortlist**, a panel where you ask about your server, ask how to do something, or ask for a change. It answers from your server and the docs, including what one person watched, why a title was picked and whether anything is failing. Nothing changes until you click **Do it**. If it finds a bug in Shortlist, it writes a report for you to check and post on GitHub, and it points a privacy problem to the private report. It needs a connected AI, and says how to connect one.
- The **Library** page filters by IMDb rating, genre, age rating, country, year and length, sorts the results, and shows each title’s length and its IMDb and Rotten Tomatoes scores. You can type the filters too, as in “new sci-fi films, highly rated”, “space movies 2026” or “films under 90 minutes”.
- Library search understands “like”, “not” and “without”, as in “films like The Matrix but not Inception”. A title typed by its exact name also lists what you own that is most like it. ([#381](https://github.com/stevezau/shortlist/pull/381))
- With an AI connected, the **Library** page searches by mood or by several things at once, as in “feel good film for a rainy Sunday, nothing too long”. It asks first whether your AI may read your searches, and doesn’t send your titles for that. ([#409](https://github.com/stevezau/shortlist/pull/409))
- Search the **Library** page for one person: set **For** to them, and your AI picks titles you own that they haven’t watched, with a reason for each. **Look further with AI**, above the results, does the same for anyone. You can watch each look-up as it happens and turn the answer into a row your AI picks again each week. It needs a connected AI. ([#414](https://github.com/stevezau/shortlist/pull/414))
- An Explore row can be hidden from someone when too few titles fit: turn on **Hide the row when it has too few titles** on the row. New Explore rows start at 5 titles. ([#333](https://github.com/stevezau/shortlist/issues/333))
- If you reinstalled or replaced Plex, you can now connect the new server under Settings → System → Danger zone and keep your rows, people, settings and watch history. ([#323](https://github.com/stevezau/shortlist/issues/323))
- **Similar titles in your library**, a new place picks come from. It finds titles you own that are like what each person watched, worked out on your server. On by default. If you saved your own list of title sources, switch it on under Settings → Defaults. ([#168](https://github.com/stevezau/shortlist/issues/168))
- **Library page.** Search your own library from one box, by title (small misspellings are fine), person, genre or description. ([#168](https://github.com/stevezau/shortlist/issues/168))
- Titles people add to their Plex Watchlist can become requests, under Settings → Requests, with a weekly limit per person. It needs **Find missing titles**. Off by default. ([#291](https://github.com/stevezau/shortlist/issues/291))
- Shortlist can **email people a few titles they'd like**: some from their own rows with a **Watch on Plex** button, some your server doesn't have, or both. They request one on their Plex Watchlist or in Overseerr. Titles from their own rows favour the libraries each person has watched lately. Titles a person can no longer see on Plex are left out. Pick Gmail, Yahoo, iCloud or AOL and paste an app password, or use any mail server. It can go weekly, every 2 weeks or monthly, with your own subject and message, to an address you choose for each person, and with a link that stops the emails. Off until you set it up under Settings → Requests → Email. ([#291](https://github.com/stevezau/shortlist/issues/291), [#437](https://github.com/stevezau/shortlist/issues/437))
- The picks email settings are four tabs, **What's in it**, **Words**, **Look** and **Sending**, beside a preview of one person's email. ([#404](https://github.com/stevezau/shortlist/issues/404))
- The picks email can be **Light** or **Dark**, with your own button colours and a banner or a logo. ([#404](https://github.com/stevezau/shortlist/issues/404))
- You can write the picks email's **Headline**, **Inbox line**, **How to watch**, **Closing line**, section titles and button words, or leave the standard words out. **Your message** can be 1500 characters long. ([#404](https://github.com/stevezau/shortlist/issues/404))
- `{user}` (their name), `{title}`, `{titles}`, `{date}` and `{month}` work in the picks email's subject, inbox line, headline and message boxes. ([#404](https://github.com/stevezau/shortlist/issues/404))
- Titles in the picks email show their IMDb and Rotten Tomatoes scores where there are any, each a link. Scores of titles to request need a free MDBList key. ([#404](https://github.com/stevezau/shortlist/issues/404))
- The picks email's message boxes take bold, italic, links, lists, headings and buttons. ([#404](https://github.com/stevezau/shortlist/issues/404))
- The picks email can use your own HTML template, which you edit yourself or change by telling your AI what you want. Earlier versions are kept, and a template with a mistake can't be saved. ([#404](https://github.com/stevezau/shortlist/issues/404))
- **Send this to me**, under the picks email's preview, sends you what is on screen for the person chosen, before you save. ([#404](https://github.com/stevezau/shortlist/issues/404))
- The picks email can hold only movies or only shows. With both, **At least one of each** swaps the last title of a part that would be all movies or all shows (off by default). ([#404](https://github.com/stevezau/shortlist/issues/404))
- Each title in the picks email can say what it is about and whether it is a movie or a show, and you can leave out why it was picked, its genres and its scores. ([#404](https://github.com/stevezau/shortlist/issues/404))
- The picks email has a **Time**, and a **Custom** schedule that takes plain words or a cron, at most once a week. ([#404](https://github.com/stevezau/shortlist/issues/404))
- **Send now…** sends the picks email to the people you tick. ([#404](https://github.com/stevezau/shortlist/issues/404))
- **Skip people who have gone quiet** leaves people out of the scheduled picks email when they have watched nothing since their last one. Off by default. ([#404](https://github.com/stevezau/shortlist/issues/404))
- A person's picks email can go to more than one address: type up to 5 in **Email address** on their page, with `;` or `,` between them. ([#404](https://github.com/stevezau/shortlist/issues/404))
- With Watchlist requests on, the Requests page has **Asked for**, the titles on people's Plex Watchlists, and **Suggested**, what Shortlist found or showed people that nobody has asked for yet. The number in the sidebar and the alerts count only what people asked for. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Who asked**, a tab on the Requests page: what each person was shown, added to their Watchlist, got and watched. ([#291](https://github.com/stevezau/shortlist/issues/291))
- A **Titles to ask for** row shows people titles your libraries don't have, and adding one to their Plex Watchlist asks for it. Off until you press **Turn on** under Settings → Requests → Titles to ask for, which also switches on **Find missing titles** and **Watchlist requests**. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Titles to ask for** rows and the picks email now follow **Recent releases**, so they show fewer old titles at the default setting. The row can have its own value. Titles waiting on the Requests page come first, for the people whose rows wanted them. ([#435](https://github.com/stevezau/shortlist/pull/435))
- A **Titles to ask for** row can have its own **Released between** and **Lowest rating** limits, and **Tell the AI what to look for** says what kind of titles to pick for it. ([#446](https://github.com/stevezau/shortlist/pull/446))
- A **Titles to ask for** row can have AI find its titles for each person, instead of or as well as the ones your rows found. ([#448](https://github.com/stevezau/shortlist/pull/448))
- For a **Titles to ask for** row that has AI find titles, the AI now looks for anyone short of films or of shows, or of new titles when **Recent releases** prefers newer ones, and their row is chosen again when it finds enough. ([#456](https://github.com/stevezau/shortlist/pull/456))
- The AI that picks titles for a **Titles to ask for** row is told more firmly to prefer newer or older titles the further **Recent releases** leans. ([#456](https://github.com/stevezau/shortlist/pull/456))
- With Plex Pass, a title you or a Plex friend adds to a Watchlist is noticed within seconds. ([#291](https://github.com/stevezau/shortlist/issues/291))
- Shortlist can email someone when it gets the request they made on their Plex Watchlist, and again when the title is ready to watch. Two switches under Settings → Requests → Titles to ask for, off until you turn them on. ([#291](https://github.com/stevezau/shortlist/issues/291))
- Those two emails can have your own words and your own HTML template. Settings → Requests → Email shows the account they go from and all three emails, each with a preview and **Send this to me**. ([#404](https://github.com/stevezau/shortlist/issues/404))
- A **From your watchlist** row is built again within minutes when a title on that person's Watchlist arrives. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **AI row**: say what the row should be, then keep the same list or have the AI look things up and make a new one every 1 to 90 days from titles your libraries hold. It can also name titles to ask for. The AI settings are the first section when you open the row. ([#291](https://github.com/stevezau/shortlist/issues/291))
- An AI row can take the name the AI picks for its list, or keep a name you type. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Add a row** scrolls to what to fill in next when you pick a kind of row.
- **AI row** examples, simple and detailed, under the request box. An example also sets whether the list changes, and if it does, how often and who it is for. ([#291](https://github.com/stevezau/shortlist/issues/291))
- On an AI row with new lists, the row's limits are under **Rules for every list**, next to the request, and **What it can look at** and **AI use** fold to one line. ([#291](https://github.com/stevezau/shortlist/issues/291))
- The AI can search your library by Rotten Tomatoes score when it makes a new list or picks titles on the **Library** page, as in “films critics hated and audiences loved”. ([#291](https://github.com/stevezau/shortlist/issues/291))
- AI rows that make new lists follow the row's years, running time, **Lowest rating** and newer titles settings, including a row for everyone.
- Setup now has **Choose your rows**: answer two questions, see real titles from your library, then use the rows. On the Rows page, **Suggest rows** does the same any time.
- **Ideas from your AI**: under **Rows → Suggest rows**, press **Find ideas**. Your AI suggests rows from what is in your libraries and what people here watch, with real titles and the counts behind each idea. It needs a connected AI.
- **Movie night together**: one row of films none of the chosen people has seen, shown only to them and removed afterwards. ([#291](https://github.com/stevezau/shortlist/issues/291))
- A row can **Refresh when someone watches** a film, an episode, a season or a show. Off by default. ([#291](https://github.com/stevezau/shortlist/issues/291))
- The **Rows** page suggests changes once a week, such as turning off a row nobody plays from. Nothing changes until you accept. On by default; switch it off under Settings → System. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **From your watchlist** rows no longer need Overseerr for you or your Plex friends. ([#291](https://github.com/stevezau/shortlist/issues/291))
- A **Because you just finished** row template, and an **AI names similar titles** source. Off until you add them. ([#291](https://github.com/stevezau/shortlist/issues/291))
- A row Plex sorts can **Hide titles each person has watched**. Off by default. ([#291](https://github.com/stevezau/shortlist/issues/291))
- A **Popular on this server** row can count only the last 30 or 90 days of watching. New ones start at 30 days; existing rows count all time. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Single sign-on**: connect your Authentik, Authelia or other OpenID Connect account under Settings → System, and sign in with it instead of Plex. Off until you set it up. ([#289](https://github.com/stevezau/shortlist/issues/289))
- A setting, `curator.image_model`, chooses which model draws AI posters.
- A run now shows which sources failed (for example an AI key that stopped working), with one alert, and AI web search has a **Test web search** button.
- The Jobs tab can run and schedule **Pick new row themes** and **Show and hide rows for today**.
- **How we picked** lists each watchlist title and why it is or isn't in the row.
- The errors alert opens a new **Errors** tab on the Activity page that lists what it counted.
- A finished run has **Run again**, which repeats the same people, rows and dry-run setting.
- **Clear errors** on the Activity page empties the Errors tab and the bell. Nothing is deleted, and cleared errors can be shown again. Failed background jobs can be dismissed on the Jobs tab.
- Anyone with their own Plex profile picture now shows it beside their name. The others keep their initials.
- A run now says when an AI row set aside its don't-repeat or keep-out rules because nothing new was left.
- **Show titles in** under Settings → Requests shows each request's title, description and poster in the language you pick, with English where TMDB has no translation. ([#303](https://github.com/stevezau/shortlist/issues/303))
- **Language for row names**, under Settings → Defaults: choose one of 10 languages, and your rows are named in it, including the ones AI names. Rows you have that still have the name Shortlist gave them are renamed too. `{season}` follows it in every row, so Christmas reads "Jul" in Danish. English unless you change it. ([#335](https://github.com/stevezau/shortlist/issues/335))
- Valentine's Day, Halloween and Christmas can be renamed, for a word you prefer or a language Shortlist doesn't have. Press **Rename** beside the season on a Seasonal row. ([#335](https://github.com/stevezau/shortlist/issues/335))
- **From your watchlist** and **Your requests** rows can hold up to 200 titles in each library. The templates still start at 20. ([#334](https://github.com/stevezau/shortlist/issues/334))

### Changed

- The page of a run in progress counts the people done, in progress and waiting, and shows each person's rows as they are built.
- **Who sorts this row** can now be Plex on **From your watchlist** and **Titles to ask for** rows, so they open faster in large libraries. Shortlist stays the default.
- Every card under Settings → **Connections** says what the service is for, connected or not.
- On a changed setting, the underlined "Use default (…)" text is now a **Reset** button beside the setting's name.
- **Have an issue?** opens on the common problems and switches its checks on when you use one. With an AI connected, you can describe the problem there and **Ask Shortlist** looks for the cause.
- Opening GitHub from the star icon in the sidebar counts as your answer, so the bell never asks for a star afterwards. A middle click on the icon or on a link in the bell counts too.
- An AI row that keeps one list now fills up with the films that match it most closely, so fewer loosely related films get in.
- Setup says at the start that you need Plex Pass and shows what a row looks like. At the end, **Go to dashboard** is above everyone's results instead of under them.
- **Ask Shortlist** keeps **Do it** in view, gives a row's schedule as a time, and says when a new row goes on Plex.
- The privacy sync and the **Privacy** page finish sooner on a server with hundreds of rows.
- When someone starts or stops playing something, Shortlist checks only that person's plays instead of everyone's, which is less work on a server with a long history.
- **Run now** on a row or a person while everyone is paused says so and starts nothing.
- The dashboard chart follows the range you pick: days for 7 and 30 days, weeks or months beyond that.
- The dashboard shows how much of what people watched came from their rows, instead of how many titles were delivered. **Typical time to watch** counts from when a title joined the row, and **Most watched** names the range it covers. ([#392](https://github.com/stevezau/shortlist/pull/392))
- **Recently watched** goes by each person's latest play, so a series started months ago moves back to the top when they watch another episode.
- **Most watched** is now **Most watched from your rows** and names the row each title came from.
- The menu order is Dashboard, Rows, Users, Library, Privacy, Runs, Requests, Activity, Settings, Have an issue.
- Under Settings → Defaults, **Title sources** is now **Where picks come from** and the sources have plainer names, such as **Similar titles (TMDB)** and **AI names similar titles**.
- **Fill in the gaps automatically** under Settings → Requests is now called **Find missing titles**.
- AI has one card under **Settings → Connections**, with the same choices as setup: API key, OpenRouter, AI plan or your own server. One is in use at a time. A new one is tested before it replaces it. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Choosing rows in setup takes one press with **Use the suggested rows**. Choose Shortlist's posters or Plex's own, and see how many titles each row holds and how often they change. Rows made there change some titles every night unless the row says otherwise. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Switching on **Find missing titles** asks **What downloads without asking you?**, one question that covers titles Shortlist finds and titles people ask for. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Titles under **Always ask me about these** are no longer shown to people in the **Titles to ask for** row or the picks email. They wait for you on the Requests page. ([#444](https://github.com/stevezau/shortlist/pull/444))
- Every AI assistant connection is now **View only** or **Manage Shortlist**. The upgrade disconnects any other, such as one made through the API with its own permissions: connect it again under **Settings → Connections → AI assistants**.
- Adding a row asks who gets it the same way the row editor does.
- The **Movie night** row template is now called **Weekly films**. Rows you already made keep their name.
- **Last run** on the Users page leaves out runs that skipped the person.
- You stay signed in while you keep using Shortlist. A sign-in used to end after 14 days; opening Shortlist now restarts them, for up to 90 days. ([#289](https://github.com/stevezau/shortlist/issues/289))
- A row now comes up short when it has few good matches instead of adding loosely related titles. A **Watch it again** row offers a series only once 80% of its episodes have been watched.
- Posters that use a name, a watched title or someone's own theme are now drawn with Shortlist adding the text, so your image provider never sees it. Those posters are generated once more.
- Generated posters that nothing has used (30 days for text, 400 for AI) are deleted each night. Uploaded images are kept.
- An assistant's **archive** now only hides sent requests. Removing waiting or rejected titles is a separate **delete** action. Turning on AI web search for every row through an assistant needs paid AI permission and your approval.
- Removing someone who has left your server also erases their watch history and personal details, and they can't be switched back on.
- Text posters now draw accented, Greek and Cyrillic letters.
- A run's page is simpler: **People** shows one person at a time with their titles in order, and **Rows** has one line for each row.
- Every page is plainer. Items sit in one list, healthy states say nothing, and problems are written in words where they happen.
- **Users** has one line for each person, and **Privacy** folds the accounts that are fine into one sentence. Anyone with a problem, or who couldn't be checked, is still listed by name.
- The Rows list shows each row's name as people see it. In the row editor, the save bar appears only when something is unsaved.
- A row's page has its section menu across the top, so the settings get the full width.
- Leaving a row's page or Settings with unsaved changes now asks first.
- The dashboard no longer has **Worth a look**, and **Most watched** sits under the chart.
- **Requests** sits just below **Impact** on the dashboard.
- **Recently watched** shows the row's name as that person saw it, such as "Movies Like Dune" or "Christmas Movies".
- The menu shows how many requests are awaiting approval.
- The dashboard's **Dry run** button has moved to **Runs → Run selected rows**, where you can also try a single row.
- **How we picked** starts with the picks. The steps behind them open when you click them.
- Run pages, run lists, the Rows page, a row's results, the dashboard and the movie night preview load faster on large servers. One slow page no longer holds up the others.
- Screen reader and keyboard use is better across rows, runs, settings and the people lists.
- Wording, counts, durations, tabs and copy buttons now read the same on every screen.
- The Sent tab names the app a title was actually sent to. Titles with no recorded send, such as ones sent by 1.10.0 or earlier, show **Sent** with no **Open in** link.
- The API no longer has the `pin_top` row field or `GET /api/report/engagement`. A request that still sends `pin_top` is refused. Use `hub_anchor` to place a row.
- A pick's reason is never longer than 180 characters once it names a film series or an actor.
- **Run now** and **Run all rows now** become **See the run** while a run of every row is waiting or going. ([#291](https://github.com/stevezau/shortlist/issues/291))
- When someone has no titles in a row, their page and the run's page say why, for example that they haven't watched any films. ([#291](https://github.com/stevezau/shortlist/issues/291))
- Searching Settings finds more, such as "quality", "language" and "schedule". ([#291](https://github.com/stevezau/shortlist/issues/291))
- In **Settings → Connections**, **Save** waits until you change something. ([#291](https://github.com/stevezau/shortlist/issues/291))
- Setup shows who can't get a row because of their Plex restriction profile, and leaves them out of its counts. ([#291](https://github.com/stevezau/shortlist/issues/291))

### Fixed

- A row named after a watch, such as **Because you watched**, fills up with titles like that watch first. Other titles, such as ones from genres they watch a lot, only fill what is left. ([#460](https://github.com/stevezau/shortlist/pull/460))
- The **Runs** page no longer keeps saying a run failed once a later run has rebuilt the same rows for the same people. Until then it names the run, links to it and has a **Dismiss** button. ([#452](https://github.com/stevezau/shortlist/pull/452))
- A failed shared row stays reported until a run for everyone rebuilds it. A run for chosen people no longer clears the alert. ([#457](https://github.com/stevezau/shortlist/pull/457))
- With **Only these** languages set for requests, the picks email and the **Titles to ask for** row no longer offer titles in other languages. ([#428](https://github.com/stevezau/shortlist/pull/428))
- A show that Plex names with its year, such as “Lost in Space (2018)”, shows the year once. ([#423](https://github.com/stevezau/shortlist/pull/423))
- **AI web search** in Connections no longer says Gemini uses its own web search. Gemini answers from what it already knows, and the app and docs now say so. ([#389](https://github.com/stevezau/shortlist/pull/389))
- On the **Users** page, the “Checking request sources…” line is no longer half hidden by the box above it. ([#402](https://github.com/stevezau/shortlist/pull/402))
- Choosing titles and making clips for a **Titles to ask for** row now waits while Plex is down. ([#454](https://github.com/stevezau/shortlist/pull/454))
- A scheduled run that fails because Plex is down starts again once Plex answers, at most twice and within 8 hours of the run starting. ([#454](https://github.com/stevezau/shortlist/pull/454))
- On the **Users** page, **Select people** and a search no longer push the buttons onto a line of their own. **Select visible** is now in the bar above the list, with **Pause rebuilding** and **Resume rebuilding**. ([#401](https://github.com/stevezau/shortlist/pull/401))
- **Copy** buttons now work when you open Shortlist over plain http, as most home servers do. ([#384](https://github.com/stevezau/shortlist/pull/384))
- Going between pages with full page loads could leave Shortlist hanging for up to 30 seconds. ([#384](https://github.com/stevezau/shortlist/pull/384))
- The end of setup now names a row for everyone that wasn't built or had a problem, and says why. ([#384](https://github.com/stevezau/shortlist/pull/384))
- In setup, pressing **Next** on **Users** before everyone had loaded left nobody switched on, so no rows were built. **Next** now waits for the list.
- The results at the end of setup no longer show one person the same poster twice.
- When Plex doesn't put someone's rows on Home, or plex.tv doesn't confirm their share filter, the run page and setup name the failure beside that person. ([#373](https://github.com/stevezau/shortlist/pull/373))
- A new row, such as a movie night or someone's first row, is hidden from everyone else before it is created. It can show in the library's Collections tab only for the few seconds Plex takes to label it. A run with several new people can also finish sooner. ([#340](https://github.com/stevezau/shortlist/pull/340))
- Someone who joins your Plex server stops seeing other people's rows within about half a minute, instead of up to half an hour. You can also hide them from the first second: see [When someone new joins](https://shortlistapp.dev/guides/people-and-sharing/#when-someone-new-joins). ([#327](https://github.com/stevezau/shortlist/issues/327))
- Plays a device reports days late, such as offline watching, are now counted.
- **Lowest rating** now keeps a title shown with exactly that rating. A film shown as 7.0 was sometimes left out of a row set to 7.
- Building several rows for everyone at once reads the watch history once, so previews with two or more of them finish sooner.
- On a new install, rows now update every night once you finish setup. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Last run** on the Users page shows the last finished run while a new one is waiting or going. ([#291](https://github.com/stevezau/shortlist/issues/291))
- The bell counts the rows someone can see the same way as the dashboard, Users and Privacy. ([#291](https://github.com/stevezau/shortlist/issues/291))
- When the disk Shortlist saves on is full, it says so instead of showing a database error. ([#328](https://github.com/stevezau/shortlist/pull/328))
- An AI row in two libraries of the same kind, such as Movies and Kids Movies, no longer comes up short in the smaller one. ([#333](https://github.com/stevezau/shortlist/issues/333))
- A row that has nothing on Plex, such as one you just switched back on, says **Not on Plex until it next builds** instead of showing its last build. ([#328](https://github.com/stevezau/shortlist/pull/328))
- The menu for one title on the Requests page no longer opens off the side of a phone screen. ([#291](https://github.com/stevezau/shortlist/issues/291))
- **Show 50 more** on a person's Watched tab works past 200 titles.
- Opening the Uninstall page no longer fills **Changes on Plex** with lines for changes that never happened.
- A background job that failed after you dismissed a newer failure is shown again, and the bell names jobs the way the Jobs tab does.
- A count of one reads in the singular, such as "1 collection" or "1 rating".
- Deleting, muting, renaming or resetting the poster of a row no longer touches another row's collection that still has the same name, for example after a rename that failed on Plex. A row held back this way is no longer listed as delivered.
- AI posters work again after OpenAI and Google shut down the image models Shortlist used.
- AI web search on OpenAI now asks every GPT-5 and later model, except the pro, chat and search ones, for quick answers, so slower models are less likely to time out.
- Choosing Trakt as the rating source for requests now works. Before, every title passed your minimum rating.
- When Plex or plex.tv doesn't answer, a person's existing rows are left alone instead of being replaced with popular titles or removed.
- Uninstall removes only Shortlist's own entries from share filters, so restrictions you added or changed since installing are kept. It also deletes Shortlist rows that have lost their label, and leaves share filters in place while any row is still on Plex.
- Unpausing someone no longer puts back a row they had muted, or one you had switched off, while its removal is still waiting.
- After an uninstall, the scheduled privacy sync no longer adds Shortlist's labels back into share filters.
- When Plex may not have applied the restored share filters, the Uninstall page says so.
- If one of someone's share filters can't be read, Uninstall still clears the other one and names the person on the page.
- A share-filter change that failed or was interrupted is now sent again before any row is shown, and one that plex.tv answered too late is listed in Activity.
- A shared row limited to some people stays hidden from everyone else when Plex fails to list it. People invited back have other people's rows hidden from them as soon as the people sync sees them.
- A row Plex creates while reporting an error is deleted straight away, and rows Plex can't hide are removed even when a later library fails to read.
- One account with a share filter or label Shortlist can't handle no longer stops the run for everyone. A rule of yours that a Shortlist rule was switching off applies again.
- Privacy warnings now stay until a run or privacy sync measures again, update after the half-hourly sync, and tell apart two accounts with the same name.
- Copying watch history from an account with nothing watched no longer un-marks everything on your watching account. Undo now covers TV shows and checks that it worked.
- A watch history copy is refused when Plex returns an incomplete list, so titles it left out are no longer un-marked on your watching account.
- Watch history copies now keep the true date of each play, report and retry failed writes, and are refused onto an account that already has its own row.
- Stopping the container during a database upgrade no longer leaves it half done, and a container that keeps failing to start no longer replaces your backups with copies of the current database.
- Backups now keep the number you chose instead of cutting back to 10 (the copy made before an upgrade is also kept for 7 days). Restoring a backup from a newer version is refused with your database kept.
- If `secret.key` is lost, you can sign in and enter your keys and tokens again, and screens that need one name it.
- Safe mode and dry runs now stop **Send** on the Requests page, API job previews, row renames and request actions from changing anything.
- A request that never reached Radarr, Sonarr or Overseerr is tried again on the next run. A refused one shows the reason and waits a week, or retries when you change the quality profile, folder or request-as account.
- One failed or unreadable reply from Radarr, Sonarr, Overseerr or MDBList no longer stops the rest of a run or its requests, and a sign-in or proxy page is no longer recorded as a sent request.
- Stopping a run now stops it sending requests. With Overseerr chosen but not connected, wanted titles wait in the Requests inbox.
- A **Your requests** row is left as it was when Overseerr, Radarr or Sonarr can't be read, and no longer shows titles Shortlist added itself or another person's titles. A newer pending season no longer hides one that has arrived.
- Radarr, Sonarr and Overseerr addresses with a username and password now work, and a mistyped address or port gives a clear message.
- When MDBList is down, rows are ordered by TMDB ratings and only titles it has already rated are requested. When its daily lookups run out, both use TMDB ratings. The run says so.
- An AI model list that can't be read now shows **Couldn't list models**. Claude no longer offers a built-in list in its place.
- Blocking a movie no longer blocks the show with the same TMDB number. Rows of people who have blocked a title or have excluded genres rebuild once.
- A film and its remake now count as two titles, a title rotated out of a row no longer comes straight back, and picks for new people respect excluded genres and what they have watched.
- Excluded genres now apply to titles only Trakt suggested, genre avoidance weighs recent watches more, counts every genre of a library title and no longer marks film genres because of TV watching, and a pick's reason names only genres it really shares.
- TMDB discover suggests titles from any of a person's top genres, and AI web search credits titles with non-Latin or accented names.
- A row whose only source isn't set up is left as it is and the run says what is missing. One failed TMDB or Trakt lookup no longer drops the other suggestions.
- A row set to lean older no longer has Claude, GPT or Gemini search mainly for new releases.
- A refresh of a row with few matches keeps more of the last picks so it doesn't arrive short, and a new person's row follows **Newest released** and the release year limits.
- A stalled or unreachable AI or web search service no longer holds up other people, is retried less, and is reported as such. Failed AI replies are counted in token totals.
- Changes to an AI row stick: removed limits stay removed, titles you added stay yours, and a long list can still be saved.
- A schedule set for a time the clocks skip or repeat runs once. A run or job that fails to start is retried and then reported, and short schedules no longer pile up identical runs.
- Background jobs no longer get stuck, run twice or restart for ever, and Shortlist no longer freezes while Plex, DNS or a busy database is slow.
- Adding a row on a server with a long run history no longer stalls other work.
- Stopping the container now tells a running run to stop. Set `stop_grace_period: 2m` to give it time to finish. Unfinished scheduled runs resume, and cancelled ones stay cancelled.
- A renamed or removed row waits for a run in progress before changing Plex, and a queued removal no longer acts on a person or row you switched back on.
- A watch history sync that fails now shows as failed and is retried, and one library that can't be saved no longer stops a person's others.
- People who have left or been removed are no longer built for or counted as enabled, and their nicknames can be reused.
- Clearing run history no longer lets a new run reuse an old run's number.
- Run pages, run lists, logs and Activity now report the right rows, people, counts, times and reasons, including for shared rows.
- Alerts no longer disappear or repeat wrongly, open the right page, and say which rows or errors they mean.
- Saving settings no longer undoes changes made in another tab or by an assistant, and setting boxes save when you leave them or press Enter.
- Schedules that can't be read as typed are refused instead of saving something different, and leaving a schedule box unchanged no longer saves it.
- The message that a job has started goes away after 5 seconds, and you can close it sooner. It shows at the bottom centre, away from the main button on most pages.
- Failed actions across the dashboard, rows, requests, users and jobs now show why and offer a retry, instead of looking done or loading for ever.
- Setup no longer loses saved progress, re-enables people you switched off, or offers a server that was only shared with you, and it says when Plex or plex.tv can't be read.
- Pressing **Override** on a row's person tag, amount of a show or language now starts on your server's setting, so saving changes nothing until you do.
- Picking **First seasons**, **Last seasons**, **Pilot episode** or **Add unmonitored** while **Every season** is ticked now unticks it.
- The row editor and row cards no longer show or save wrong values for libraries, placement, shared-row audiences or overrides.
- The **Have an issue?** checks and support report no longer blame the wrong thing or give an all-clear when something couldn't be read.
- The app no longer shows a blank page after an update or a release notes error, and several open tabs no longer stall it.
- AI assistant connections work over plain HTTP, expired ones can be disconnected, and their run reports include failed runs.
- Signing in with a Plex account that doesn't own the server now shows why straight away, and how to switch accounts.
- A share filter you edit in Plex Web while a run is in progress is no longer overwritten with its old value.
- Unraid's Community Apps no longer reports "Template could not be read" for Shortlist.
- The dashboard opens faster on a server with a long history. ([#400](https://github.com/stevezau/shortlist/pull/400))
- On a server with a long history, a row's page shows sooner when the row was built and how many picks were watched. ([#403](https://github.com/stevezau/shortlist/pull/403))
- Switching the dashboard's time range is quicker: the other ranges load in the background. ([#400](https://github.com/stevezau/shortlist/pull/400))
- A first run for a lot of people finishes much sooner.
- If Shortlist stops in the middle of a run, everyone's share filters are put right as soon as it starts again.
- Setup offers the Plex sign-in again when your server refuses the one you used.
- When the AI provider refuses a request, writing a theme now says why: a refused key, no credit left, a used-up limit, an unknown model or a reply that took too long.
- A slow AI server on your own network is no longer sent the same request twice.
- Switching a person or a row on or off, or saving settings, waits at most 20 seconds for a slow Plex. The work carries on in the background.
- A failed webhook test says what to check instead of showing a Python error.
- **Hide titles each person has watched** now leaves out each person's own watched titles. Rows you already have change on their next run. ([#453](https://github.com/stevezau/shortlist/pull/453))
- A schedule that can never run, such as 31 February, is refused.
- Emoji in the title of a text poster no longer come out as empty boxes.
- A text poster no longer shows empty boxes for letters its font can't draw, such as Chinese or Arabic: the subtitle or the `{top_seed}` title is left out, or the row gets no poster. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Renaming a row, or changing the language rows are named in, also changes the name on its text or AI poster when the poster’s title is the row’s name. ([#375](https://github.com/stevezau/shortlist/pull/375))
- Testing an OpenRouter connection now fails when the key is wrong, and says so when the account has no credit. ([#375](https://github.com/stevezau/shortlist/pull/375))
- The bar above a text poster's title is centred. ([#375](https://github.com/stevezau/shortlist/pull/375))

### Security

- A Plex sign-in now signs in only the browser that started it, so nobody else can collect your session when you approve it. Signing in from the login page works as before. A script that starts a Plex sign-in must now send `x-shortlist-csrf: 1` and keep the cookie it gets back.
- The image ships updated versions of Pillow, pyasn1, joserfc, certifi and opentelemetry-api, which had known vulnerabilities.
- Changing the AI provider or server address without typing a key now clears the saved key, so it is never sent to the new server. When only a server address changes, Settings and setup say so before you save.
- Keys, tokens, passwords and service addresses are now masked in run errors, logs, audit entries, support reports and downloads.
- A server address with a backslash, space or control character is refused, so it can't pass the address check and then reach a different host.
- Request bodies over 8 MB are refused, flooding assistant sign-ups no longer blocks new connections, and Shortlist also refuses to fetch IPv6 cloud metadata addresses.
- An assistant always needs permission to switch a row on or to send requests by itself.
- A second, unused copy of your Plex token is deleted from the database, and tokens from signing in are dropped once your server is linked.
- Testing a new Plex address no longer follows redirects, and a different Plex server can no longer be linked over the current one.
- Activity now records who changed API access, single sign-on, support mode, backups, people and row posters.

## [1.18.1] - 2026-12-14

### Fixed

- Titles the server owner watched elsewhere count as watched while the server holds only their Agregarr trailer, but Shortlist read only the first 20 titles of each Plex Discover answer, so some were still picked. It now reads them all, and the run log shows how many titles Discover answered. ([#260](https://github.com/stevezau/shortlist/issues/260))
- Work queued while another job is finishing, such as the share-filter update after **Sync now**, now runs straight away instead of waiting up to a minute. ([#278](https://github.com/stevezau/shortlist/pull/278))
- Stopping the container no longer hangs when a background job finishes at the same moment. ([#280](https://github.com/stevezau/shortlist/pull/280))

## [1.18.0] - 2026-12-13

### Added

- **Who sorts this row** in the row editor: let Plex sort a row by its own rating, release date or shuffle, so it opens faster in large libraries. Shortlist stays the default. ([#266](https://github.com/stevezau/shortlist/pull/266))

### Changed

- A run in progress shows each person's steps (watch history, candidates, AI, writing to Plex), who is in progress and who is still waiting, and what each Plex write is changing. ([#269](https://github.com/stevezau/shortlist/pull/269))
- Most share filters hold a few group exclusions however many people share the server. Accounts left alone, with a restriction profile, with an allow list, or that Shortlist can't read or write keep one exclusion per person. Set `privacy.group_labels` to `off` to keep one exclusion per person. See [Group labels](https://shortlistapp.dev/reference/concepts/#group-labels). ([#262](https://github.com/stevezau/shortlist/pull/262))

### Fixed

- A row Plex creates without its label during a run is removed before the share filters are written (when Shortlist can read Plex), so every account's filter keeps its few group exclusions instead of one per person. ([#274](https://github.com/stevezau/shortlist/pull/274))
- **Follow** on a run's Log tab stays on when you open the tab. A **Jump to latest** button appears when you turn it off. ([#269](https://github.com/stevezau/shortlist/pull/269))
- A film or show the server owner watched elsewhere now counts as watched for them while the server holds only its Agregarr trailer. Shortlist now checks Plex Discover for those titles each run. ([#260](https://github.com/stevezau/shortlist/issues/260))
- A film or show someone watched stays watched after it leaves your server, so its Agregarr trailer is no longer picked for them. Watches Shortlist had already dropped can't be restored. ([#226](https://github.com/stevezau/shortlist/issues/226))

## [1.17.0] - 2026-12-10

### Added

- A **From your watchlist** row: each person's own Plex watchlist titles that are in your library and unwatched. Needs Overseerr connected under **Settings → Connections**, and each person must have signed in to Overseerr with Plex at least once; anyone who hasn't gets no row. ([#244](https://github.com/stevezau/shortlist/pull/244))

### Changed

- The Requests page shows a page at a time, 10 to 200 titles as you choose, so Sent and Rejected list every title however many are waiting. You can select every title across all pages, and sending a long selection goes 25 at a time with a Stop button. ([#241](https://github.com/stevezau/shortlist/issues/241))
- `GET /api/requests` now returns one page of one tab as `{items, total, counts, languages, people, media}` instead of a plain list. Filters are query parameters, and `GET /api/requests/ids` lists every matching id. Breaking for scripts that call the API; see the API reference for how to migrate. ([#241](https://github.com/stevezau/shortlist/issues/241))
- Requests search matches accented letters in any case, so "élite" finds "Élite". ([#241](https://github.com/stevezau/shortlist/issues/241))
- A `%` or `_` typed in the Requests search is matched as itself. ([#241](https://github.com/stevezau/shortlist/issues/241))
- Runs finish sooner on servers where a row swaps many titles a night. Shortlist now takes a row's old titles out of Plex four at a time.
- The dashboard, run, rows, requests, users, privacy, settings and setup pages drop repeated and filler text. Every fact you act on, including the privacy notes, stays.

## [1.16.3] - 2026-12-06

### Added

- The sidebar can fold down to icons with the button at its top, and remembers the choice in your browser. Sign out shows when it is open. ([#222](https://github.com/stevezau/shortlist/issues/222))
- Help, Have an issue, Star on GitHub and Buy me a coffee are now a row of icons at the foot of the sidebar. ([#222](https://github.com/stevezau/shortlist/issues/222))
- A sent title now has a **Request again** button on the Sent tab. It moves the title back to Waiting so it can be sent again. ([#222](https://github.com/stevezau/shortlist/issues/222))
- A week after Shortlist first delivers rows, the bell asks once for a GitHub star. Pressing the button or dismissing it ends the ask. ([#222](https://github.com/stevezau/shortlist/issues/222))

### Fixed

- A dismissed "Watching on this admin account?" note on the Users page now stays dismissed, however many alerts you dismiss after it.
- Requests now lists only the sends Shortlist could not confirm, under "Sends we couldn't confirm". Sends in progress and sends that succeeded no longer appear there. ([#222](https://github.com/stevezau/shortlist/issues/222))
- A requested-by tag that names an Overseerr account already matched to someone else is now ignored instead of crediting one of them. ([#214](https://github.com/stevezau/shortlist/issues/214))
- A person's chosen Overseerr account is now checked against the account you picked. If Overseerr is reset and gives that number to someone else, the choice is ignored and the requests panel says so, instead of putting their requests in the wrong person's row. Choosing an account needs Overseerr to answer. ([#181](https://github.com/stevezau/shortlist/issues/181))
- Every change to a person's settings is now recorded in the event log that goes into diagnostics, including an Overseerr account taken from a person who left. ([#181](https://github.com/stevezau/shortlist/issues/181))
- AI web search no longer spends picks on titles a person has already watched, including titles Plex lists with the year, such as "Bluey (2018)".

## [1.16.2] - 2026-12-06

### Added

- The log now warns once per library when Plex reports watch dates more than a day ahead of this host's clock, with how many and the newest, so a clock that has drifted is easy to spot. ([#217](https://github.com/stevezau/shortlist/issues/217))

### Fixed

- A "Requested by tag" that names an Overseerr account you chose for someone else no longer credits titles to either person. The requests panel lists it under No one, with the note "Fits more than one person". ([#214](https://github.com/stevezau/shortlist/issues/214))
- A watch dated more than a day in the future no longer puts its title first among the titles a person's picks come from. The title still counts as watched, and this covers watches already stored. ([#213](https://github.com/stevezau/shortlist/issues/213))
- On a person's page, an Overseerr account held by someone who has left the server now shows as free to choose. ([#203](https://github.com/stevezau/shortlist/issues/203))
- AI web search through OpenAI returns titles again on `gpt-6` models, the default since 1.16.0. Each search used to time out, so rows got no picks from AI web search. ([#198](https://github.com/stevezau/shortlist/issues/198))
- An AI web search through OpenAI or Gemini that times out or is rate limited is no longer run a second time. ([#198](https://github.com/stevezau/shortlist/issues/198))

## [1.16.1] - 2026-12-03

### Added

- Runs now name a smart collection in Plex that slows every row change, and say how to fix it.

## [1.16.0] - 2026-12-02

### Added

- A "Your requests" row now updates within minutes of a request landing. Every 5 minutes Shortlist checks Overseerr for requests completed in the last 24 hours and updates that person's row, at most once an hour. A new **Update as soon as a request lands** switch on each requests row is on by default, including existing rows, so they may get one early update after you upgrade. Requests made only through Radarr/Sonarr tags still wait for the schedule. ([#191](https://github.com/stevezau/shortlist/issues/191))
- **Don't request these automatically** now holds shows too, with separate **Movies** and **Shows** panels in **Settings → Requests**. Your existing picks stay in the Movies panel. ([#188](https://github.com/stevezau/shortlist/pull/188))
- **Send anyway if…** under each panel sends a held title anyway when it comes from a studio you add, or is rated at least the score you set.
- In the hold preview, click a held title to see its studios and **Let through** adds one. The studio search now shows each studio's country and logo.
- Keenable is a third choice for AI web search, beside Exa and SearXNG. It needs no account and allows 1,000 searches an hour per IP address. Keenable logs each search, and searches are built from titles in your watch history. Choose it in **Settings → Connections → AI & Web search**. ([#197](https://github.com/stevezau/shortlist/pull/197))

### Changed

- OpenAI's default model is now `gpt-6-luna`, because OpenAI shuts down `gpt-4o-mini` and `gpt-4.1-mini` on 14 January 2027. Installs set to `gpt-4o-mini`, `gpt-4.1-mini` or `gpt-5-mini` (shut down 11 December 2026) move to `gpt-6-luna`, which costs less than all three. To use another model, change it in **Settings → Connections**. Any other model you chose stays. ([#198](https://github.com/stevezau/shortlist/issues/198))
- Text across the app, notifications and error messages is shorter and plainer.

## [1.15.0] - 2026-11-08

### Added

- Pick a person's Overseerr account by hand: person page, **Settings**, **Overseerr account**. Use it when they have a local Overseerr account, are a managed profile, or you request as one account and watch on another. On the **Users** page, **No account** and **Can't use Overseerr** are now one **Not linked** pill that opens their settings, and the tag field is renamed **Tag on their requests in Radarr/Sonarr**. ([#181](https://github.com/stevezau/shortlist/issues/181))

### Fixed

- A pick someone watched keeps its credit after the show's watched episodes are deleted. Marking the whole series unwatched in Plex still removes it. ([#173](https://github.com/stevezau/shortlist/issues/173))
- A person's **Tag on their requests** that matches the account Shortlist requests as no longer credits them with every title Shortlist requested.
- Overseerr request tags for names with no Latin letters (for example `12-`) are now read.

## [1.14.0] - 2026-11-01

### Added

- The **Recent releases** slider now goes both ways. Left of the middle (**Older**) it boosts older titles, by up to 50%. The middle ignores age and the right side works as before. It reorders titles your sources found and does not filter; use a row's minimum and maximum year to rule eras out. ([#174](https://github.com/stevezau/shortlist/issues/174))

### Fixed

- A show someone started no longer comes back as new after its watched episodes are deleted from the library. Rows set to **Already-watched titles: 0%** or **Only series they have not started** now leave it out. Use **Mark as unwatched** on the whole series in Plex to make it count as unstarted. This also covers shows whose Agregarr trailer someone played. ([#173](https://github.com/stevezau/shortlist/issues/173))

## [1.13.0] - 2026-10-25

### Added

- Choose which of a row's libraries it requests titles for: **Requests**, **Which libraries get requests** in the row editor. Every library is on by default, including libraries you add later. Titles already in your inbox stay there until you send or dismiss them. ([#169](https://github.com/stevezau/shortlist/issues/169))

### Fixed

- A last-watched date in the future no longer pins one title to the top of a person's rows. A date more than a day ahead is treated as unknown, and a show uses the date of its newest watched episode. ([#162](https://github.com/stevezau/shortlist/issues/162))
- "How we picked" now says how long before the run each watch was, instead of counting back from the person's newest watch. Runs from before this update keep the old labels.

## [1.12.2] - 2026-10-21

### Fixed

- A row in two libraries of the same type (for example TV Shows and Anime) no longer starves one of them. Each library is now built from the watches it holds, with its own suggestions, and a Because you watched row is named after one of them. Rows in one movies and one TV library are unchanged. A row using AI web search makes one AI call per library that shares its type, plus one for the rest of the row. ([#162](https://github.com/stevezau/shortlist/issues/162))
- An AI web search shared by two rows is now counted in the run's AI cost even when the first row fails to use it.

## [1.12.1] - 2026-10-16

### Fixed

- In Firefox, a number changed with the box's up/down arrows is now saved. Before, Save kept the old value for fields such as **Take turns between their last N watches**, row size, limits and refresh and hold days. ([#160](https://github.com/stevezau/shortlist/issues/160))
- Backups are smaller. Each backup is compacted after it is written, so the 10 backups Shortlist keeps use less disk. Restoring works as before.

## [1.12.0] - 2026-10-12

### Added

- AI web search can look further back in someone's history. **Settings, Defaults, How much of their history it searches from** has presets from Recent only (the default, nothing changes) to Deep. A row or a person on a row can set their own. A person's page has **Show this week's mix** with a **Don't use** button on each title. With Exa or SearXNG each extra title is one more search. ([#152](https://github.com/stevezau/shortlist/issues/152))
- Choose how many seasons of a show to request, through Overseerr, Jellyseerr or Seerr as well as straight to Sonarr. **How much of a show to grab** has **Start from** (First or Last seasons) and **How many seasons**, or **Every season**, and rows can set their own. If you request through Overseerr, check this setting after upgrading: a First or Last choice used to be ignored there and now applies. Pilot episode and Add unmonitored work only with Sonarr; through Overseerr those titles wait in the inbox with the reason. Last seasons now skips a season that has been announced but has not started airing. ([#154](https://github.com/stevezau/shortlist/issues/154))

### Fixed

- A request that failed before anything was sent no longer blocks that title for good. It waits in the inbox with the reason and is tried again next run. A send that may have reached Sonarr or Radarr is still held for you to check. A title that would be refused again each night is retried automatically after a week, or sooner if you change where or how it is requested.
- A SearXNG search where every engine failed is no longer cached for a week as "nothing found". It is retried next run. ([#152](https://github.com/stevezau/shortlist/issues/152))
- When a local Ollama model answers AI web search in prose, the run trace and Settings Test now say why and point to `OLLAMA_CONTEXT_LENGTH=16384`. ([#152](https://github.com/stevezau/shortlist/issues/152))
- Titles found by AI web search now reach rows. They were ranked below every TMDB suggestion, so most rows held none. **Run details** shows how much of a run the AI search supplied. ([#152](https://github.com/stevezau/shortlist/issues/152))
- Agregarr trailer placeholders no longer count as the real title. Playing one used to count as watching the film or finishing the show, and a trailer could be picked over a real copy. ([#151](https://github.com/stevezau/shortlist/issues/151))
- The watch list sent to AI web search now leaves out titles marked "Don't seed" and titles rated at or below the "didn't like it" line (when "Respect Plex ratings" is on). A row limited to some libraries describes only what was watched in them. ([#152](https://github.com/stevezau/shortlist/issues/152))
- Adding a season to a row is quicker and the page no longer jumps to the top afterwards.
- An upgrade no longer stops on one unreadable history record. It is skipped with a warning in the log.

## [1.11.0] - 2026-10-10

Back up `/config` before upgrading: this release changes the database. No settings need changing, and assistant access stays off until you opt in.

### Added

- Assistant access (MCP). Off until `SHORTLIST_MCP_URL` is set. You can connect an AI assistant that views Shortlist or manages its settings and rows. You approve each connection yourself, and the assistant never sees the owner API token. See [Connect an assistant](https://shortlistapp.dev/guides/assistant-access/). (#141)
- **Settings, Requests** has a "Don't request these automatically" filter. Movies with a chosen genre or TMDB tag wait in the inbox for your approval.
- More seasonal presets, and a simpler way to add a season to a row.
- Requests has its own Settings tab, and changed settings show their default and a reset.
- Activity can be filtered to warnings, and warning lines are tinted.
- A per-user Kometa guide on the docs site.
- A `job.skipped` webhook event for a skipped scheduled job. Webhook events can be chosen before an address is saved.
- Pick reasons say what the picks share ("Because you watched Dune, more sci-fi and action"), and the person page groups picks by reason.
- Dashboard "Last run" sums the night's scheduled runs, Finished says how many are still going, and durations over an hour read as hours and minutes.
- The first-run wizard has a TMDB key walkthrough, and its last step shows the rows it built.

### Changed

- Pause all users moved from the Danger zone to **Settings, System, Run speed**. Only the full uninstall stays in the Danger zone.
- Assistant consent names the read-only scopes it asks for, and access is a choice of view or manage.
- Numbers now agree across pages. People watching counts enabled people only, a person's header counts shared-row watches like the dashboard, and the Requests figures count only titles that reached the inbox.
- The dashboard, rows list, row editor, **Add a row** (now its own page), Users, person page, Privacy, Runs, Activity, Settings and the first-run wizard are redesigned. Runs show one verdict ("OK · N warnings") everywhere, and Privacy leads with its enforcement check and a who-sees-what grid.
- On the Requests page each waiting request has one Send action, with Reject and Dismiss in its menu.
- The Jobs page describes each job in plain English.
- The Plex card in **Settings, Connections** has a "Find your token" link.
- Linking a Plex server now refuses a URL that is not http or https, or that points at a cloud-metadata address.
- The uninstall preview is grouped by library, person and row.
- Clearing run history no longer loses what a row delivered or where a watch is credited.
- A deleted row's id is never reused, so a new row cannot inherit an old row's access.

### Fixed

- A watch is credited to the verified Plex owner, for live watches and completed history.
- Shared rows show their configured poster, and retried rows keep their delivery record.
- Row names fill `{user}` instead of dropping it.
- The requests-row check no longer exposes credentials when a source fails.
- Privacy no longer shows a green all-clear above an exposure, including during a plex.tv outage.
- A run that could not save or check someone's share filter is reported as a warning.
- The Most watched shelf stays inside its scroll area on a phone.
- A schedule rebuild no longer drops that night's past-due row run.
- A skipped scheduled job is reported (webhook and bell) instead of vanishing.
- Watch sessions left open by a restart close as `orphaned` instead of `timeout`.
- Web search no longer caches a SearXNG answer that was not JSON. An unusable Exa answer is cached for an hour, and the run trace lists the titles that failed.
- Retention pruning also clears the cached dashboard report, so the dashboard cannot show pruned data.
- The log view widens its window once when debug lines pushed every info line out.
- Tab strips keep the active tab in view, small controls have larger touch targets, and the rows, Users and Privacy pages read cleanly from 320px wide.

### Removed

- `GET /api/report/engagement` no longer returns `losing`, `stop_points` or `observed`. `people` is unchanged.
- `GET /api/system/syncs` is gone.

## [1.10.0] - 2026-10-05

### Added

- An AI row: in **Add a row**, pick the AI filter and the **Describe a row** template, then write what you want ("slow-burn heist films"). The AI builds a theme once, with about 60 named titles, and Shortlist checks each against TMDB, your library and the row's limits. After that every run fills the row for each person from that theme with no AI, ranked by their own taste. The editor has **Write the list**, **Adjust the list**, **Try it** (a practice run for one person that writes nothing to Plex), **Advanced: how the AI is instructed**, usage per row and **Pause AI for this row**. It is per-person only and library-only: a title your server lacks is never requested. See [An AI row](https://shortlistapp.dev/guides/ai/#an-ai-row). (#138)
- Explore: an AI row can pick a new theme every few days. Choose **Pick a new theme every few days** and each person gets a theme chosen from what they watch (or from a brief you write), for 7 days by default. The next theme shows as **Up next**, where you can **Change it** or **Pick another**, and the last six are listed as **Recent themes**. A new **Pick new row themes** job does the switching. Every AI row starts on **Keep the same theme**, so nothing changes on upgrade. (#138)
- An AI row covers only the kinds of title its AI named, so a films-only list no longer fills your TV libraries with genre filler. If a change drops a kind, the row's collection in those libraries is removed on its next run. (#138)
- When someone has watched most of an AI row's titles, the nightly **Pick new row themes** job asks the AI once for about 40 more and adds them. It happens once per theme. (#138)
- AI rows have **How much changes each time**, **Don't repeat a title for N days** (off by default) and **Keep out titles already in** other per-person rows. See [Explore](https://shortlistapp.dev/guides/ai/#explore-a-new-theme-every-few-days). (#138)
- AI instructions tell AI web search what to look for, server-wide in Settings, Defaults, Title sources and per row under What goes in. See [AI instructions](https://shortlistapp.dev/guides/rows/how-a-row-is-filled/#ai-instructions).
- A "Your requests" row. Choose it as a row's kind and each person gets a private row of the titles they asked for in Overseerr (or Jellyseerr), or that carry their requester tag in Radarr or Sonarr, once the title is on Plex and until they watch it. A person with nothing ready has no row. The Users page has a **Requests** column showing whether each person is linked to an Overseerr account. (#127)
- Length, year and rating limits on a row, under What goes in: leave out titles longer than a set number of minutes, released outside a range of years, or rated below a minimum. All are off by default, and a title TMDB has no data for is kept. They also apply to Watch it again rows and the popular-on-this-server fallback. See [Length, year and rating limits](https://shortlistapp.dev/guides/rows/how-a-row-is-filled/#length-year-and-rating-limits). (#138)

### Changed

- A run reports "OK with warnings" when a Plex restriction profile lets an account see other people's rows. The run page and dashboard name those accounts, and a run that could not measure privacy says so.
- Activity has a "Changes on Plex" tab listing every write Shortlist made to your server, newest first.
- The dashboard leads with last run, next run, privacy and the Plex connection, and a run's page opens on its rows.
- Laptop and phone layouts are tidier: the Users table switches to cards below 1280px, and run logs read one line per entry on a phone.
- The template picker is its own page and shows each row kind with what it holds and who it is for.
- The web interface has one layout across every page, with navigation that works on a phone and a row editor whose sections you can jump to.
- The Users page has a Status column (Active, Paused, Off or Restricted) with search and filters, and shows how many different picks each person watched in the last 30 days.
- A failed web search now logs how long it ran. When the AI's reply could not be read as a list of titles, the whole reply is saved in that person's run details.

### Fixed

- A dry run, or a run cancelled before someone's turn, no longer empties their user page. It shows the last titles built.
- The Users page's Requests column, the Requests page and the nightly request read are faster, because Radarr, Sonarr and Overseerr are read at the same time.
- A Radarr, Sonarr or Overseerr that doesn't answer is explained in plain words, with the address to check.
- A cancelled run says it was cancelled.
- The Users page's last column says "Last run", because it counts dry and cancelled runs too.
- A row run that starts more than 30 seconds late still runs. Any other scheduled job skipped for starting late now shows a bell alert and is recorded in the change log.
- Stopping or updating the container while Shortlist is open in a browser now shuts down cleanly instead of hanging until Docker force-kills it.
- Everything a background job changes on Plex is now recorded, including share-filter changes, rows removed or taken off Home, and orphaned rows deleted.
- "Your requests": a tag that could belong to two people now goes to nobody, instead of whoever matched first. A person matched by the tags of two rows gets the title in both.
- "Your requests": an unreadable reply from Radarr, Sonarr or Overseerr no longer removes someone's row.
- An upgrade no longer goes ahead when its safety backup could not be written. Shortlist stops with a message and leaves the database unchanged. Free disk space or fix the config folder's permissions, then restart.
- A backup stopped part-way, for example by a container stop, is discarded instead of listed as a restore point.
- A job that succeeded on a retry no longer shows its earlier error.
- A Plex server that can't be reached is explained in plain words instead of a Python error. (#139)
- The run log no longer says "existing rows are left as they are" for a person whose rows that run removed. It says how many were removed.

### Security

- Updated cryptography to 50.0.2 and urllib3 to 2.8.0, and updated the build-tool dependency brace-expansion.

## [1.9.3] - 2026-09-27

### Changed

- The row editor asks what kind of row you are making (Picked for You, Because you watched, Watch it again, Seasonal or Popular on this server) and shows only that kind's settings. Switching kind asks first and says what will change on Plex, and switching back restores the row. "Happy to see again" is now "Watch it again".
- Request settings in the row editor are switches, show only what can take effect, and warn when one person could never meet the minimum demand.

### Fixed

- A new shared row for only some people is hidden from everyone else as soon as it is written. Before, it showed in other people's library Collections tab until the run finished. The same applies to people you have disabled.
- Switching a row from "each person" to "shared" no longer leaves someone's old copy on their Home. Each night's run removes any leftover.
- **Rename…** works on a "Because you watched X" row instead of reporting "renamed 0". Renaming to a plain name happens straight away. A new "Because you watched X" name takes effect at the row's next run.
- Changing one row's days or seasons updates only that row on Plex, not every row on the server.
- Deleting, disabling or narrowing a shared row clears Shortlist's record of its old collection, so plays are no longer credited to a collection that no longer exists.
- The row editor fits a phone and uses the full page width. Saving Settings refreshes the row list, so an editor opened afterwards no longer writes the old default row name back.
- "Because you watched X" no longer stays on an old watch. When a row's best pick came from discover or web search, the row could keep the old title and most of its old picks night after night. It now switches to the new watch on the next run, and rows keep most of their picks as intended. (#133)
- A "Because you watched X" row no longer freezes on Plex when someone's newest watch had no look-alikes in your library. It is named after the watch it was built from and updated as normal. If you set a fallback name on such a row, people with watch history now get "Because you watched X" instead; the fallback is for people with too little history. (#133)
- A Movies and TV "Because you watched X" row names each library after its own watch. The TV row no longer borrows the film's name.

## [1.9.2] - 2026-09-24

### Added

- A run's log on the Runs page shows its own warnings and errors, in amber, and refreshes when the run finishes.
- The run summary counts people and shared rows separately ("47 ok" was 46 people and one shared row).
- A night that only queued titles for your approval now writes a `run.requests` event with how many were queued or sent.
- Watched titles Shortlist cannot match (Plex holds them without a TMDB id) are reported once per library per run, with a count of people affected, instead of once per person.
- Each failed attempt of a retried job is recorded as a `job.attempt_failed` event with its error text.

### Fixed

- "database is locked" during the watch sync. Reading history kept the database locked while Plex answered, so jobs failed to start during the nightly history fill and playback updates were lost. Each library is now saved before the next is read.
- A shared row showing twice on Home is cleaned up. Renaming a shared row before 1.9.1 could leave a second copy. The next run deletes it and records the delete in the audit log.
- A row whose titles all left Plex before it was built now names the person, the row and the library in the error. The row is skipped that night and rebuilt on the next run.
- Seasonal picks no longer say "in genres you watch". The reason now reads "Right for the season".
- The Jobs page no longer says a hidden seasonal row comes straight back. Between seasons, the row is rebuilt the night before its next season opens.

## [1.9.1] - 2026-09-16

### Added

- Seasonal rows that follow the calendar (Valentine's Day, Halloween, Christmas). In season, a row holds that season's films from your library, ranked for each person. Between seasons it is hidden but kept, and it is rebuilt the night before the next season so it appears already filled. Pick the seasons and how many days before and after each one it shows (30 before and none after to begin with), starting from the new **Seasonal** template. The row's name can use `{season}` and `{season_emoji}`. (#124)
- Choose what the webhook tells you. In Settings, Notifications, tick what to send: runs starting, finishing, partly failing, failing or stopping; jobs starting, finishing or failing; someone able to see a row that isn't theirs; titles waiting for approval; and a new version being out. A failed run and a privacy problem are ticked to begin with, so an existing webhook only gains the privacy alert. Jobs that run every few minutes only report when something changed or went wrong, and no message names anybody.
- The webhook address moved to a **Webhook** card in Settings, Connections, with Send a test and Remove. If your receiver needs a key (ntfy, Gotify, n8n), add a header name and value on the same card. It is stored encrypted and sent with every message. Clear the name to stop sending it.

### Changed

- The API now answers an error naming a row setting it does not know, instead of ignoring it, on `POST`/`PATCH /api/collections`. This only matters if you script against the API.

### Fixed

- Renamed rows stay where you put them, and "Something else is reordering your shelf" no longer blames other tools wrongly. Rows are now matched by Plex's id, not by name, so a row that changes name overnight is not treated as foreign, and the alert counts only rows that were out of place.
- A new row keeps the request settings you gave it before first saving (request floors and Radarr/Sonarr target).
- "Avoid these genres" holds at the front of a row, so an avoided genre can no longer lead it.
- Renaming a shared row no longer builds a second copy of it.
- The row editor no longer asks which watch a shared row follows.
- The run's AI token tile shows its breakdown only when more than one step used tokens.
- Un-pausing someone on a row's day off no longer puts that row back on their Home. It stays hidden, as the nightly run already did.

## [1.9.0] - 2026-09-14

### Added

- The first page you open after an update shows the release notes for every version since you last read them. Close it and it stays closed in every browser until the next release. A new install doesn't show it.
- The sidebar's "Support this project" link is now two links: a GitHub star and a Ko-fi coffee (card, Apple Pay, Google Pay or PayPal, no account needed).
- A row can take days off. Open the row and set **When it appears > Only on these days**. On its other days the row is hidden, not deleted, so it comes back without a rebuild. Days turn over at midnight on the server's clock and changes apply at once. The Rows page shows **Showing today** or **Hidden today**. Some Plex apps (a Shield, for example) only notice after you leave the Home screen and come back. (#102)
- Requests can go through Overseerr, Jellyseerr or Seerr instead of straight to Radarr and Sonarr. Add it under Settings > **Connections**, then set **Where requests go** under **Requests**. Pick a **Request as** account and that account's approval settings apply, so one with auto-approve off holds Shortlist's requests for your yes. Radarr and Sonarr stay the default. (#110)
- A person with an "allow only" restriction now sees their own row. Shortlist adds that person's own row label to their allow list and nothing else, and builds their row only from titles their restrictions let them see. (#115)
- A row can set its Plex **Description** (same placeholders as the row's name) and a **Sort title prefix** that orders the row in the library's Collections tab. Leave either empty and Shortlist doesn't touch that field, so a summary or sort title set in agregarr stays.
  (#120)
- A row can wait while its person isn't watching. Set a hold in Settings, or per row with **Hold when they aren't watching**. The row waits until they watch something, but only for the number of days you set. Off by default. (#109)
- **Send failures to a webhook** in Settings posts a message when a run fails (Discord, Slack, Home Assistant, n8n or anything that takes a webhook). A button sends a test. The address is stored encrypted.
- Set `APP_BASE_PATH` (for example `/shortlist`) to serve Shortlist from a subpath behind a reverse proxy, with no prefix-stripping in the proxy. Thanks to @jaredledvina. (#105)
- Pick lists, each person's **Watched** tab and the Dashboard show posters read from your own Plex server. **Most watched** is a poster shelf, **Recently watched** groups titles by day, and titles link to TMDB, IMDb and Trakt.
- A Sharing and privacy page, opened from **Users**, checks every account's Plex sharing live from plex.tv and names any account that can see a row it shouldn't.
- Web search with Exa works without an AI provider. You can pick how hard it searches (Instant, Auto, Deep lite which is the default, or Deep). Searches are cached for 7 days instead of 14, so new releases show up sooner.

### Changed

- The privacy sync runs every 30 minutes by default instead of once a night, so a newly shared account can't browse everyone's rows in the Collections tab for up to a day. A scheduled pass that finds nothing to change takes about 20 seconds, writes nothing, and isn't listed under **Recent**. A failure, a change, a new warning or a pass you caused still is. If you set your own schedule, it is kept. (#119)
- The Dashboard no longer shows "needs attention" chips. The notification bell lists the same alerts.
- The Dashboard's watch rate is now the share of titles people watched that one of their rows was showing at the time. The old figure divided by every title a row had ever shown and sat under 1%. It says when it is too early to judge.
- A "watch it again" row is built from what people have finished: favourites first (4 stars or more, when Plex ratings are on), then titles close to what they watch now, then whatever they haven't seen longest. Anything finished in the last 30 days stays out; change that with **Skip titles finished in the last**. (#114)
- The row editor has six groups instead of eight: how it looks on Plex, who gets it, what goes in it, when it updates, where people see it, and requests. The first group has an **On Plex** card showing a sample person's row.
- The Requests inbox has Waiting, Sent and Rejected tabs and one toolbar with the movie/TV split, search by title or person, filters for rating, votes and language, and sort. Active filters show as chips you can remove.
- The run page shows what a live run is doing person by person, and "waiting for Plex" while it waits to write. AI tokens are shown as input and output. Someone whose rows came out the same as last night gets a line saying why.
- The Watched tab lists each title once, with its libraries as tags and a library filter. A film in two libraries used to be two lines, and Block blocked both. (#111)
- Two rows can share a name when they build in different libraries, such as a Movies-only and a TV-only "{library_name} Picked For You". (#121)
- The documentation moved to [shortlistapp.dev](https://shortlistapp.dev).

### Fixed

- Restrictions you set on someone in Plex were being switched off. Shortlist joined its hide rule to an exclude rule or allow list with `|`, which Plex reads as "either/or". With an exclude rule that person could see every other person's row, and with an allow list they could see the whole library. Shortlist now joins with `&`. The first privacy pass after you update repairs every account an earlier version wrote and a notice names them. Those people may see less than before, which is your original restriction working again. One case it can't fix: a label with a literal `&` in its name ("Kids & Family") makes Plex fail that person's Home screen, so you get a notice naming the person and label to rename. Everyone else's rows carry on. (#116, #115)
- Schedules with a day of the week now run on that day, not the day after. `0 4 * * 1,4` ran on Tuesdays and Fridays, and **Weekly** rows ran on Monday instead of Sunday. Saved schedules are unchanged. If you shifted a day number to work around this, shift it back. `7` now means Sunday, a list of days gets a description, and a schedule with both a day of the month and a day of the week runs when either matches, as cron does. (#123)
- A person's first row is hidden from everyone else as soon as it is built, not at the end of the run. Before, the other people on your server could see its name and titles in the Collections tab until the run's privacy step finished, which could take an hour on a large library. If plex.tv is failing, the end-of-run step still hides it. A first run, where everyone is new, makes more share-filter writes and rows pause while each is written. (#119)
- A row keeps its Plex collection when its titles change, so agregarr summaries and sort titles stick. Before, a row that lost five or more titles was deleted and recreated, which wiped them. Rows are now always updated in place. A nightly run on a very large TV library can take longer, since Plex removes titles one at a time. The run page says which library is being written and how many titles are added and removed. (#119)
- "Something else is reordering your shelf" no longer fires when nothing else is. Two people who watched the same film have rows with the same name, and a rebuilt row was moved twice per cycle. Both counted as another tool fighting for the shelf. Rows now land in their configured slot in the run that rebuilds them. If you still see the alert, something is reordering your shelf. (#106)
- Rows land where you put them on the Recommended shelf again. After about fifty moves Plex accepts every move and applies none. Shortlist now arranges the shelf by sending each row to the end in turn, which also repairs a library already stuck. Other tools' rows keep their order relative to each other. Placing a row "before" another row, next to a collection not on the shelf, or in a loop of rows pointing at each other now works too. (#106)
- A series marked watched by hand is picked up the same night, not up to a week later. Each sync reads a library in full, and unmarking a title takes back its credit that night. (#108)
- Renaming a row onto a name Plex refuses now works. Shortlist frees a name a deleted collection left behind. Renaming from the row editor lists each person as renamed, waiting for the next run, or refused with the reason.
- Restoring a backup now works. The restore is applied at the next start, before the database opens, and **Jobs > Backups** shows a waiting restore with a Cancel button. One still waiting after a day is dropped.
- A nightly run cut short by a restart now finishes for the people it never reached. It shows on Runs as **Resumed after a restart**. Only a scheduled run from the last 20 hours is resumed, and never twice.
- Losing `secret.key` no longer destroys your saved credentials. If `/config/secret.key` was missing or regenerated, the next start overwrote every saved Plex token and API key. They are now left alone, so putting the original key back still works.
- A failed Support check could write your Plex token to the log file and into later support bundles. If you have posted a support bundle publicly, remove it or check it for `X-Plex-Token`.
- On a server with a single Shortlist row, one bad read from Plex could delete it. Every such delete is now confirmed with a second read first.
- A row Plex had stopped accepting titles for is deleted and recreated instead of staying empty night after night.
- Auto-send no longer spends its nightly slots on titles that can never be added (a show with no TheTVDB id, or a title whose Radarr or Sonarr isn't set up). They wait in the Requests inbox with the reason.
- Going back in the setup wizard no longer resets your row name and size.
- AI token counts are right after a failed call.
- Web search retries after a timeout or server error from Exa. A dead MDBList no longer uses up the whole lookup budget.

## [1.8.0] - 2026-08-26

### Added

- Shortlist tracks playback to tell whether its picks get watched. A pick is credited when someone presses play, a part-watch is captured when playback stops, and picks from shared rows count too. If tracking stops working, the dashboard says so. A watch still in progress is no longer called "gave up part-way".
- The dashboard opens with whether your setup is working, led by the share of delivered picks that got watched. Every person and row links to its own page.
- Requests can carry the wanting person's name as a second tag in Radarr and Sonarr. Off by default, and any row can opt in or out.
- Settings changes in the audit log now record who made them (a browser session or an API token, plus a short client hint). The client IP is not recorded.
- Settings > Requests > Guardrails has a **Language** choice, and a per-person row can override it. **Any language** is the default and changes nothing. **Prefer these** sends your languages on the normal bars and holds other languages to a higher rating (your minimum plus 1.5, or a number you type). Held titles wait in the inbox with the reason. **Only these** never requests another language. The inbox shows a language chip on titles outside your languages.
- Settings > Requests has **How much of a show to grab** on the Sonarr card, and a per-person row can override it. The choices are Sonarr's own Monitor options: **All Episodes** (the default), **First Season**, **Last Season**, **Pilot Episode** and **None**. Anything but All Episodes also turns off **Monitor New Seasons** for that show. It applies only to shows Shortlist adds.

### Fixed

- Copying your watch history to a watching account is now accurate. It used to mark whole shows watched when you were part-way through, so 400 episodes into One Piece became all 1,100. Shortlist now copies the exact episodes, rewatch counts, and part-watched positions (back in Continue Watching). It also removes anything watched on the new account that you haven't watched, so it can repair an account an earlier version over-marked. The preview lists what would be removed by name and asks you to confirm. Your own account is never written to.
- Copying watch history can be undone. The new account's state is saved before the first write and **Undo** restores it. The exception is an account that can't see all your libraries, and the preview says so first. Afterwards Shortlist re-reads the account and reports what did not land. Plex still records everything as watched today, but Shortlist keeps your real dates, so recommendations are unaffected.

## [1.7.0] - 2026-08-18

### Added

- Each row can have its own Sonarr and Radarr settings. Open a row, go to **Requests**, and override rating and vote floors, year bounds, how many titles it may ask for, whether it sends automatically, and its quality profile and root folder. Anything you leave alone is inherited from the global settings. **Max per run** and the rating source stay global, and a row can only ask for less than the run's maximum. When several rows want titles in one run, the slots are split evenly, a row that wants fewer hands the rest back, and a title two rows want costs one slot.
- Each run now looks at one account's home screen as that account and reports it if rows belonging to other people show, which means Plex stored a share filter but isn't applying it. It never blocks anything. ([#88](https://github.com/stevezau/shortlist/discussions/88))

### Fixed

- Nothing was reaching Sonarr or Radarr and nothing said why. A lookup budget was being spent on cached answers. Rating lookups are now counted only when they cost something, and rejections are remembered instead of re-fetched nightly.
- Screens that said "0 requested" now say whether nothing cleared the bar or titles are waiting for you to approve.
- A row's delivery no longer fails because one title was deleted from Plex. Runs report what Plex accepted, so a partial delivery reads as partial.
- Copying a watching account's history moved nothing, because the owner's own history was never read.
- Approving titles from different rows uses each row's own Radarr or Sonarr connection.

## [1.6.1] - 2026-08-17

### Added

- You can leave one person's Plex sharing settings alone. Open the person, go to **Settings > Plex sharing** and turn off **Manage their Plex sharing settings**. Shortlist removes the exclusions it added and never touches that account again. The Users list shows **Sharing untouched** and Support > Sharing lists them separately. That account can then see other people's rows, unless its own Plex restrictions (an allow-only list, for example) already keep it away. Everyone else still hides that person's row. A shared row limited to certain people stays hidden from the others. Later changes to who a shared row is for don't reach a left-alone account. ([#92](https://github.com/stevezau/shortlist/discussions/92))

## [1.6.0] - 2026-08-17

### Added

- Every waiting title in the Requests inbox shows its synopsis, and every card has its own Send, Delete and Reject. Rows already waiting fill in on the next run that surfaces them. ([#87](https://github.com/stevezau/shortlist/discussions/87))
- Breakdowns now read "N watched · M finished". Plex marks a series watched after its first finished episode, so one episode of a long show used to count like a whole film.

### Changed

- Layout fixes on every screen: the dashboard no longer scrolls sideways at 1280px, row names are no longer squeezed, tables on a phone keep their columns and switches inside their cards, and the logs page opens at the top. Checked from 320 to 1536 wide.
- About a third less explanatory text in front of the controls. Text that prevents a real mistake stayed.

### Fixed

- Renaming a row onto a title that already exists in the library no longer fails one person's whole night. The row keeps its old title that night and still gets its titles.
- The recent-watches feed says "started" or "finished" for series, and "watched" only for films.
- The "N failed" badge on the Jobs page now leads to those jobs. The Failed tab used to say nothing had failed.
- A failed run now shows why. Failures are named and grouped by cause.
- The run header no longer says "Finishing up" for the whole per-person stretch.
- A local AI server can be a hosted one that needs a key.

## [1.5.2] - 2026-08-15

### Changed

- The setup wizard asks "do you watch on this admin account?" and opens the "move my watching to a separate account" flow in place, watch history transfer included. Plex can't hide rows from the server owner, so the owner sees everyone's rows. Skip it and nothing changes. ([#85](https://github.com/stevezau/shortlist/issues/85))
- Dismissing the owner note on the Users page also clears the matching alert in the bell. Clearing the bell leaves the note.
- The errors notification ("N errors in the last day") can be dismissed, and the next error brings it back. Only the alerts for runs paused and for an account that can see other people's rows stay pinned.
- A skipped show request now says TMDB has no TheTVDB id for the show and that adding it in Sonarr yourself is the way through. A failed lookup says something different, because it is worth waiting a night for.

### Fixed

- A row named with `{top_seed}` and set to movies and shows could give one library the right name and the other a plain "✨ Picked for You". The other library now borrows the row's other title before using the default name. ([#84](https://github.com/stevezau/shortlist/issues/84))
- Shortlist no longer invents "✨ Picked for You" for a person with nothing watched yet. The row editor has a field, **Name for people with nothing watched yet**. Fill it in and they get the row under that name. Leave it empty and they don't get the row until they've watched enough. The notification bell names any row this affects. On upgrade nothing is deleted, but a `{top_seed}` row stops updating for people with nothing watched until you set a name. Their existing row stays on Plex, still private. ([#84](https://github.com/stevezau/shortlist/issues/84))

## [1.5.1] - 2026-08-14

### Added

- A "Support this project" line at the bottom of the sidebar opens GitHub Sponsors.
- GitHub Discussions is open, and Have an issue? offers **Ask a question** beside **Report a bug**.
- The "something else is reordering your shelf" alert now names Agregarr's **Exclude from Ordering (Plex Label)** field and the value to enter, `shortlist`.
- Every row carries a constant `shortlist` label (Plex shows it as `Shortlist`) next to its per-person label, so tools like Agregarr and Kometa can exclude all your rows with one entry. It changes nothing about who sees what. Existing rows get it on their next build, which adds one label write per row. A slow Plex may make that first night noticeably longer.
- A run page shows each row's own time and AI spend, with shared setup shown separately and time waiting for the Plex write lock charged to the row that waited.
- **Download .zip** on the Logs page and **Download everything** in Have an issue? say **Preparing...** while the file is built.

### Fixed

- A `{top_seed}` row no longer falls back to "✨ Picked for You" for people with plenty of history. It now uses the strongest pick that came from something the person watched. A brand-new account with nothing watched still gets the default name (fixed in 1.5.2). ([#84](https://github.com/stevezau/shortlist/issues/84))
- "Remove or delete" in a row's editor looks like a button (red, outlined, with a bin). It still only takes you to the section at the bottom of the page.

## [1.5.0] - 2026-08-13 (withdrawn)

Published for about half an hour, then pulled. Everything in it ships in 1.5.1.

### Added

- A row can be positioned after another Shortlist row. The picker lists rows, not collections, so the placement holds for every person. Pointing two rows at each other, or a row at itself, is refused when you save. Deleting a row clears the placements that pointed at it. ([#81](https://github.com/stevezau/shortlist/issues/81))
- **Run now** is on each row's card and at the top of its editor and takes you to the run it started. A switched-off row can't be run. If you press it with unsaved changes, it says so first. The editor also has a **Runs** link to that row's history.
- **Where is each row actually showing?** is a new check on the Have an issue? page and the only one that can see the server owner's own Home screen. It tells a real fault (another person's row on your Home) from a Plex limitation (their row on your Recommended shelf).
- Runs are shown by row. A run opens on a **Rows** tab showing the rows it built, each with its libraries and its picks (a person picker for per-person rows). A shared row now appears there. The People tab is gone and its content sits inside each row. Rows the run didn't touch are one line at the bottom.
- A row's on/off switch is in its editor, beside Run now, with the same confirmation. Turning a row off takes it off Plex for everyone at the next run.
- Shared rows have a trace, so you can see why it picked a title.
- The sidebar names the exact build. A release shows its version, and a `:dev` build shows the branch and commit (`Shortlist · dev · 2ee14f8`).

### Removed

- The Agregarr connection and its card under Settings > Connections. If you had it connected, Agregarr reorders the Recommended shelf on its schedule and Shortlist puts its rows back on the next run. To settle that, exclude collections labelled `shortlist_*` in Agregarr (or stop its "Randomize Home Order" job), or set **Row placement** to "Wherever Plex puts them" and let Agregarr own the order. Rows are still built and kept private either way. Your stored Agregarr address and API key are deleted on upgrade. Past Agregarr events stay in your history. The "Something else is reordering your shelf" notification is unchanged and now names the maintained Agregarr fork.
- Note for Agregarr users: the original `agregarr/agregarr` is no longer released, and reordering a shelf on it puts other people's rows on the server owner's Home between runs (Shortlist clears that on every run). The maintained fork at [bitr8/agregarr-dev](https://github.com/bitr8/agregarr-dev) (image `bitr8/agregarr`) fixes it and is a drop-in swap.

### Changed

- Each card on the Have an issue? page runs every check it names, answers stack up so you can gather several into one report, and eleven more checks state their finding as a sentence. A failed check offers its failure to copy. Filing a bug doesn't need the checks switched on.
- The Jobs page shows row schedules with the time first and the number of rows, and each row links to its own editor.
- The dashboard's "Recently watched" says how much it shows and folds the rest away. "N more people watched something" is now "Show N more".
- The Logs page drops the paragraph about its own buttons. Everything down to DEBUG is recorded whatever level you view.
- A "Popular on this server" row now shows what is popular on your server: the titles the most people watched, in that order, each with a count ("11 people watched it"). It used to be built from a similar-titles search that excluded the titles it started from. It now builds in seconds with no AI. Existing shared rows change contents on their next run. A shared row's editor drops the controls that only applied to a search. What remains is its libraries, how many people must have watched a title, its size and its order. **Don't seed** now keeps a title out of a shared row entirely.

### Fixed

- Cancel stops a run. A queued run is finished at once. A running one stops at the next row boundary. On a 46-person server a cancel that took over five minutes now takes about one. Cancelling mid-retry no longer erases the record of a collection already written.
- The Runs page notices when a run ends instead of keeping a "Running" badge and a ticking timer.
- A queued run no longer counts up a duration, and a run that never ran says "never ran". The Started column says "queued 5m ago".
- The "How we picked" trace can be opened again, from the person's own panel.
- The watches-per-week chart shows its count when you hover anywhere in a week's column, and is dated at both ends.
- A downloading request on the Requests page updates itself and says **Checking...** while it does. It stops checking when nothing is moving.
- A Sonarr or Radarr that can't be reached is now named on each title instead of showing no badges.
- "Where is each row actually showing?" no longer reports all clear over a real leak. It now reports a collection of ours with no label, which nothing can hide, and refuses to call a server clean when reads failed.
- A background job waiting for a retry no longer shows the duration of the failed attempt.
- A shared row's result is now kept (trace, per-library breakdown, token cost and its picks). Older runs can't be recovered. Its collections are also tracked like everyone else's, so a row whose title changes every night is cleaned up.
- Docker installs no longer report themselves as source checkouts.
- Accounts that were switched off when they left your server now show **Left the server** and offer **Remove**. The stale rule hiding their old row becomes eligible for tidying out of everyone else's share filter on the next run.

## [1.4.0] - 2026-08-12

### Added

- Shortlist tells you when it can't make a row private. Plex refuses a label share filter for a managed account with a parental Restriction Profile, so those accounts were skipped, and some of them (an "Older Kid" profile, for example) can still see other people's rows. Every run now checks each profiled account with its own token. You get a dashboard alert that can't be dismissed while it's true, a **Sees N rows of others'** badge in the Users list, and an explanation on the person's page. The fix is to clear the Restriction Profile. Disabling the account doesn't help, since that removes their own row, not their view of everyone else's. (#76)
- People who leave your Plex server are badged **Left the server** in the Users list and offer **Remove**, which drops their pick and run history. Remove keeps their original Plex share settings so uninstalling can still restore them. A departure is re-checked every sync, so re-inviting someone brings them back.
- An alert tells you when another tool (Kometa, agregarr, Plex-Meta-Manager) is fighting Shortlist over the Recommended shelf. It fires when the same row has been put back three or more times in a day. It gives two ways out: exclude `shortlist_*` collections in that tool, or turn off **Let Shortlist order the Recommended shelf**.
- You can connect Agregarr under Settings > Connections (its address and API key). At the end of each run Shortlist tells Agregarr where the rows ended up, so Agregarr's next sync keeps the shelf instead of undoing it. Other Agregarr rows keep their order and move down to make room. It is optional, and an unreachable Agregarr gives a warning, not a failed run. (Removed in 1.5.0.)

### Fixed

- A failed run no longer clears the "can see other people's rows" alert. Runs now record whether they got as far as checking, and only one that did can clear a finding. An account whose token couldn't be obtained now counts as unchecked rather than as seeing nothing.
- Rows belonging to a paused or disabled person are no longer moved around the shelf, which caused pointless Plex writes and made a settled shelf look contested.
- Rows no longer get stranded at the bottom of the Recommended shelf. Ordering now runs on every privacy sync and on **Check and fix rows on Plex**, moves only what is out of place, and re-reads the shelf to confirm. It records the result as unverified instead of claiming a shelf it didn't get.
- Dead `label!=shortlist_<person>` excludes are removed from everyone's share filter, once a complete collections read shows no row carries the label and Shortlist's own record says the person left.
- The nightly sweep for departed people ignores an empty roster from plex.tv and refuses to act when more than half the server appears to leave at once.

## [1.3.0] - 2026-08-11

### Added

- Rows can prefer recent releases. **Settings > Finding titles > Recent releases** is a weight: an older title can still reach a row but has to be a better match. The default is 0.5 and applies to every install, existing servers included. Each row adopts it on its next refresh night, so rows shift towards newer titles over the following days. Set it to 0, globally or per row, to rank as before.
- Changing a setting rebuilds the row instead of waiting out its freshness cadence. Each row remembers the settings its contents were chosen under and rebuilds when they change.
- `/api/support/surfaces` reports which Plex surfaces each row is on, and is included in the support bundle.
- A run shows each pick's year and how well rated it was.
- Web search can run on your own hardware with SearXNG. **Settings > Finding titles > AI web search** now offers it as a third backend beside your AI provider's search and Exa, and it works with every AI provider. Set it up under **Connections > Web search**, which replaces the separate per-vendor cards. SearXNG's JSON API is off in a stock install, so add `json` to `search.formats` in its `settings.yml` and restart. A reverse-proxy login has its own username and password fields (the password is encrypted). A login inside the address (`http://user:pass@host`) is refused. A subpath such as `https://example.com/searxng` works. A backend you choose is the only one used. ([#78](https://github.com/stevezau/shortlist/issues/78))

### Changed

- The "Auto" search backend is gone. You now pick one backend. On upgrade every install is set to what it was using: a configured SearXNG, else a configured Exa key, else the provider's own search. A server that had both loses the combined search. Raise a row's seed count if you want that reach back.
- **Connections > Web search** owns the backend and its credentials. **Settings > Finding titles** owns whether the source runs and links to it.
- **Test** on the provider's own web search now performs one real search and tells you if the tool came back empty. Before, a plan or model that couldn't use web search contributed nothing every night without a sign in the UI.
- The run trace lists every candidate under what happened to it (made the shortlist, not in your libraries, lost the cut, already watched), with its rating and release-date multiplier.
- In a run, titles "not in your libraries" say what Radarr or Sonarr did with them, or why they are still waiting.
- "How we ordered the shortlist" marks where each source's and each watched title's turn begins in the rank list.
- Run stats say "Web searches" instead of "Exa searches", and the trace records which backend ran.

### Fixed

- A share filter written by Plex Web (an allow list plus an exclude, such as `label=Age%200%2CAge%203&label!=X`) is now merged correctly instead of being corrupted. This stops the corruption but doesn't undo it. If an account already carries two `label!=` clauses, open Plex > Settings > Users > that account > Restrictions and delete the duplicate exclude line. Shortlist rebuilds what it needs on the next run.
- The broken-row sweep re-reads a collection before deleting it. A sweep where not one of our rows reads as labelled is treated as a failed read.
- A refresh night no longer collapses a row onto one taste.
- Shared rows honour their display order (Shuffled, Highest rated) and stop offering dials they ignore.
- Cold-start rows are full size and from the right library, and "unstarted only" is rechecked.
- An exclusion written URL-encoded is no longer reported as missing in the sharing report.
- Cancel no longer answers "this run isn't currently running" on later presses. A stopping run shows "Stopping..." after a page reload.
- A connection card lists what it needs before what it is.

## [1.2.1] - 2026-08-07

### Added

- A run says what Plex ratings did to it. Open a run, then **How we picked** for a person: the "Watched recently" step states whether the rating policy was off, on with nothing rated low enough, on but the account's ratings ignored as tool-written (a Kometa rating sync, for example), or how many titles a rating dropped. The line shows the setting as it was when the run happened. Earlier runs show only the dropped titles. If a tool wrote some of someone's ratings but not enough to condemn the account, counted and skipped ratings are reported separately.

### Fixed

- A pick's reason said "Because you liked..." when Shortlist only knew what someone watched. It now says "Because you watched...". Runs already recorded keep the old wording.

## [1.2.0] - 2026-08-05

One behaviour change: read the first item before upgrading if any of your rows are set to 0% already-watched, which is the default.

### Changed

- A row set to 0% already-watched now also excludes shows someone has only started. It used to exclude only finished shows, so a series you were two episodes into could be recommended straight back. Rows above 0% are unchanged. If you relied on the old behaviour, set the cap above 0. A row picks this up when it next rebuilds.
- "Only series they haven't started" is now offered on a films-and-shows row, not just a shows-only one. On a 0% row it changes nothing.

### Added

- **Have an issue?** is a new page that replaces the sidebar's Report a bug and Copy diagnostics buttons. It runs twenty-one read-only checks against your own server and names the cause for most problems, such as which library refused someone's token, which setting applied, or why a row is short. Nothing on it changes your server, rows or settings. The checks stay off until you switch them on and turn themselves off after 24 hours. Every check has **Copy for support** and shows what it copies first. The last section files a pre-filled GitHub issue plus a diagnostic to attach. The diagnostic masks credentials, IP addresses and your server's machine id, but give it a skim before posting publicly. It names people on your server by their Plex username, so replace those if you'd rather not publish them.

### Fixed

- A downloaded log zip no longer carries your server's IP address or machine id, and neither does the diagnostic report. URLs keep their scheme and port. The live Logs view is unchanged.
- The documentation described a `recommendations.watched_show_pct` setting that doesn't exist. The finished threshold is fixed, and the docs now say so.

## [1.1.0] - 2026-08-05

One new setting, four fixes, and no breaking changes. An existing install upgrades in place and behaves as before until you change the new setting.

### Added

- **Settings > Finding titles > When someone hasn't watched enough** can be set to **Don't build their row**. No row is created, any row they already have is removed, and it comes back the night they cross the threshold. The default is still a row of the server's highest-rated titles. Any row can override this in its editor. It suits a `{top_seed}` row, which has no favourite to name itself after. ([#66](https://github.com/stevezau/shortlist/issues/66))
- **Enough watch history** (default 10 titles) can now be changed in Settings, so small or new servers can lower it.

### Changed

- A muted `{top_seed}` row is now removed from Plex. It couldn't be matched by title and survived every run.

### Fixed

- A run in progress no longer shows "Started 8m ago" beside a duration of "10m 54s". ([#67](https://github.com/stevezau/shortlist/issues/67))
- A first run no longer fails because the container started before its network did. The plex.tv read that aborts a run now retries for about thirty seconds instead of three.
- The Rows page explains why the admin's Collections tab lists everyone's rows.
- The "How we picked" button no longer strands mid-header for a person with a long display name.

## [1.0.0] - 2026-08-04

First stable release. No breaking changes from `0.1.0-beta.9`. An existing install upgrades in place, and migrations run on boot after a pre-migration backup.

### Added

- A "Because you watched" row can cycle its seed instead of sitting on the newest watch for weeks.
- The row editor is a page showing what the row will do and how it is doing (delivered, watched, runs, last built) beside its settings. Rows can be renamed and deleted from there. **Runs** links to that row's history.
- A way back from Off. The request filter "Wanted by" now searches every title on file, not just the 500-row inbox.
- Two new row orders ([#63](https://github.com/stevezau/shortlist/issues/63)): **Just added** puts whatever is new to the row at the front, and **Taking turns** advances the front by one title a day. Neither changes which titles a row holds. "Newest" is now labelled **Newest released**.
- A rebuilt documentation site, split into eight task-shaped guides.

### Changed

- The read-only Plex audit moved from the Danger zone to Advanced.
- Renaming moved from the Rows list into the editor.

### Fixed

- An un-watch is noticed within the night's read instead of up to a week later.
- A library removed from the server no longer counts as watched forever. A library that is merely unshared is left alone.
- A read that can't get a token from plex.tv now fails instead of being reported as "nothing watched", which could wipe a section.
- The dashboard and Rows pages no longer scroll sideways on a phone, and every route, the wizard, the nav drawer and every dialog fit 390px.
- The drift check's off switch now turns it off.
- Pages no longer wait on Plex. The library list is cached, and a failed refresh serves the last good answer.
- Turning a row off asks first, because the next run takes it off Plex for everyone who has it.
- Rename only offers itself when the name has changed and does the rename directly. Before, it rewrote every collection to the name it already had.
- Warnings look like warnings, small grey text is readable, and settings are explained in plainer words.

## [0.1.0-beta.9] - 2026-08-02

### Added

- Rows choose their own order: Best match (the default), Highest rated, Newest, or Shuffled. Shortlist applies each as a custom order in Plex.
- Highest rated can use IMDb, Trakt, Rotten Tomatoes or Metacritic instead of TMDB, through MDBList (Settings > Finding titles > "Rated by", also in the row editor). TMDB needs no setup. Without an MDBList key, or once its daily quota is spent, a row falls back to TMDB for its whole ordering.

### Changed

- The row editor is five decisions instead of nineteen. Name, who gets it, order, schedule and size are always shown. Artwork, what it draws on, where it appears and requests fold away, each showing its current values.
- Several settings are renamed to say what they do: "Make this a 'watch it again' row" (was "Lead with things they've seen") and "Watches the AI searches from" (was "Recent watches to search", and now hidden on rows that don't use AI web search). Freshness now says it decides which titles a row holds, not their order.

### Fixed

- A "Because you watched X" row now follows the watch it names. It used to stay named after the first thing that seeded it. It rebuilds around the new watch, renames itself when the seed moves, and refreshes nightly.
- The top of a row moves again. A refresh used to pin the strongest two-thirds to the head, so on a 20-title row thirteen positions never changed. Survivors and newcomers are now ranked together.
- The library picker no longer ticks libraries a row never builds in. A movies-only row showed its TV libraries ticked, and touching them could build an empty collection.

## [0.1.0-beta.5] - 2026-07-22

### Fixed

- The run page shows where each pick came from. Runs recorded before this show it too. A pick with no matching record stays blank.

## [0.1.0-beta.4] - 2026-07-22

### Fixed

- The run page shows where each pick came from (the "suggested by TMDB · loosely related" line, which beta.3 showed only on the user page). Picks kept from an earlier run still show nothing, and gain it the first time they are rebuilt.

## [0.1.0-beta.3] - 2026-07-22

### Changed

- Picks resemble what you watched. A row seeded by a medical drama used to come back with sci-fi and reality shows. TMDB's own ordering is now kept, so closest matches rank above loose ones, and "similar" counts for more than a good average rating. A title with a genre foreign to the seed ranks lower. Sources that don't rank their own suggestions (discover, Trakt, the AI sources) are unaffected.
- Rows can come up short. Padding draws only from related candidates, so four fitting titles beat ten with filler. The run log says so and names the closest rejected title.
- Each pick shows the source that surfaced it and how strongly it vouched, such as "suggested by TMDB · loosely related". Sources that don't rank say only who suggested it. The run log carries the seed, source and affinity of every pick at DEBUG.
- Release tags now also publish `:dev`.

## [0.1.0-beta.2] - 2026-07-22

### Added

- The server owner gets a row too, disabled by default. Shortlist used to build rows only for accounts you share with, so a one-person server did nothing. The owner's watch history is read from the PMS local account, named after your plex.tv username. Plex can't hide a collection from the owner, so your own Home shows every person's row. The app says so where it matters. ([#1])
- A run records why each person was skipped (no watch history yet, no candidates survived filtering, the row's libraries don't match their share) and shows it in the run detail. ([#3])
- A Logs view: filter by level, search, follow live, copy, or download every log file as a zip. Plex tokens, bearer credentials and AI provider API keys are stripped from every line served, copied or exported.
- Nicknames let you call someone by another name in a row title without changing their Plex username. Their row stays private. A Tautulli rename now renames the collections already on Plex instead of leaving a stale duplicate. ([#4])
- "Local / OpenAI-compatible" replaces the separate Ollama and OpenAI-compatible providers. One base URL covers llama.cpp, LM Studio, vLLM, LocalAI, Ollama and OpenRouter. Existing Ollama setups migrate automatically. A bare host gains `/v1`, and **Test** lists your models. If a local server rejects OpenAI's strict JSON mode, the request falls back to plain JSON, then to neither. A blank **Model** resolves to a chat model the server reports. ([#7])
- The users roster can be re-synced after setup.
- Unraid Community Applications template and CA profile.

### Changed

- A failed run names the account that blocked it and what went wrong.
- Watch history is scoped to the row's own libraries. A row built from your 4K library used to be shaped by history from libraries it never touches.

### Fixed

- A skipped person is no longer counted as a success. Three skipped users used to read as "3 succeeded".

[#1]: https://github.com/stevezau/shortlist/issues/1
[#3]: https://github.com/stevezau/shortlist/issues/3
[#4]: https://github.com/stevezau/shortlist/issues/4
[#7]: https://github.com/stevezau/shortlist/issues/7

## [0.1.0-beta] - 2026-07-21

First public beta.

### Added

- The nightly pipeline per person: watch history (Tautulli, with a per-person fallback to Plex's own history), candidate sources, ranking, optional AI curation, collection delivery, and a merge-only share-filter privacy sync with snapshots.
- Candidate sources: TMDB similar, TMDB discover-by-taste, Trakt related titles, "AI suggests from your library", and AI web search (through the AI provider's own search or an Exa key, which also gives a local Ollama model web search).
- An optional AI curator (Anthropic, OpenAI, Google or Ollama, with a model picker), or None, the default. It picks only from titles in your library and writes the "Because you watched X" reason. Per-row curation styles and prompts, the AI curator and "AI suggests from your library" were withdrawn before 0.1.0-beta.9. Per-row AI instructions for AI web search returned in 1.10.0.
- Several rows per person and server-wide shared rows, each with its own sources, size, libraries, audience, schedule, placement and poster.
- Freshness as a cadence: rows refresh every N days (nightly to fortnightly), and unchanged rows skip the Plex write.
- Row placement per row: Home, library Recommended shelf, or both, plus position.
- Custom or AI-generated row posters, with `{user}` and `{library_name}` placeholders.
- Each row is labelled `shortlist_<userslug>`, and a `label!=shortlist_<userslug>` exclusion is merged into every other account's share filter. Rows are delivered unpromoted, exclusions merged, and only then promoted.
- Uninstall restores every person's share filters from the snapshot taken before the first restriction write and deletes only `shortlist_*`-labelled collections, with a dry-run preview.
- Safe mode: `SHORTLIST_DRY_RUN=1` makes every run a dry run that writes nothing to Plex.
- Plex tokens and AI keys are encrypted at rest, redacted in the UI and never logged.
- A web app with a dashboard (delivered vs actually watched), users, rows, live run activity, a requests inbox, a first-run wizard and an API token for automation.
- Login with Plex (owner only).
- A requests inbox for wanted-but-missing titles, optionally auto-sent to Sonarr and Radarr, with TMDB or MDBList (IMDb, Rotten Tomatoes, Metacritic, Trakt) as rating source. Each entry shows who wanted it and why, and a **Sent** log records what went out. Rejected titles are never re-queued.
- A multi-arch Docker image on GHCR, a compose example, an Unraid template, a healthcheck, PUID/PGID, and a configurable PMS timeout (`plex.timeout_s`).

### Notes

- The label-based share exclusions need PMS 1.43.2.10687 or later. Older builds ignore the exclusion. The setup wizard shows the server version but never blocks a run over it.
- Collections without a `shortlist_*` label are never modified or deleted, so Kometa coexistence is safe.
- Plex can't hide collections from the server owner, so the owner's own Home shows every row.

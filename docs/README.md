<!--
Browsing this folder on github.com? You're in the right place, these .md files
are the docs. They're also published as a website, which is easier to read:

    https://shortlistapp.dev/

This file exists only for the github.com folder view. The website's home page is
index.md, and _config.yml excludes this file from the build so the two don't
fight over the `/` URL.

Because no Liquid runs here, links to the website are written out in full rather
than built from site.url/site.baseurl.
-->

# Shortlist documentation

**[Read these as a website →](https://shortlistapp.dev/)**

| Guide                                                     | What's in it                                                       |
| --------------------------------------------------------- | ------------------------------------------------------------------ |
| [Getting started](getting-started.md)                     | Docker install, first login, the setup wizard, your first run      |
| [Guides](guides.md)                                       | Rows, schedules, requests, AI cost, troubleshooting                |
| [Reference](reference.md)                                 | Configuration keys, API endpoints, environment variables, defaults |
| [FAQ](faq.md)                                             | Privacy model, Plex requirements, Kometa coexistence, uninstalling |
| [Plex how-to](plex-how-to.md)                             | What Plex does about recommendations, and the manual methods       |
| [Per-user Plex collections](plex-per-user-collections.md) | The label and share-filter mechanism that keeps rows private       |
| [Plex Watchlist requests](plex-watchlist-requests.md)     | Seerr, Pulsarr, Radarr, Sonarr and Shortlist, and what each needs  |
| [Christmas and Halloween rows](plex-christmas-halloween-rows.md) | Plex's own row, by hand, Kometa, Agregarr and Shortlist     |
| [Pick a film for a group](plex-movie-night.md)            | Random picks, swiping apps, and films nobody has seen              |
| [How a row is filled](guides/rows/how-a-row-is-filled.md)        | Because you watched and Watch it again rows, cold start, title order |
| [AI and cost](guides/ai.md)                               | What AI adds, which search backend to pick, keeping the bill small |

## Checking the website

Use Ruby 3.3 and the pinned GitHub Pages renderer dependencies:

```bash
BUNDLE_GEMFILE=docs/Gemfile bundle install
BUNDLE_GEMFILE=docs/Gemfile bundle exec jekyll build --source docs --destination /tmp/shortlist-docs
python scripts/check_docs_site.py /tmp/shortlist-docs --browser
python scripts/build_llms_full.py
```

The browser check uses Playwright Chromium and checks generated links and assets, all pages at
320, 390 and 1440 pixels, mobile navigation, focus and search. It serves only the local build.
The default installation follows `stable_version` in `_config.yml`; update it and `stable_released`
at release, run `python scripts/build_feed.py` for the release feed, and remove a page's Development
preview boxes (`<details class="dev-preview">`, plus `dev_preview: true` in its front matter once the
last one goes) only when the corresponding features reach stable. A page that is wholly about an unreleased
feature carries `unreleased: true` in its front matter and says so in its first paragraph. Remove both in the
release commit. Do the same with any sentence that says a feature comes with the next release:
`tests/unit/repo/test_docs_config_release.py` lists them once the CHANGELOG has nothing unreleased.
Recapture sample-account screenshots against the documented build, keeping their channel labels.

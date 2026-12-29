/** Where Help / Report-a-bug send people: the project's GitHub. */
import { buildParts } from "@/lib/format";

export const GITHUB_REPO = "https://github.com/stevezau/shortlist";

/** The documentation SITE, not the repo README. "Help & docs" opens this rather than GitHub, which would drop a
 *  non-technical owner into a source tree with a long README at the bottom of it; the site has the
 *  same material split into pages, searchable, and readable on a phone. */
export const DOCS_URL = "https://shortlistapp.dev/";

/** How to turn on assistant access (the MCP address) and connect a client. */
export const DOCS_ASSISTANT_URL = "https://shortlistapp.dev/guides/assistant-access/";

export const DOCS_SINGLE_SIGN_ON_URL = "https://shortlistapp.dev/guides/single-sign-on/";

export const DOCS_LIBRARY_SEARCH_URL = "https://shortlistapp.dev/guides/title-sources/#search-your-library";

export const DOCS_TRAILER_ROWS_URL = "https://shortlistapp.dev/guides/requests/#show-them-in-plex";

/** The guides section on tools that fight Shortlist for the Plex Recommended shelf. Linked from
 *  Settings → Row placement, which links here instead of carrying the whole explanation inline.
 *
 *  Points at the Agregarr VERSION check, not the shelf-shuffling section next to it. The sentence
 *  in the app names one specific exposure — an out-of-date Agregarr putting other people's rows on
 *  your Home — and only this section says which build you are on and which one fixes it. The
 *  general section covers label exclusion and shuffling, and never mentions it. */
export const DOCS_SHELF_CONTENTION_URL =
  "https://shortlistapp.dev/guides/rows/placement/#if-you-also-run-agregarr";

/** Where "Star on GitHub" goes. There is no URL that stars a repo — Orca can offer one click only
 *  because it drives the `gh` CLI on a developer's machine — so this opens the repo, where the Star
 *  button is. */
export const STAR_URL = GITHUB_REPO;

/** The bell's one-time ask for a star. Following any star link answers it, so it never shows again. */
export const STAR_ASK_ID = "star-on-github";

/** Where "Buy me a coffee" goes. Ko-fi rather than GitHub Sponsors: Sponsors needs a GitHub account
 *  and a card, which most Plex owners reading this sidebar do not have to hand, while Ko-fi takes a
 *  guest checkout (card, Apple/Google Pay, PayPal) and charges no fee on one-time tips. GitHub
 *  Sponsors is still offered on the repo, via FUNDING.yml, to the people who arrive there. */
export const COFFEE_URL = "https://ko-fi.com/stevezau";

/** Where "Ask a question" goes: the Q&A category, NOT `discussions/new`.
 *
 *  The new-discussion form does not search anything, so linking it straight would ask every person
 *  to type a question that may already have an accepted answer two rows down. The category page
 *  lists those and carries its own "New discussion" button, which costs one click and saves a
 *  duplicate. Q&A specifically because it is the one answerable category — a question posted to
 *  General can never be marked answered, so the next person searching finds a thread with no
 *  visible resolution. */
/** How to report a privacy or security problem out of public view. */
export const SECURITY_POLICY_URL = `${GITHUB_REPO}/security/policy`;

export const DISCUSSIONS_URL =
  "https://github.com/stevezau/shortlist/discussions/categories/q-a";

/** A "new issue" URL with the bug body pre-filled — the build and browser are the two facts every
 *  report needs and users never think to include, so we add them for free. Everything else is a
 *  prompt they fill in. GitHub reads `body`/`labels` from the query string.
 *
 *  Takes the whole version payload rather than a bare version STRING, because on a `:dev` build the
 *  version alone is wrong in the place it does the most damage: `current_version` is the last
 *  released version, so a report from five commits past 1.4.0 would be triaged against 1.4.0. On a
 *  pre-release the commit is what identifies the build, so that is what gets stamped. */
export function newBugReportUrl(
  info?: {
    current_version?: string;
    git_branch?: string;
    git_sha?: string;
  } | null,
): string {
  const build = buildParts(info).join(" ");
  const body = [
    "**What happened?**",
    "",
    "",
    "**What did you expect instead?**",
    "",
    "",
    "**Steps to reproduce**",
    "1. ",
    "2. ",
    "",
    "**Diagnostics** (In Have an issue?, select Switch on the checks, then Copy the summary at the bottom. It includes Plex usernames, so check it before posting.)",
    "",
    "",
    "---",
    `Shortlist build: \`${build || "unknown"}\``,
    `Browser: \`${typeof navigator === "undefined" ? "unknown" : navigator.userAgent}\``,
  ].join("\n");
  const params = new URLSearchParams({ labels: "bug", body });
  return `${GITHUB_REPO}/issues/new?${params.toString()}`;
}

/** Why a smart collection can slow every run on a big TV library, and what to change. Linked from the run page. */
export const DOCS_SLOW_RUNS_URL =
  "https://shortlistapp.dev/guides/troubleshooting/#runs-are-slow-on-a-big-tv-library";

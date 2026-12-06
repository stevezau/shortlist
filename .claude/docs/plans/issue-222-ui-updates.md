# Issue #222 UI updates: plan

Branch: `agent/issue-222-ui-updates` from `origin/dev`. Conventional commits, one per item (`feat(web)`, `feat(notifications)`, `fix(requests)`).
CHANGELOG: `## [Unreleased]` is empty and 1.16.2 entries carry issue links, so add one line per user-visible change
under Unreleased (Added: rail toggle, footer icons, star notification; Fixed: panel). Writing.md changelog style, link #222.

Rules read: frontend, writing, docs, python, testing, commenting, web/AGENTS.md. Item 2b and 3 touch no Plex or plex.tv write path
(plex-safety.md not triggered). No schema change (no migration). Item 3 touches the durable acquisition ledger: Architecture Review not
required by AGENTS.md triggers, but privacy-lens runs on the server diff.

## Item 1: collapsible desktop rail (web/src/components/layout/app-shell.tsx)

Files: app-shell.tsx, activity-pill.tsx, new `web/src/lib/use-rail-collapsed.ts`, new tests.
- Hook `useRailCollapsed(): [boolean, (v: boolean) => void]`. Key `shortlist.nav.rail-collapsed`, value "1". Same try/catch pattern as
  rows.tsx:23-50 (storage can be blocked). Default false.
- `NavBody({ collapsed = false }: { collapsed?: boolean })`. Drawer calls `<NavBody />` unchanged (collapsed false). Only `AppShell` passes it.
- Rail `<aside>`: `w-60` becomes `w-60` / `w-16` by state (`transition-[width]`, add `motion-reduce:transition-none`). Header row: when collapsed
  show wordmark-less layout (bell + activity indicator stacked, or just the toggle plus bell; implementer measures at 1024 and 1280, bell
  popover is `align="left"` and already overflows the rail, z-30 stays).
- Toggle: real `<button>` in the rail header, icons `PanelLeftClose` / `PanelLeftOpen` (lucide). `aria-label` "Collapse sidebar" /
  "Expand sidebar", `aria-expanded={!collapsed}`, `title` same. Only inside the `md:flex` aside, so mobile never sees it.
- Collapsed nav item: render icon only (label in a `sr-only` span is NOT allowed: names must stay identical, so keep the existing `aria-label`
  logic and make it always set when collapsed: `announced ?? label`), `title={label}` (the dimmed title keeps its text, which already says
  requests are off; prefix with the label when collapsed). Attention dot becomes an absolutely positioned dot on the icon; count becomes a
  small badge on the icon (`aria-hidden`, text unchanged: counts are not in the accessible name today). Link classes: centred, `px-0`/`justify-center`.
- ActivityPill: `compact?: boolean` prop. Compact renders the same NavLink to /runs as a square (spinner or tone dot only), `title`
  and `aria-label` = `activity.text`. Expanded rendering unchanged.
- SessionFooter collapsed: hide "Signed in as" and build label (keep the build label in `title` of the sign-out icon button is not needed);
  Sign out becomes icon-only `Button` (`size="icon"`, `aria-label="Sign out"`, `title="Sign out"`). sign-out.test.tsx uses NavBody expanded: stays green.
- Tailwind tokens only. `:focus-visible` already via navLinkClass; check the icon buttons have it.

Tests (write first): `web/src/test/nav-collapse.test.tsx`
- default: render `AppShell`-level rail (or NavBody collapsed=false) shows visible "Rows" text; toggle button named "Collapse sidebar".
- click toggle: `localStorage["shortlist.nav.rail-collapsed"]==="1"`, link "Rows" still found by name, has `title`="Rows", no visible text node; button now "Expand sidebar".
- preset localStorage "1" renders collapsed on first paint; blocked localStorage (getItem throws) renders expanded without throwing.
- collapsed: Privacy attention still exposes name "Privacy (needs attention)"; count badge present for Rows.
- ActivityPill compact: link named by activity text.
Existing, must pass unedited: mobile-navigation, nav-badges, support-links, help-links, sign-out tests.

## Item 2a: footer icon row

- `HelpLinks` and `SupportLinks` stay exported with the same names/props (tests render them alone). Each renders its two `<a>`/`NavLink` as icon-only
  (`aria-label` = current text, `title` = same, `h-9 w-9 justify-center rounded-md`). Keep `navLinkIdleClass` (support-links.test asserts the
  link class contains `text-muted-foreground`, icon classes `fill-primary` / `text-support`, all links `target=_blank` + `rel=noopener`).
  The Issue NavLink keeps `selectedVerticalClass` when active.
- NavBody footer block: one `<div className="flex items-center justify-center gap-1 border-t px-3 pt-3">` holding `<HelpLinks /><SupportLinks />`
  (Fragments, so they sit side by side). Rail collapsed width 4 icons wrap to 2x2 (`flex-wrap`); verify at w-16.
- Rewrite the SupportLinks doc comment (app-shell.tsx:160-164): rule is no prompt that pops over the page or follows people around; a one-time
  bell notification is fine. Also drop the "beside Help ... quiet words" wording that no longer applies.
- Test: extend nothing existing; add to nav-collapse.test.tsx: the four links share one parent element, each has `title` equal to its accessible name.

## Item 2b: one-time star notification

Server: shortlist/server/notifications.py, shortlist/server/api/notifications.py, web/openapi.snapshot.json, web/src/lib/api-schema.d.ts (generated),
web/src/components/layout/notification-bell.tsx.
- Signal (cleanest existing): the earliest real delivery. `min(PickRow.created_at)` joined to `Run` with `Run.dry_run.is_(False)` (picks:
  models.py:645-660; the PickRow comment at models.py:628-637 names `min(picks.created_at)` as the per-person delivery clock), and
  `min(RunSharedRow.delivered_at)` (models.py:638) for shared rows; take the earlier non-null. Fires when `now - earliest >= 7 days`.
  Rejected: `Run.finished_at` of an ok run (an ok run can deliver nothing). Implementer must confirm dry runs write no PickRow
  with run_id of a dry Run; the join on `dry_run False` makes it safe either way. Compare with `_aware()` (notifications.py:729).
- Builder `_star_on_github(session) -> dict | None` added to `candidates` in `build_notifications` (:1138) near the end.
  `{id: "star-on-github", severity: "info", title: TITLE, body: BODY, action_url: STAR_URL, action_label: "Star on GitHub", dismissable: True, dismiss_on_action: True}`.
  Stable id, so dismissing is permanent (same as `owner-sees-all-rows`). Nothing else gates it.
- Server STAR_URL: none exists. Add `STAR_URL = "https://github.com/stevezau/shortlist"` constant at top of notifications.py (check
  `shortlist/__init__.py`/version_check.py for an existing repo URL constant first and reuse it).
- Text (owner picks, placeholders until then): TITLE = "Like Shortlist?" or "Built by one person"; BODY = matching option. Plain:
  "A star on GitHub helps other Plex owners find it. You won't see this again." Personal: "If Shortlist has earned its place on your server, a GitHub star helps others find it. I won't ask again." Run `check_prose.py`.
- Smallest dismiss-on-click: add `dismiss_on_action: bool = False` to `NotificationOut` (api/notifications.py:20-37; declared so the default
  applies and the OpenAPI schema shows it). Other builders unchanged (default False; the model supplies it). In NotificationRow, the action
  `<a>` and `<Link>` get `onClick={() => item.dismiss_on_action && onDismiss(item.id)}` (Link keeps `onNavigate`). `AppNotification` type in
  web/src/lib/types.ts derives from api-schema: check it picks up the field, else extend via the generated type, not by hand.
- Refresh snapshot using the command in tests/unit/test_openapi_snapshot.py, then `pnpm -C web gen:api`. Commit both generated files.

Tests (first):
- tests/unit/test_notifications.py `TestStarOnGithub`: not shown with no real delivery; not shown when only a dry-run run has picks; not
  shown at 6 days; shown at 7 days (PickRow path, and RunSharedRow path); dismissed id never returns even after more time; payload has
  `action_url == "https://github.com/stevezau/shortlist"`, `dismissable`, `dismiss_on_action` true; other builders' dicts have no
  `dismiss_on_action` true (e.g. update_alert).
- tests/integration (existing notifications API test file, find with grep): GET lists it, POST /dismiss then GET omits it; response key
  `dismiss_on_action` present and False for another notification.
- web/src/test/notification-bell.test.tsx (add cases, do not edit existing): clicking "Star on GitHub" calls dismiss with its id and keeps
  href/target; clicking a notification link without `dismiss_on_action` does not dismiss.
- tests/unit/test_openapi_snapshot.py must pass (drift check).

## Item 3: acquisition panel lists only what needs the owner

Files: shortlist/server/api/requests.py (:852-890), web/src/components/requests/request-sections.tsx (:55-95), docs x3, docs/llms-full.txt, tests.
- Finding (reported to owner): reserved/external_started cannot stay stuck. (a) `recover_abandoned_request_dispatches`
  (request_actions.py:489-512) runs at startup before workers and turns external_started to outcome_unknown and reserved to refused, for
  origin manual and automatic; (b) `AutomaticRequestGuard` finally-block (request_actions.py:~495) marks an unrecorded claim outcome_unknown;
  (c) the assistant path flips external_started to outcome_unknown on replay (assistant/request_adapter.py:199-203). A live in-flight claim is
  transient (seconds) and the UI said "Active claims cannot be released" for it. run_spend.py has nothing on these claims.
  One gap: origin "assistant" claims (default origin, operation_models.py:91) are only repaired when that operation replays; the startup sweep
  skips them. Decision for owner below; plan default = list outcome_unknown only.
- Change the query filter to `status == "outcome_unknown"` (`.in_` replaced). Items shape unchanged (status stays in payload). Update the
  docstring: "uncertain outcomes the owner must check".
- Do NOT touch the duplicate guard (request_actions.py:160-195, :424) or the `Literal["outcome_unknown","succeeded"]` on the release body
  (keep the release contract). After release: claim status becomes "released", Event `requests.claim_release` is written, and "released" is
  outside the guard's status set, so the title is sendable again. The candidate row is untouched: for outcome_unknown it is still `pending`
  (finish_candidate_in_session only changes it on "requested"), so it reappears in the inbox for a normal send. Note it in the api.md text.
- Panel (request-sections.tsx): drop `active`, "Active claims cannot be released." and the succeeded/reserved/started labels; the only status
  is outcome_unknown, so the line under the title is `{destination}`; button "Allow retry" always shown, mutate with
  `expectedStatus: "outcome_unknown"` (narrowing `if` goes away). Heading "Sends we couldn't confirm". Body, one sentence:
  "Check whether each title arrived in Radarr, Sonarr or Overseerr, and allow a retry only if it didn't." Error fallback copy keep but
  drop the word "claim": "Could not allow a retry. Check the destination again." Keep `aria-labelledby`.
  The component keeps rendering null when the list is empty.
- Docs: assistant-access.md ~268, api.md 385-392, assistant.md ~274: replace "Acquisition checks needing review" with "Sends we couldn't
  confirm"; api.md says the list returns only `outcome_unknown` claims, release still accepts `outcome_unknown` and `succeeded`, release
  makes the title sendable again and sends nothing. Then `python scripts/build_llms_full.py`. writing.md: no dashes, no history.

Tests (first; they fail on current code):
- tests/integration/test_request_claims_api.py: new `test_a_succeeded_claim_is_not_listed` (also reserved, external_started absent; refused
  and released absent; outcome_unknown present). Assert the duplicate guard still 409s a send for the succeeded title.
- Existing :96 `test_owner_recovery_rejects_active_claims_and_bearer_auth` seeds an external_started claim and does `[0]` on the list, and
  web `requests-page.test.tsx:177-192` renders external_started and asserts the old heading/copy/"Active claims" text. These encode the contract
  the owner has now reversed: they cannot pass unedited. Do not weaken them silently: split the assertions that are still true
  (bearer 401/403, 409 on bad token or wrong status; release of outcome_unknown) into new tests, and replace the old ones with tests of
  the new behaviour. State this in the PR body. Reviewer test-lens must confirm no coverage was lost.
- requests-page.test.tsx new: heading "Sends we couldn't confirm" and the sentence render; only an Allow retry button; click calls
  `releaseAcquisitionClaim(1, token, "outcome_unknown")`; no "Active claims" text.

## Done when (run in this order, from repo root, one pytest at a time)

```
pytest tests/unit/test_notifications.py tests/unit/test_openapi_snapshot.py tests/unit/test_llms_full.py tests/integration/test_request_claims_api.py <notifications API test file>
pnpm -C web test -- nav-collapse notification-bell requests-page mobile-navigation nav-badges support-links help-links sign-out
pnpm -C web exec tsc -b
pnpm -C web lint
ruff check . && ruff format --check .
python scripts/check_prose.py
pnpm -C web build
```
Full suite only via `gh workflow run ci.yml --ref agent/issue-222-ui-updates`. e2e: build web first, then
`pytest tests/e2e/test_issue_page_e2e.py -m e2e` (finds a link by name). Look at the rail in a browser at 320, 1024, 1280 via
`bash scripts/devrun.sh`, expanded and collapsed, bell popover open in both.

Out of scope: a "request again" action on the Sent tab; the drawer layout beyond the icon row; any tooltip dependency; the duplicate-send
guard; Plex write paths; schema.

Reviewers: test-lens (always); privacy-lens (server: notifications, requests list); docs-lens (UI text, three docs, notification text).
No Architecture Review (no AGENTS.md trigger: no Plex write, migration, auth, or watch-history mapping). The star signal reads
pick timestamps only, never who watched what.

## Owner decisions (2026-12-06, override anything above)

- Star text: title "Like Shortlist?", body "We'd appreciate a star on GitHub, as it helps other Plex owners find
  Shortlist. You won't see this again." Action label "Star on GitHub".
- The action must be a real button, not a text link. Rename the new field `dismiss_on_action` to
  `call_to_action: bool = False`: when true, the bell renders the action as a small `Button` (asChild around the
  external `<a>`, Star icon, opens in a new tab) and clicking it dismisses the notification. Notifications without
  it render exactly as today.
- Open question 1: yes. The Item 3 behaviour change is owner-requested; replace the contradicted assertions, keep
  the still-true ones, and list each in the PR body.
- Open question 2: no sweep change. List `outcome_unknown` only; a stuck assistant `external_started` claim had no
  action in the old panel either.
- Open question 4: yes, hide the wordmark when collapsed; check the bell popover at 1024 and 1280.
- Branch: work on the existing `stevezau/ui-updates` (it equals origin/dev).

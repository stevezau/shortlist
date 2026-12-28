---
name: Shortlist
description: The self-hosted admin console for private, per-person Plex recommendation rows.
colors:
  primary: "hsl(43 92% 55%)"
  primary-foreground: "hsl(30 90% 8%)"
  accent: "hsl(43 55% 15%)"
  accent-foreground: "hsl(43 92% 72%)"
  background: "hsl(240 8% 6%)"
  card: "hsl(240 6% 9%)"
  elevated: "hsl(240 6% 12%)"
  raised: "hsl(240 6% 15%)"
  secondary: "hsl(240 5% 15%)"
  muted: "hsl(240 5% 13%)"
  border: "hsl(240 5% 17%)"
  border-strong: "hsl(240 5% 24%)"
  input: "hsl(240 5% 19%)"
  foreground: "hsl(40 12% 94%)"
  muted-foreground: "hsl(40 5% 64%)"
  faint-foreground: "hsl(40 4% 52%)"
  success: "hsl(152 55% 45%)"
  warning: "hsl(38 92% 52%)"
  destructive: "hsl(0 72% 51%)"
  destructive-foreground: "hsl(0 0% 98%)"
  destructive-text: "hsl(0 72% 63%)"
  plex: "hsl(40 96% 47%)"
  support: "hsl(330 70% 68%)"
  chart: "hsl(205 75% 62%)"
typography:
  headline:
    fontFamily: "\"Source Sans 3 Variable\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: "2rem"
    letterSpacing: "-0.025em"
    fontFeature: "\"tnum\""
  title:
    fontFamily: "\"Source Sans 3 Variable\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 600
    lineHeight: 1.25
    fontFeature: "\"tnum\""
  body:
    fontFamily: "\"Source Sans 3 Variable\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: "1.25rem"
    fontFeature: "\"tnum\""
  label:
    fontFamily: "\"Source Sans 3 Variable\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 600
    lineHeight: "1rem"
    letterSpacing: "0.05em"
    fontFeature: "\"tnum\""
  mono:
    fontFamily: "\"JetBrains Mono\", ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "0.75rem"
    fontWeight: 400
    lineHeight: "1rem"
    fontFeature: "\"liga\" 0, \"calt\" 0"
rounded:
  sm: "6px"
  md: "8px"
  lg: "10px"
  xl: "14px"
  full: "9999px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "6": "24px"
  "8": "32px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "8px 16px"
    height: "36px"
  button-outline:
    backgroundColor: "{colors.elevated}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "8px 16px"
    height: "36px"
  button-outline-hover:
    backgroundColor: "{colors.raised}"
  button-ghost-hover:
    backgroundColor: "{colors.elevated}"
    textColor: "{colors.foreground}"
  button-destructive:
    backgroundColor: "{colors.destructive}"
    textColor: "{colors.destructive-foreground}"
    rounded: "{rounded.md}"
    height: "36px"
  option-unselected:
    backgroundColor: "{colors.elevated}"
    textColor: "{colors.muted-foreground}"
    rounded: "{rounded.md}"
  option-selected:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
  nav-item:
    textColor: "{colors.muted-foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "8px 12px"
  nav-item-active:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.foreground}"
  card:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.xl}"
    padding: "24px"
  status-cell:
    backgroundColor: "{colors.card}"
    padding: "12px 16px"
  input:
    textColor: "{colors.foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "4px 12px"
    height: "36px"
  badge:
    backgroundColor: "{colors.elevated}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.full}"
    padding: "2px 10px"
---

# Design System: Shortlist

For the admin app in `web/src`. The website in `docs/` has its own stylesheet. Tokens live in `web/src/index.css` and
`web/tailwind.config.ts`; the front matter above mirrors them.

Shortlist is a control panel read for a few minutes at a time, usually after a nightly run. It is dark only: warm text
on near-black, one accent colour (amber), one card layer, hairlines inside it. Emoji in row names are the owner's data
and render as typed; never use emoji as interface chrome.

## Colors

- **Amber** (`primary`): the one primary action on a screen, the focus ring, the caret, the 2px selected edge and text
  links. `primary-foreground` is the only text colour on it.
- **Amber Wash** (`accent` family): a rare eye-catching badge (a run's **Building**), as a 10% tint with a 40% border.
- **Surfaces**, darkest first: `background` (page), `card` (panels, status cells, rail, mobile bar), `elevated`
  (resting controls, badges, popovers, toasts, ghost hover), `raised` (selected, and hover on resting controls).
- **Edges:** `border` for hairlines; `border-strong` only on things that must read as controls.
- **Text:** `foreground` for copy, `muted-foreground` for secondary lines, `faint-foreground` for fact labels and
  column headings. Faint passes AA only up to `elevated`.
- **Status:** `success`, `warning`, `destructive`, as dots, 15% tinted badges and red buttons.
- **Plex Gold** (`plex`): the Sign in with Plex button and the brand mark. **Pink** (`support`): the coffee icon.
  **Sky blue** (`chart`): dashboard data series. Pink and blue carry no status meaning.

### Named Rules
**The One Amber Rule.** Exactly one filled-amber control per screen. A second action is an outline button. Hover on
neutral controls stays neutral.

**The Status Is Not Decoration Rule.** Green, warning amber and red appear only to report a real state.

**The Words Get Their Own Red Rule.** Red text uses `destructive-text`; `destructive` is for fills under white text.

## Typography

Source Sans 3 Variable, and JetBrains Mono, both self-hosted. There is no display face.

- **Headline** (600, 24px, tight tracking): the page title, once per screen.
- **Title** (600, 18px): status values and panel titles; 16px for secondary figures.
- **Body** (400/500, 14px): almost everything.
- **Meta** (12-13px, muted or faint): lines under a value, timestamps, footnotes.
- **Fact label** (600, 12px, uppercase, 0.05em, faint): names the figure under it. It is not a section heading.

### Named Rules
**The Tabular Rule.** Numerals are tabular everywhere. Never switch a figure column back to proportional.

**The Literal Mono Rule.** Mono is only for text a person might copy elsewhere (filters, cron, logs, keys). Ligatures
stay off, or `label!=` draws as "≠".

## Layout

- From `md` (768px) a sticky rail (240px, folds to 64px) sits beside the content, padded 32px. Below it, a sticky top
  bar opens the same list in a dialog drawer. Verify down to 320px.
- Content is capped at 1800px. Pages stay full width, form pages included.
- Every screen starts with the page header: title, one line under it, actions on the right (wrapping beneath when they
  don't fit), 24px below. No icon tile.
- 4px spacing base: 8-12px inside components, 16px between related blocks, 24px between sections and in cards.

**The Run-First Rule.** The dashboard and a run's page show the facts about the run first: the status strip, then
any privacy callout, then the rest.

## Elevation & Depth

Depth is tonal plus one soft shadow, `shadow-elevated`, on cards and the status strip. Things that float above the
page (dialogs, popovers, menus, toasts, save bars) may use a heavier one. Selection is an inset amber edge
(`shadow-selected-x` / `-y`), from `lib/selected.ts`.

**The One Card Depth Rule.** A card never sits inside a card. Divide a panel with 1px hairlines; a status strip gets
them from a 1px grid gap over the border colour.

## Shapes

Radius: cards 14px; status strip, nav items and overlays 10px; buttons, inputs and segments 8px; small pieces 6px;
badges, dots and avatars round. Edges are 1px; the only 2px line is the amber selected edge.

## Components

Use `components/ui/` and `components/fields/segmented.tsx` before writing a new control.

- **Buttons:** 36px (32 small, 40 large), 14px medium, 16px icon, 8px gap. `default` is amber; `outline` (elevated,
  strong edge, hover raised) is the choice for every other action; `ghost`, `link`, `destructive`. Small and icon
  sizes add an invisible 44px touch target.
- **Segmented options and chips:** resting is `unselectedClass`, selected `selectedClass` (raised, amber bottom edge).
  `joined` makes one bordered bar. Vertical lists use `selectedVerticalClass` (amber left edge). Don't invent a third.
- **Badges:** 12px semibold pill. A plain label stays neutral; status badges tint; destructive is solid.
- **Cards:** `card` surface, 14px radius, hairline border, `shadow-elevated`, 24px padding.
- **Inputs:** 36px, transparent, `input` border, muted placeholder, amber focus ring, 50% when disabled.
  On a page led by a search, the box and its button are 48px and the box sits on `card`.
- **Navigation:** 14px medium items, 16px line icon, warning dot or count at the right. Help, issue, star and coffee
  icons and the signed-in user sit below a hairline.
- **Brand mark:** a `fill-plex` rounded square with two sparkles (`components/brand.tsx`), flat: no gradient or glow.
  Same drawing as the favicon and website logo.
- **Status strip:** one panel of facts, four on the dashboard and five on a run, never a card per fact. A cell is a
  fact label with a dot or icon, the value, and a 13px muted line. One column on phones, two from `sm`.
- **Tabs:** a 2px amber underline with no raised surface. This is an exception; new tab-like controls use the
  segmented recipe.
- **Motion:** short and functional. `prefers-reduced-motion` collapses all animation.

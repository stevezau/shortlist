# Web app

Rules for `web/` that the root `AGENTS.md` does not cover. Conventions are in `.claude/rules/frontend.md`.

## Commands

All from the repo root with `pnpm -C web`. The scripts are in `web/package.json`.

- `pnpm -C web install`, `dev`, `build` (runs `tsc -b && vite build`), `lint` (eslint), `test` (vitest run).
- Type check with `pnpm -C web exec tsc -b`. `tsc --noEmit` skips the test files and CI does not.
- Use pnpm only. Never `npm` or `npx`. There is no prettier here, and `npx prettier` pulls a foreign version
  that reflows lines you did not touch.
- One file while editing: `pnpm -C web test -- <path or name filter>`.

## Layout

- Tests are in `web/src/test/`, in the same folders as `web/src/`, named `<thing>.test.ts` or `.test.tsx`. Shared
  fixtures are in `web/src/test/support/`.
- Shared helpers are in `web/src/lib/`, in a folder per area (`rows/`, `runs/`, `hooks/`). Inputs used on more than
  one page are in `web/src/components/fields/`. The API client, `ApiError` and `apiErrorMessage` are in
  `web/src/lib/api.ts`. Reuse them before writing a new error message. A failed connection test arrives from
  the server as a finished sentence: render it as sent.
- Colours, spacing, buttons and selected states follow `DESIGN.md` in the repo root.
- Copy follows `.claude/rules/writing.md`. Run `python scripts/check_prose.py` after changing UI strings.

## API types

- `web/src/lib/api-schema.d.ts` is generated. Never edit it by hand.
- `pnpm -C web gen:api` reads `web/openapi.snapshot.json`, never a running backend.
- When a backend route or response model changes, refresh the snapshot. The command is in
  `tests/unit/server/test_openapi_snapshot.py`. Then run `gen:api`.

## End to end

- Playwright e2e is in `tests/e2e/`, run from the repo root with `pytest -m e2e`. It serves the built SPA from
  `web/dist` against `tests/fakes/fake_plex.py`.
- Run `pnpm -C web build` first. A stale `web/dist` tests the old app, and a commit can leave it stale.
- Run e2e only when the change is in the wizard or a flow it covers.

## Checking a screen

- Boot the real app with `bash scripts/devrun.sh` (throwaway config, port 5960, dry run) and point Vite at it.
- Look at 320, 1024 and 1280 px as well as phone and desktop widths.

# Web app

What `.claude/rules/frontend.md` and the root `AGENTS.md` don't say. Use pnpm only, from the repo root
(`pnpm -C web <script>`).

- Type check with `pnpm -C web exec tsc -b`. `tsc --noEmit` skips the test files and CI does not.
- One test file: `pnpm -C web test <part of its path>`. Don't add `--`: the filter is then ignored and every test
  runs.
- There is no prettier here. `npx prettier` pulls a foreign version and reflows lines you did not touch.
- Reuse `apiErrorMessage` from `src/lib/api.ts` before writing an error message. A failed connection test arrives
  from the server as a finished sentence: render it as sent.
- Look and selected states follow `DESIGN.md`; copy follows `.claude/rules/writing.md`.
- When a backend route or response model changes, refresh `openapi.snapshot.json` (command in
  `tests/unit/server/test_openapi_snapshot.py`), then `pnpm -C web gen:api`. It never reads a running backend.
- E2e (`pytest -m e2e`) serves the built `web/dist`: build first, or it tests the old app. A commit can leave it
  stale. Run e2e only when the change is in the wizard or a flow it covers.
- To check a screen, run `bash scripts/devrun.sh` and start Vite with
  `SHORTLIST_API_PROXY=http://localhost:5960`. Look at 320, 1024 and 1280 px as well as phone and desktop widths.

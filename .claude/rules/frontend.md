---
paths:
  - "web/**/*.ts"
  - "web/**/*.tsx"
  - "web/**/*.css"
---

# Frontend Conventions

- API types are generated (`pnpm -C web gen:api`). Never hand-write request or response types.
- Style with Tailwind tokens. No arbitrary hex values: extend the theme.
- Every data view handles four states: loading (skeleton), error (message and retry), empty (why, and what to
  do), success.
- Live progress uses `useSSE` in `lib/sse.ts`: one EventSource per page, not per widget.
- Respect `prefers-reduced-motion`.
- Copy follows `.claude/rules/writing.md`. Errors never show raw error codes.
- Logic in hooks and utils gets vitest coverage; components with branching UI get testing-library tests.

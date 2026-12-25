import { describe, expect, it } from "vitest";

import { githubIssueSnippet } from "@/lib/github";
import type { RunDetail, RunUserResult } from "@/lib/types";
import { makeRun, makeRunUser } from "@/test/run-fixtures";

/** A scheduled run in which one person failed. */
const failedRun = (patch: Partial<RunDetail> = {}) =>
  makeRun({ id: 12, trigger: "schedule", status: "error", stats: { users_ok: 4, users_error: 1 }, ...patch });

const failedResult = (patch: Partial<RunUserResult> = {}) =>
  makeRunUser({ username: "Sarah", status: "error", error: "TMDB 401 Unauthorized", ...patch });

describe("githubIssueSnippet", () => {
  it("includes the run id, trigger, user, status, and error body", () => {
    const snippet = githubIssueSnippet(failedRun(), failedResult());

    expect(snippet).toContain("- Run: #12 (schedule)");
    expect(snippet).toContain("- User: sarah");
    expect(snippet).toContain("- Status: error");
    expect(snippet).toContain("TMDB 401 Unauthorized");
  });

  it("names a shared row as a row, not a user", () => {
    const snippet = githubIssueSnippet(failedRun(), failedResult({ slug: "popular" }), "shared");

    expect(snippet).toContain("- Row: popular");
    expect(snippet).not.toContain("- User:");
  });

  it("marks a dry-run in the run line", () => {
    const snippet = githubIssueSnippet(
      failedRun({ dry_run: true }),
      failedResult(),
    );
    expect(snippet).toContain("- Run: #12 (schedule, dry-run)");
  });

  it("substitutes a placeholder when the result carries no error message", () => {
    const snippet = githubIssueSnippet(failedRun(), failedResult({ error: null }));
    expect(snippet).toContain("(no error message)");
  });
});

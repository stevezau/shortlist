import { describe, expect, it } from "vitest";

import { GITHUB_REPO, newBugReportUrl, similarReportsUrl, writtenBugReportUrl } from "@/lib/support";

describe("newBugReportUrl", () => {
  it("targets the project's new-issue page with the bug label", () => {
    const url = new URL(newBugReportUrl({ current_version: "1.2.3" }));
    expect(`${url.origin}${url.pathname}`).toBe(`${GITHUB_REPO}/issues/new`);
    expect(url.searchParams.get("labels")).toBe("bug");
  });

  it("pre-fills a release's version so every report carries it", () => {
    const body =
      new URL(
        newBugReportUrl({ current_version: "9.9.9", git_branch: "v9.9.9" }),
      ).searchParams.get("body") ?? "";
    expect(body).toContain("Shortlist build: `9.9.9`");
  });

  it("stamps the COMMIT on a dev build, where the version would misdirect triage", () => {
    // `current_version` is the last released version, so a report from five commits past 1.4.0
    // would otherwise be triaged against 1.4.0 — the version the reporter is not running.
    const body =
      new URL(
        newBugReportUrl({
          current_version: "1.4.0",
          git_branch: "dev",
          git_sha: "2ee14f8c43954588eb720d4b0d1fab4fa50f7013",
        }),
      ).searchParams.get("body") ?? "";
    expect(body).toContain("Shortlist build: `dev 2ee14f8`");
    expect(body).not.toContain("1.4.0");
  });

  it("says 'unknown' rather than leaving the build blank", () => {
    const body =
      new URL(newBugReportUrl(undefined)).searchParams.get("body") ?? "";
    expect(body).toContain("Shortlist build: `unknown`");
  });
});

describe("writtenBugReportUrl", () => {
  const report = { title: "A row fails", what_happened: "It fails.", expected: "", error: "" };
  const body = (patch: Partial<typeof report>) =>
    new URL(writtenBugReportUrl({ ...report, ...patch }, { current_version: "1.2.3" })).searchParams.get("body") ?? "";

  it("says what happened and the build, and leaves out the parts with nothing in them", () => {
    expect(body({})).toContain("**What happened?**\n\nIt fails.");
    expect(body({})).toContain("1.2.3");
    expect(body({})).not.toMatch(/Error|expect/);
  });

  it("keeps an error with backticks inside its block", () => {
    expect(body({ error: "a ``` b" })).toContain("````\na ``` b\n````");
  });
});

describe("writtenBugReportUrl, too long for GitHub", () => {
  it("is cut to fit, its longest part first", () => {
    const report = { title: "遅い", what_happened: "遅".repeat(400), expected: "", error: "誤".repeat(800) };
    const url = writtenBugReportUrl(report, null);

    expect(url.length).toBeLessThanOrEqual(7500);
    expect(new URL(url).searchParams.get("body")).toContain("遅".repeat(400));
  });

  it("keeps a short error whole when what happened is the long part", () => {
    const report = { title: "遅い", what_happened: "遅".repeat(1200), expected: "", error: "誤".repeat(150) };
    const url = writtenBugReportUrl(report, null);

    expect(url.length).toBeLessThanOrEqual(7500);
    expect(new URL(url).searchParams.get("body")).toContain("誤".repeat(150));
  });
});

describe("similarReportsUrl", () => {
  it.each([
    ["Runs", "is:issue Runs"],
    ["A b c", "is:issue"],
    ["Runs stop when the library is empty", "is:issue (library OR empty OR Runs)"],
  ])("for %s asks for %s", (title, q) => {
    expect(new URL(similarReportsUrl(title)).searchParams.get("q")).toBe(q);
  });
});

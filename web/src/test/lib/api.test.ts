import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type Mock,
} from "vitest";

import { api, ApiError, streamRename } from "@/lib/api";
import type { EmailDraft } from "@/lib/types";

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
    ...init,
  });
}

describe("api", () => {
  let fetchMock: Mock;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns parsed JSON on success", async () => {
    const users = [{ id: 1, username: "sarah" }];
    fetchMock.mockResolvedValue(jsonResponse(users));

    await expect(api.getUsers()).resolves.toEqual(users);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/users");
    expect(init.headers).toMatchObject({ Accept: "application/json" });
  });

  it("omits the CSRF header on GET requests", async () => {
    fetchMock.mockResolvedValue(jsonResponse([]));

    await api.getUsers();

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.headers).not.toHaveProperty("x-shortlist-csrf");
  });

  it("asks the server to drop routine job kinds only when told to", async () => {
    // The param name is the whole contract: FastAPI ignores a query param it doesn't declare, so a
    // typo here silences nothing and reports no error — the header would just keep filling with the
    // 165-a-day reconciles this exists to keep out.
    // A fresh Response per call: a body can only be read once.
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse([])));

    await api.getJobs(undefined, 30, undefined, true);
    await api.getJobs(undefined, 30);

    const urls = fetchMock.mock.calls.map((call) => call[0] as string);
    expect(urls).toEqual([
      "/api/system/jobs?limit=30&exclude_routine=true",
      "/api/system/jobs?limit=30",
    ]);
  });

  it("sends the CSRF header on every mutation", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ run_id: 1 }));

    await api.startRun({});

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "x-shortlist-csrf": "1" });
  });

  it("sends PATCH bodies as JSON with the content-type and CSRF headers", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ id: 3 }));

    await api.patchUser(3, { enabled: false, prefs: { paused: true } });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/users/3");
    expect(init.method).toBe("PATCH");
    expect(init.headers).toMatchObject({
      "Content-Type": "application/json",
      "x-shortlist-csrf": "1",
    });
    expect(JSON.parse(init.body as string)).toEqual({
      enabled: false,
      prefs: { paused: true },
    });
  });

  it("wraps settings writes in a values envelope", async () => {
    fetchMock.mockResolvedValue(jsonResponse({}));

    await api.putSettings({ "row.size": 15, "row.name_template": "✨ Picks" });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({
      values: { "row.size": 15, "row.name_template": "✨ Picks" },
    });
  });

  it("sends the literal confirm string and dry_run flag on uninstall", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        filters_restored: 3,
        collections_deleted: ["✨ Picked for You (sarah)"],
        dry_run: true,
        message: "Preview only — nothing was changed.",
      }),
    );

    await api.uninstall(true);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/system/uninstall");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      confirm: "UNINSTALL",
      dry_run: true,
    });
  });

  it("normalizes FastAPI error bodies into ApiError with the detail message", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: "Plex token is invalid" }, { status: 401 }),
    );

    const error = await api.getUsers().catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(401);
    expect((error as ApiError).message).toBe("Plex token is invalid");
  });

  it("falls back to the status line for non-JSON error bodies", async () => {
    fetchMock.mockResolvedValue(
      new Response("", { status: 502, statusText: "Bad Gateway" }),
    );

    const error = await api.getRuns().catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(502);
    expect((error as ApiError).message).toContain("502");
  });

  it("normalizes network failures into a status-0 ApiError with plain-English copy", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

    const error = await api.getRuns().catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(0);
    expect((error as ApiError).message).toBe(
      "Couldn't reach the Shortlist server. Check that it is running.",
    );
  });

  it("names each bad field from FastAPI's own validation, without echoing what was sent", async () => {
    const detail = [
      { loc: ["body", "name"], msg: "String should have at most 255 characters", input: "secret-value" },
      { loc: ["body", "ids", 0], msg: "Input should be a valid integer", input: "x" },
    ];
    fetchMock.mockResolvedValue(jsonResponse({ detail }, { status: 422 }));

    await expect(api.getUsers()).rejects.toThrow(
      /^name: String should have at most 255 characters; ids: Input should be a valid integer$/,
    );
  });

  it("uploads a poster as multipart, with the CSRF header and no JSON content type", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ ok: true, mode: "upload" }));

    await api.uploadPosterImage(3, new File(["x"], "poster.png"));

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/collections/3/poster/upload");
    expect(init.body).toBeInstanceOf(FormData);
    expect(init.headers).toMatchObject({ "x-shortlist-csrf": "1" });
    expect(init.headers).not.toHaveProperty("Content-Type");
  });

  it("says the server is unreachable when a poster preview gets no answer", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(api.previewPoster(3, {} as never)).rejects.toThrow("Couldn't reach the Shortlist server.");
  });

  it("asks for the support bundle as plain text", async () => {
    fetchMock.mockResolvedValue(new Response("report"));

    await expect(api.getSupportBundle()).resolves.toBe("report");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.headers).toMatchObject({ Accept: "text/plain" });
  });

  it("gives the server's reason when it refuses a rename", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: "Another row already has that name." }, { status: 422 }),
    );

    const error = await streamRename(7, { name_template: "New", old_template: "Old" }, () => {}).catch(
      (caught: unknown) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe("Another row already has that name.");
  });

  it("says the server is unreachable when a rename gets no answer", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

    const error = await streamRename(7, { name_template: "New", old_template: "Old" }, () => {}).catch(
      (caught: unknown) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe("Couldn't reach the Shortlist server. Check that it is running.");
  });

  it("says the rename may still be running when the connection drops part-way", async () => {
    const chunk = new TextEncoder().encode('data: {"user":"sam"}\n\n');
    const read = vi
      .fn()
      .mockResolvedValueOnce({ done: false, value: chunk })
      .mockRejectedValueOnce(new TypeError("network error"));
    fetchMock.mockResolvedValue({ ok: true, status: 200, body: { getReader: () => ({ read }) } });
    const onEvent = vi.fn();

    await expect(streamRename(7, { name_template: "New", old_template: "Old" }, onEvent)).rejects.toThrow(
      /may still be running/,
    );
    expect(onEvent).toHaveBeenCalledWith({ user: "sam" });
  });

  it("posts run requests with the selected users", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ run_id: 9 }));

    await expect(
      api.startRun({ user_ids: [4], dry_run: true }),
    ).resolves.toEqual({ run_id: 9 });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/runs");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      user_ids: [4],
      dry_run: true,
    });
  });
});

describe("api — a reverse proxy's own error page", () => {
  let fetchMock: Mock;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const APACHE_502 = `<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN">
<html><head><title>502 Proxy Error</title></head><body><h1>Proxy Error</h1>
<p>The proxy server received an invalid response from an upstream server.</p>
<hr><address>Apache/2.4.66 (Ubuntu) Server at shortlist.example.com Port 443</address>
</body></html>`;

  it("never shows the proxy's HTML, which carries the server's hostname", async () => {
    // Seen for real: a 502 during a container restart rendered the Apache banner — including the
    // hostname — into the diagnostics panel. Someone screenshotting that into a public issue
    // publishes their hostname, which is the thing the whole report is careful about.
    fetchMock.mockResolvedValue(
      new Response(APACHE_502, {
        status: 502,
        headers: { "Content-Type": "text/html" },
      }),
    );

    // One call: a Response body can be read once.
    const error = await api.getUsers().catch((caught: unknown) => caught);

    expect((error as ApiError).message).toBe(
      "Shortlist didn't answer (it may be restarting, or the request timed out). Try again in a moment.",
    );
    expect((error as ApiError).message).not.toContain("Apache");
    expect((error as ApiError).message).not.toContain("shortlist.example.com");
  });

  it("says what the person can do about it, not the status code alone", async () => {
    fetchMock.mockResolvedValue(
      new Response("<html><body>504</body></html>", {
        status: 504,
        headers: { "Content-Type": "text/html" },
      }),
    );

    await expect(api.getUsers()).rejects.toThrow(/try again/i);
  });

  it("still surfaces a real JSON detail from our own API", async () => {
    // The HTML guard must not swallow the messages that ARE ours.
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ detail: "Support mode is off." }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(api.getUsers()).rejects.toThrow("Support mode is off.");
  });

  it("asks for an email preview without putting the owner's words in the address", async () => {
    fetchMock.mockResolvedValue(jsonResponse({}));

    const draft = {
      count: 5,
      ready_count: 2,
      request_in: "plex" as const,
      media: "both" as const,
      subject: "New films",
      heading: "",
      inbox_line: "{titles}",
      note: "Hello",
      intro: "",
      closing: "",
      style: "dark" as const,
      button_color: "",
      image_position: "full" as const,
      request_button_color: "",
      imdb_links: true,
      ready_text: "",
      standard_words: true,
      kind_labels: false,
      descriptions: false,
      one_of_each: true,
      reasons: false,
      genres: false,
      ready_heading: "Tonight",
      ready_button: "Play it",
      ask_heading: "Ask for",
      ask_button: "Want it",
      image_url: "",
      from_name: "Films",
      public_url: "https://shortlist.example.com",
      template_mode: "own" as const,
      template: "<p>{{ headline }}</p>",
    };
    await api.getEmailPreview(3, draft);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect([url, init.method]).toEqual(["/api/email/preview", "POST"]);
    expect(JSON.parse(init.body as string)).toEqual({ user_id: 3, ...draft });
  });

  it("sends a test of the draft and asks for a change to a template", async () => {
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse({})));
    await api.sendEmailDraft(3, { template_mode: "own", template: "<p>Hi</p>" } as EmailDraft);
    await api.askEmailTemplate({ template: "<p>Hi</p>", change: "Blue headings" });

    const sent = (fetchMock.mock.calls as [string, RequestInit][]).map(([url, init]) => [
      init.method,
      url,
      JSON.parse(init.body as string) as unknown,
    ]);
    expect(sent).toEqual([
      ["POST", "/api/email/test", { user_id: 3, template_mode: "own", template: "<p>Hi</p>" }],
      ["POST", "/api/email/template/ask", { template: "<p>Hi</p>", change: "Blue headings" }],
    ]);
  });
});

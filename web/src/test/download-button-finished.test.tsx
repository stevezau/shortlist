import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { DownloadButton } from "@/components/download-button";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("goes back to its own label once the file is saved", async () => {
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:fake"), revokeObjectURL: vi.fn() });
  let release: (response: Response) => void = () => {};
  vi.stubGlobal("fetch", vi.fn().mockReturnValue(new Promise<Response>((resolve) => { release = resolve; })));
  render(
    <DownloadButton url="/api/system/logs/download" filename="logs.zip">
      Download .zip
    </DownloadButton>,
  );
  await userEvent.click(screen.getByRole("button"));
  expect(await screen.findByRole("button", { name: /Preparing/ })).toBeInTheDocument();

  // A string body, not a Blob: CI's Node rejects a Blob as a Response body.
  release(new Response("PK", { headers: { "content-type": "application/zip" } }));

  expect(await screen.findByRole("button", { name: "Download .zip" })).toBeEnabled();
});

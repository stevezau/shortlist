import { describe, expect, it } from "vitest";

import main from "@/main.tsx?raw";

import { FONT_PACKAGES, fontLicenses } from "../../font-licenses";
import config from "../../vite.config.ts?raw";

describe("the licence notices the image ships", () => {
  it("writes the bundled libraries' licences beside the app", () => {
    expect(config).toContain('license: { fileName: "third-party-licenses.md" }');
  });

  it("covers every font the app bundles, which the library list never sees", () => {
    const bundled = [...main.matchAll(/import "(@fontsource[^/"]*\/[^/"]+)/g)].map((match) => match[1]);

    expect(new Set(bundled)).toEqual(new Set(FONT_PACKAGES));
  });

  it("emits one file for each font's licence", () => {
    const emitted: { fileName: string; source: string }[] = [];

    fontLicenses((name) => `licence of ${name}`).generateBundle.call({
      emitFile: (file) => emitted.push(file),
    });

    expect(emitted).toMatchObject([
      { fileName: "font-licenses/source-sans-3.txt", source: "licence of @fontsource-variable/source-sans-3" },
      { fileName: "font-licenses/jetbrains-mono.txt", source: "licence of @fontsource/jetbrains-mono" },
    ]);
  });
});

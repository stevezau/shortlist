import { describe, expect, it } from "vitest";
import {
  COMMON_LANGUAGES,
  DISPLAY_LANGUAGES,
  displayLanguageLabel,
  asLanguageMode,
  languageName,
  otherLanguageBar,
} from "@/lib/requests/request-language";

describe("asLanguageMode", () => {
  it("keeps a known mode", () => {
    expect(asLanguageMode("prefer")).toBe("prefer");
    expect(asLanguageMode("only")).toBe("only");
  });

  it("falls back to any for unknown or non-string values", () => {
    expect(asLanguageMode("everything")).toBe("any");
    expect(asLanguageMode(null)).toBe("any");
    expect(asLanguageMode(undefined)).toBe("any");
    expect(asLanguageMode(3)).toBe("any");
  });
});

describe("otherLanguageBar", () => {
  it("uses the typed value as is", () => {
    expect(otherLanguageBar(6, 8.2)).toBe(8.2);
    expect(otherLanguageBar(6, 0)).toBe(0);
  });

  it("sits 1.5 above the minimum rating when nothing is typed", () => {
    expect(otherLanguageBar(6, null)).toBe(7.5);
  });

  it("rounds away binary floating point noise", () => {
    expect(otherLanguageBar(6.1, null)).toBe(7.6);
  });

  // The engine's tests pin the same numbers, so the preview and the bar it applies cannot drift apart.
  it("rounds a half-way bar up", () => {
    expect(otherLanguageBar(7.15, null)).toBe(8.7);
    expect(otherLanguageBar(7.25, null)).toBe(8.8);
  });

  it("never previews a bar above 10", () => {
    expect(otherLanguageBar(8.6, null)).toBe(10);
    expect(otherLanguageBar(9.5, null)).toBe(10);
    expect(otherLanguageBar(10, null)).toBe(10);
  });
});

describe("languageName", () => {
  it("names a known code", () => {
    expect(languageName("ko").toLowerCase()).toContain("korean");
  });

  it("ignores case and surrounding whitespace", () => {
    expect(languageName("  JA ").toLowerCase()).toContain("japanese");
  });

  it("returns an empty string for blank input", () => {
    expect(languageName("")).toBe("");
    expect(languageName("xx")).toBe("No spoken language");
    expect(languageName("   ")).toBe("");
  });

  it("falls back to the uppercased code for something the browser cannot name", () => {
    expect(languageName("!!")).toBe("!!");
    expect(languageName("zzzz9")).toBe("ZZZZ9");
    // Well-formed, but no language: the browser accepts the code and has no name for it.
    expect(languageName("qq")).toBe("QQ");
  });
});

describe("COMMON_LANGUAGES", () => {
  it("has no duplicates and only lowercase two-letter codes", () => {
    expect(new Set(COMMON_LANGUAGES).size).toBe(COMMON_LANGUAGES.length);
    for (const code of COMMON_LANGUAGES) expect(code).toMatch(/^[a-z]{2}$/);
  });
});

describe("displayLanguageLabel", () => {
  it("names the region only where the list has several of a language", () => {
    expect(displayLanguageLabel("de-DE")).toBe("German");
    expect(displayLanguageLabel("fr-CA")).toBe("French (Canada)");
    expect(displayLanguageLabel("fr-FR")).toBe("French (France)");
  });

  it("falls back to the code for one it cannot name", () => {
    expect(displayLanguageLabel("qx-QX")).toBe("qx");
  });

  it("lists English first and the rest by label", () => {
    expect(DISPLAY_LANGUAGES[0]).toBe("en-US");
    const rest = DISPLAY_LANGUAGES.slice(1).map(displayLanguageLabel);
    expect(rest).toEqual([...rest].sort((a, b) => a.localeCompare(b, "en")));
  });
});

import { settingString } from "@/lib/format";
import type { Settings } from "@/lib/types";

/** Mirrors `ROW_LANGUAGES` in `shortlist/engine/themes/season_names.py`; a test keeps the codes in step. */
export const ROW_LANGUAGES = [
  { code: "en", label: "English" },
  { code: "da", label: "Dansk" },
  { code: "de", label: "Deutsch" },
  { code: "es", label: "Español" },
  { code: "fr", label: "Français" },
  { code: "it", label: "Italiano" },
  { code: "nl", label: "Nederlands" },
  { code: "no", label: "Norsk" },
  { code: "pl", label: "Polski" },
  { code: "pt-BR", label: "Português (Brasil)" },
  { code: "sv", label: "Svenska" },
] as const;

export const DEFAULT_ROW_LANGUAGE = "en";

/** The language `row.language` names rows in. */
export function rowLanguage(settings: Settings | undefined): string {
  return settingString(settings ?? {}, "row.language", DEFAULT_ROW_LANGUAGE);
}

export function rowLanguageLabel(code: string): string {
  return ROW_LANGUAGES.find((language) => language.code === code)?.label ?? code;
}

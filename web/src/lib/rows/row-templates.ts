import { AI_KIND_META, KIND_META, ROW_KINDS, type RowKind } from "@/lib/rows/row-kind-meta";
import {
  GENERATED_AGENT_TEMPLATES,
  GENERATED_AI_TEMPLATES,
  GENERATED_FINISHED_TEMPLATES,
  GENERATED_ROW_NAMES,
  GENERATED_WATCHED_AT_HOME_NAME,
  GENERATED_ROW_TEMPLATES,
} from "@/lib/rows/row-templates.generated";
import type { CollectionInput } from "@/lib/types";

/** A template's kind: a row kind, or "ai" (#138), "agent", "finished" or "trailers" (#291), which the kind picker never offers. */
type TemplateKind = RowKind | "ai" | "agent" | "finished" | "trailers";

export interface RowTemplate {
  id: string;
  kind: TemplateKind;
  emoji: string;
  title: string;
  summary: string;
  blurb: string;
  /** The settings this template changes, in plain English. */
  highlights: string[];
  /** A partial starting point; every omitted field keeps `blankInput()`'s default. */
  values: Partial<CollectionInput>;
}

/** The gallery's headings for the row kinds, in the kind picker's order, each with the kind's description. */
export const ROW_TEMPLATE_GROUPS: {
  kind: RowKind;
  heading: string;
  description: string;
}[] = ROW_KINDS.map((kind) => ({
  kind,
  heading: KIND_META[kind].title,
  description: KIND_META[kind].description,
}));

/** The AI group's heading, in the same shape as the row kinds'. */
export const AI_TEMPLATE_GROUP: {
  kind: "ai";
  heading: string;
  description: string;
} = {
  kind: "ai",
  heading: AI_KIND_META.title,
  description: AI_KIND_META.description,
};

/** The "Because you just finished" tile (#291), shown beside the AI row's. */
export const FINISHED_TEMPLATE_GROUP: {
  kind: "finished";
  heading: string;
  description: string;
} = {
  kind: "finished",
  heading: "Because you just finished",
  description: "What to watch after the last thing they finished: the rest of its series, then titles like it. Changes within minutes.",
};

/** The trailer row's tile (#291). Its row is of the "picked" kind, but nobody looking for it would open that tile. */
export const TRAILERS_TEMPLATE_GROUP: {
  kind: "trailers";
  heading: string;
  description: string;
} = {
  kind: "trailers",
  heading: "Titles to ask for",
  description: "Films and shows your server doesn’t have, as short clips. People ask for one by adding it to their Watchlist.",
};

/** Ready-made ordinary rows generated from the backend's authoritative catalog. */
export const ROW_TEMPLATES: RowTemplate[] = GENERATED_ROW_TEMPLATES.map((template) =>
  template.values.trailer_row ? { ...template, kind: "trailers" } : template,
);

/** AI row starting points generated from the same backend catalog. */
export const AI_TEMPLATES: RowTemplate[] = GENERATED_AI_TEMPLATES;

export const AGENT_TEMPLATES: RowTemplate[] = GENERATED_AGENT_TEMPLATES;

export const FINISHED_TEMPLATES: RowTemplate[] = GENERATED_FINISHED_TEMPLATES;

/** Every template, ordinary rows first, then AI. */
export const ALL_TEMPLATES: RowTemplate[] = [
  ...ROW_TEMPLATES,
  ...AI_TEMPLATES,
  ...AGENT_TEMPLATES,
  ...FINISHED_TEMPLATES,
];

export function findRowTemplate(id: string): RowTemplate | undefined {
  return ALL_TEMPLATES.find((template) => template.id === id);
}

/** The request a new AI agent row starts with. */
export const AGENT_STARTER_PROMPT = findRowTemplate("ai-agent")!.values.agent_prompt!;

/** The name an AI row takes from its list: `agent` is the row whose AI makes new lists on a schedule. */
export function aiRowNameTemplate(agent: boolean): string {
  return findRowTemplate(agent ? "ai-agent" : "describe-a-row")!.values.name!;
}

/** The template with the row's name in the language Settings names rows in. Its own words stay English. */
export function inLanguage(template: RowTemplate, language: string): RowTemplate {
  const name = GENERATED_ROW_NAMES[language]?.[template.id];
  return name === undefined ? template : { ...template, values: { ...template.values, name } };
}

/** "Choose your rows" names a household's popular row for the people who live there. */
export function watchedAtHomeName(language: string): string {
  return GENERATED_ROW_NAMES[language]?.["watched-at-home"] ?? GENERATED_WATCHED_AT_HOME_NAME;
}

/** Names a highlight may start with that keep their capital mid-sentence: the apps, and every season
 *  the engine ships (`shortlist/engine/themes/seasons.py`), matched on the first word. */
const PROPER_NOUNS = new Set([
  "Overseerr",
  "Radarr",
  "Sonarr",
  "Plex",
  "TMDB",
  "Trakt",
  "TV",
  "Halloween",
  "Christmas",
  "Valentine's",
]);

/**
 * The highlights as they read joined into one sentence: each starts lowercase, unless its first
 * word is a proper noun or an acronym (a run of two or more capitals).
 */
export function sentenceCaseHighlights(highlights: string[]): string[] {
  return highlights.map((highlight) => {
    const firstWord = highlight.split(/[\s/,.-]/, 1)[0] ?? "";
    const keepsCapital =
      PROPER_NOUNS.has(firstWord) || /^[A-Z]{2,}/.test(firstWord);
    return keepsCapital
      ? highlight
      : highlight.charAt(0).toLowerCase() + highlight.slice(1);
  });
}

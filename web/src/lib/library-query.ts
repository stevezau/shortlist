import { type FilterKey, RATINGS } from "@/lib/library-filters";
import type { LibraryFilterOptions, LibraryFilters } from "@/lib/types";

/** Reads filters out of what is typed in the Library search box. A wrong filter hides titles, so anything unsure stays as words. */

type Kind = "movie" | "show";
/** `media` is films or shows, which the address keeps beside the filters. */
type Found = Partial<Record<FilterKey | "media", string>>;
type Options = Pick<LibraryFilterOptions, "genres" | "age_ratings" | "countries">;

const FILLER = new Set(
  "with a an the and that are is some good best great please find any film films movie movies show shows tv series title titles in my library on imdb".split(
    " ",
  ),
);

// A word ends at anything but a letter, digit, apostrophe or hyphen, so "Se7en" and "mid-90s" are never cut.
const START = String.raw`(?<![\p{L}\p{N}'’+-])`;
const END = String.raw`(?![\p{L}\p{N}+-]|\.\d)`;
/** Joining words that go with the part they introduce. */
const LEAD = String.raw`(?:(?:with|and|that is|that are)\s+)?(?:an?\s+)?`;

const pattern = (source: string) => new RegExp(START + source + END, "giu");

const NUMBER = String.raw`(10|\d(?:\.\d)?)`;
const SCORE = String.raw`(?:rated|rating|imdb|score)`;
const MORE = String.raw`(?:above|over|at least|more than)`;
const ON_IMDB = String.raw`(?:\s+on\s+imdb)`;
const RATING_PATTERNS = [
  pattern(String.raw`${LEAD}(?:${SCORE}\s+)+(?:of\s+${MORE}|${MORE}|of)\s+${NUMBER}\+?${ON_IMDB}?`),
  pattern(String.raw`${LEAD}${MORE}\s+${NUMBER}${ON_IMDB}`),
];
/** "7+" and "7 or higher", which need no other word. */
const PLUS = pattern(String.raw`${LEAD}((?:${SCORE}\s+)*)${NUMBER}(?:\+|\s+or\s+higher)(${ON_IMDB}?)`);

const YEAR = String.raw`(18[89]\d|19\d\d|20\d\d)`;
type Years = { from?: number; to?: number } | null;
/** "on" before "a", "the" or "imdb" starts something else. */
const ONWARDS = String.raw`(?:on(?:wards?)?(?!\s+(?:a|an|the|imdb)\b)|or\s+(?:later|newer))`;
const EARLIER = String.raw`(?:or\s+(?:earlier|older))`;
const OPEN_END = String.raw`(?:\s+(?:(${ONWARDS})|(${EARLIER})))?`;
/** The years `from` to `to`, unless what follows leaves one end open. */
const yearsOf = (from: number, to: number, match: RegExpExecArray): Years =>
  match[2] ? { from } : match[3] ? { to } : { from, to };
const YEAR_PATTERNS: [RegExp, (match: RegExpExecArray) => Years][] = [
  [
    pattern(String.raw`${LEAD}(?:between\s+${YEAR}\s+and|from\s+${YEAR}\s+to)\s+${YEAR}`),
    (m) => {
      const from = Number(m[1] ?? m[2]);
      const to = Number(m[3]);
      return from <= to ? { from, to } : null;
    },
  ],
  [pattern(String.raw`${LEAD}after\s+${YEAR}`), (m) => ({ from: Number(m[1]) + 1 })],
  [pattern(String.raw`${LEAD}since\s+${YEAR}(?!\s+to\s+\d)(?:\s+${ONWARDS})?`), (m) => ({ from: Number(m[1]) })],
  [
    pattern(String.raw`${LEAD}(?:from|in)\s+${YEAR}(?!\s+to\s+\d)${OPEN_END}`),
    (m) => yearsOf(Number(m[1]), Number(m[1]), m),
  ],
  [pattern(String.raw`${LEAD}before\s+${YEAR}`), (m) => ({ to: Number(m[1]) - 1 })],
  [
    pattern(String.raw`${LEAD}(?:(?:from|in)\s+)?(?:the\s+)?['’]?(19\d0|20\d0|\d0)['’]?s${OPEN_END}`),
    (m) => {
      const typed = Number(m[1]);
      const from = typed >= 100 ? typed : typed >= 30 ? 1900 + typed : 2000 + typed;
      return yearsOf(from, from + 9, m);
    },
  ],
];
/** Before a year or decade, these rule it out or make it about something else: "not from the 90s", "in his 40s". */
const NOT_A_RELEASE = /\b(?:set|about|early|late|mid|after|before|since|to|of|not|no|his|her|their|my|your|our)$/iu;

interface Part {
  start: number;
  end: number;
}

function matches(text: string, regex: RegExp): RegExpExecArray[] {
  return [...text.matchAll(regex)] as RegExpExecArray[];
}

const span = (match: RegExpExecArray): Part => ({ start: match.index, end: match.index + match[0].length });

/** The text with each part cut out. */
function without(text: string, parts: Part[]): string {
  let out = text;
  for (const { start, end } of [...parts].sort((a, b) => b.start - a.start)) {
    out = `${out.slice(0, start)} ${out.slice(end)}`;
  }
  return out;
}

const onlyFiller = (text: string) =>
  (text.toLowerCase().replace(/\bshow me\b/g, " ").match(/[^\s,.;:!?]+/g) ?? []).every((word) => FILLER.has(word));

function readRating(text: string): { value: string; part: Part; bareAtStart: boolean } | null {
  const found = RATING_PATTERNS.flatMap((regex) =>
    matches(text, regex).map((match) => ({ number: Number(match[1]), part: span(match), bareAtStart: false })),
  );
  for (const match of matches(text, PLUS)) {
    const part = span(match);
    const before = text.slice(0, part.start);
    const after = text.slice(part.end);
    // "ages 7+" and "7+ seasons" are not scores.
    if (/\bage[sd]?\s*$/iu.test(before) || /^\s*(?:hours|minutes|seasons|episodes|years)\b/iu.test(after)) continue;
    if (found.some((other) => part.start < other.part.end && other.part.start < part.end)) continue;
    found.push({ number: Number(match[2]), part, bareAtStart: part.start === 0 && !match[1] && !match[3] });
  }
  const [only, second] = found.filter(({ part }) => !/\b(?:not|no)\s*$/iu.test(text.slice(0, part.start)));
  if (!only || second || only.number > 10) return null;
  // The nearest choice at or below. Under the lowest one there is none.
  const value = RATINGS.filter((choice) => Number(choice) <= only.number).at(-1);
  return value ? { value, part: only.part, bareAtStart: only.bareAtStart } : null;
}

function readYears(text: string): { from?: number; to?: number; parts: Part[] } {
  const out: { from?: number; to?: number; parts: Part[] } = { parts: [] };
  const found: { years: NonNullable<Years>; part: Part }[] = [];
  for (const [regex, read] of YEAR_PATTERNS) {
    for (const match of matches(text, regex)) {
      const part = span(match);
      const before = text.slice(0, part.start).replace(/(?:\s+(?:in|from|the))*\s*$/iu, "");
      if (NOT_A_RELEASE.test(before)) continue;
      if (found.some((other) => part.start < other.part.end && other.part.start < part.end)) continue;
      const years = read(match);
      if (years) found.push({ years, part });
    }
  }
  // Two starts or two ends, such as "80s and 90s", cannot both be shown.
  for (const key of ["from", "to"] as const) {
    if (found.filter(({ years }) => years[key] !== undefined).length > 1) return { parts: [] };
  }
  for (const { years, part } of found) {
    Object.assign(out, years);
    out.parts.push(part);
  }
  return out;
}

/** Other names for a genre, and the names a server may list it under, best first. */
const ALIASES: [string[], string[]][] = [
  [
    ["sci-fi", "scifi", "sci fi", "science fiction"],
    ["Science Fiction", "Sci-Fi & Fantasy", "Sci-Fi"],
  ],
  [["docs", "documentaries"], ["Documentary"]],
  [
    ["kids", "children", "children's", "family"],
    ["Family", "Children", "Kids"],
  ],
  [["animated", "cartoons"], ["Animation"]],
  [["romantic"], ["Romance"]],
];

/** Other ways to say a country, and the names a server may list it under. */
const COUNTRY_ALIASES: [string[], string[]][] = [
  [["american", "usa", "united states"], ["United States of America", "United States"]],
  [["australian"], ["Australia"]],
  [["brazilian"], ["Brazil"]],
  [["british", "uk"], ["United Kingdom"]],
  [["canadian"], ["Canada"]],
  [["chinese"], ["China"]],
  [["danish"], ["Denmark"]],
  [["french"], ["France"]],
  [["german"], ["Germany"]],
  [["indian"], ["India"]],
  [["iran", "iranian"], ["Iran", "Islamic Republic of Iran"]],
  [["irish"], ["Ireland"]],
  [["italian"], ["Italy"]],
  [["japanese"], ["Japan"]],
  [["korea", "korean", "south korea", "south korean"], ["South Korea", "Republic of Korea"]],
  [["mexican"], ["Mexico"]],
  [["norwegian"], ["Norway"]],
  [["polish"], ["Poland"]],
  [["russia", "russian"], ["Russia", "Russian Federation"]],
  [["spanish"], ["Spain"]],
  [["swedish"], ["Sweden"]],
  [["taiwan", "taiwanese"], ["Taiwan", "Taiwan, Province of China"]],
  [["thai"], ["Thailand"]],
  [["turkish"], ["Turkey", "Türkiye"]],
  [["vietnam", "vietnamese"], ["Vietnam", "Viet Nam"]],
];

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");

/** Every way of typing a choice, mapped to the choice. */
function genreNames(genres: string[]): Map<string, string> {
  const names = new Map<string, string>();
  for (const [typed, listed] of ALIASES) {
    const genre = listed.find((name) => genres.includes(name));
    if (genre) for (const name of typed) names.set(name, genre);
  }
  for (const genre of genres) {
    const name = genre.toLowerCase();
    for (const typed of [name, name.endsWith("y") ? `${name.slice(0, -1)}ies` : `${name}s`]) {
      if (!names.has(typed)) names.set(typed, genre);
    }
  }
  return names;
}

function countryNames(countries: string[]): Map<string, string> {
  const names = new Map(countries.map((country) => [country.toLowerCase(), country]));
  for (const [typed, listed] of COUNTRY_ALIASES) {
    const country = listed.find((name) => countries.includes(name));
    if (country) for (const name of typed) names.set(name, country);
  }
  return names;
}

/** The choices named in the text, longest name first so "science fiction" is one genre. */
function named(text: string, names: Map<string, string>, around: (name: string) => string) {
  const values = new Set<string>();
  const parts: Part[] = [];
  let rest = text;
  for (const [typed, value] of [...names].sort(([a], [b]) => b.length - a.length)) {
    for (const match of matches(rest, pattern(around(typed)))) {
      const part = span(match);
      values.add(value);
      parts.push(part);
      // Blanked, not cut, so the places of later finds still hold.
      rest = rest.slice(0, part.start) + " ".repeat(match[0].length) + rest.slice(part.end);
    }
  }
  return { values: [...values], parts, rest };
}

function ageAround(rating: string): string {
  const code = escape(rating);
  // "M", "R" and "15" are titles or numbers unless "rated" is said with them.
  if (rating.length === 1 || /^\d+$/.test(rating)) return `(?:rated\\s+${code}|${code}[\\s-]rated)`;
  return `(?:rated\\s+)?${code}(?:[\\s-]rated)?`;
}

/** Genre, age rating and country, only when they and filler are all there is. */
function readChoices(text: string, options: Options): Found {
  const ages = new Map(options.age_ratings.map((rating) => [rating.toLowerCase(), rating]));
  const age = named(text, ages, ageAround);
  const genre = named(age.rest, genreNames(options.genres), escape);
  const country = named(genre.rest, countryNames(options.countries), (name) => `(?:(?:from|in)\\s+)?${escape(name)}`);
  if (!onlyFiller(country.rest)) return {};
  if ([age, genre, country].some((kind) => kind.values.length > 1)) return {};
  const out: Found = {};
  if (genre.values[0]) out.genre = genre.values[0];
  if (age.values[0]) out.age = age.values[0];
  if (country.values[0]) out.country = country.values[0];
  return out;
}

/** Films or shows, when just one of the two is named. */
function readKind(text: string): Kind | undefined {
  const rest = text.replace(/\bshow me\b/giu, " ");
  const films = matches(rest, pattern("(?:movies?|films?)")).length > 0;
  const shows = matches(rest, pattern("(?:shows?|series|tv)")).length > 0;
  if (films === shows) return undefined;
  return films ? "movie" : "show";
}

/** A search as one request in plain words, filters included. */
export function describeSearch(words: string, filters: LibraryFilters, media: Kind | null): string {
  const { year_from: from, year_to: to, min_rating: rating, genre, country, age_rating: age } = filters;
  let years = "";
  if (from !== undefined && to !== undefined) years = from === to ? `released in ${from}` : `released ${from} to ${to}`;
  else if (from !== undefined) years = `released ${from} or later`;
  else if (to !== undefined) years = `released ${to} or earlier`;
  return [
    words,
    years,
    rating !== undefined && `rated ${rating} or higher on IMDb`,
    genre,
    country && `from ${country}`,
    age && `age rating ${age}`,
    media && (media === "movie" ? "films only" : "shows only"),
  ]
    .filter(Boolean)
    .join(", ");
}

/** The filters in what was typed, named as the address has them, and the words left to search for. */
export function readQuery(text: string, options: Options): { words: string; filters: Found } {
  const filters: Found = {};
  const rating = readRating(text);
  const years = readYears(text);
  const parts = [...years.parts];
  if (years.from !== undefined) filters.from = String(years.from);
  if (years.to !== undefined) filters.to = String(years.to);
  // "7+ Up" may be a title: a bare "7+" up front counts only when nothing but filters and filler follows.
  if (rating) {
    const rest = without(text, [...parts, rating.part]);
    if (!rating.bareAtStart || onlyFiller(rest) || Object.keys(readChoices(rest, options)).length > 0) {
      filters.rating = rating.value;
      parts.push(rating.part);
    }
  }
  const rest = without(text, parts);
  const choices = readChoices(rest, options);
  Object.assign(filters, choices);
  const kind = readKind(text);
  // Beside real words and no other filter, "shows about chefs" is left alone.
  if (kind && Object.keys(filters).length > 0) filters.media = kind;
  if (Object.keys(filters).length === 0) return { words: text.trim(), filters };
  if (Object.keys(choices).length > 0 || onlyFiller(rest)) return { words: "", filters };
  const words = rest
    .replace(/\s+/g, " ")
    .replace(/ ([,.;:!?])/g, "$1")
    .replace(/^[\s,.;:]+|(?:[\s,.;:]+(?:and|with)?)+$/giu, "");
  return { words, filters };
}

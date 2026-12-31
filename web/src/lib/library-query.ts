import { MAX_RUNTIME_MINUTES } from "@/lib/constants";
import { type FilterKey, RATINGS } from "@/lib/library-filters";
import type { LibraryFilterOptions, LibraryFilters } from "@/lib/types";

/** Reads filters out of what is typed in the Library search box. A wrong filter hides titles, so anything unsure stays as words. */

type Kind = "movie" | "show";
/** `media` is films or shows, which the address keeps beside the filters. */
type Found = Partial<Record<FilterKey | "media", string>>;
type Options = Pick<LibraryFilterOptions, "genres" | "age_ratings" | "countries">;

const FILLER = new Set(
  "with a an the and that are is some good best great please find any film films movie movies show shows tv series title titles releases in my library on imdb new to watch something anything".split(
    " ",
  ),
);

// A word ends at anything but a letter, digit, apostrophe or hyphen, so "Se7en" and "mid-90s" are never cut.
const START = String.raw`(?<![\p{L}\p{N}'’+-])`;
const END = String.raw`(?![\p{L}\p{N}+-]|\.\d)`;
/** Joining words that go with the part they introduce. */
const LEAD = String.raw`(?:(?:with|and|that is|that are)\s+)?(?:an?\s+)?`;

const pattern = (source: string) => new RegExp(START + source + END, "giu");

const NUMBER = String.raw`(10|\d(?:\.\d)?)(?:\s*\/\s*10|\s+out\s+of\s+10)?`;
const SCORE = String.raw`(?:rated|rating|imdb|score)`;
const MORE = String.raw`(?:above|over|at least|(?:more|higher|better|greater) than)`;
/** "rating" said after the number, or between it and "above". */
const A_SCORE = String.raw`(?:imdb\s+)?(?:rating|score)`;
const OR_MORE = String.raw`(?:\s+or\s+(?:higher|above|better))`;
const ON_IMDB = String.raw`(?:\s+on\s+imdb)`;
const RATING_PATTERNS = [
  pattern(String.raw`${LEAD}(?:${SCORE}\s+)+(?:of\s+${MORE}|${MORE}|of)\s+${NUMBER}\+?(?!\s+or\s+(?:lower|less|below|under)\b)${OR_MORE}?${ON_IMDB}?`),
  pattern(String.raw`${LEAD}${MORE}\s+(?:an?\s+)?${A_SCORE}\s+(?:of\s+)?${NUMBER}\+?${ON_IMDB}?`),
  pattern(String.raw`${LEAD}${MORE}\s+(?:an?\s+)?${NUMBER}\+?\s+${A_SCORE}${ON_IMDB}?`),
  pattern(String.raw`${LEAD}${MORE}\s+${NUMBER}${ON_IMDB}`),
];
/** "7+" and "7 or higher", which need no other word. */
const PLUS = pattern(
  String.raw`${LEAD}((?:${SCORE}\s+)*)${NUMBER}(?:\+|${OR_MORE})((?:${ON_IMDB}|\s+${A_SCORE})?)`,
);

/** Praise with no number, read as this score or higher. */
const HIGHLY_RATED = "7";
const RATED_HIGHLY = pattern(String.raw`${LEAD}(?:high|highly|highest|top|well|best)[\s-]+rated${ON_IMDB}?`);
/** These can also be part of a story, so they count only when all the rest is filters. */
const PRAISED = pattern(
  String.raw`${LEAD}(?:(?:critically\s+)?acclaimed|(?:good|great|excellent|high|strong)\s+(?:reviews?|ratings?|scores?))`,
);

const YEAR = String.raw`(18[89]\d|19\d\d|20\d\d)`;
type Years = { from?: number; to?: number } | null;
/** "on" before "a", "the" or "imdb" starts something else. */
const ONWARDS = String.raw`(?:on(?:wards?)?(?!\s+(?:a|an|the|imdb)\b)|or\s+(?:later|newer))`;
const EARLIER = String.raw`(?:or\s+(?:earlier|older))`;
const OPEN_END = String.raw`(?:\s+(?:(${ONWARDS})|(${EARLIER})))?`;
/** The years `from` to `to`, unless what follows leaves one end open. */
const yearsOf = (from: number, to: number, match: RegExpExecArray): Years =>
  match[2] ? { from } : match[3] ? { to } : { from, to };
const range = (from: number, to: number): Years => (from <= to ? { from, to } : null);
const OUT = String.raw`${LEAD}(?:(?:released|made|out)\s+)?`;
/** "2024-2026", with a hyphen or the longer dash, and no word before it that says it is about when a title came out. */
const BARE_RANGE = pattern(String.raw`${YEAR}\s*[-\u2013]\s*${YEAR}`);
const YEAR_PATTERNS: [RegExp, (match: RegExpExecArray, thisYear: number) => Years][] = [
  [
    pattern(String.raw`${OUT}(?:between\s+${YEAR}\s+and|(?:from|in|within)\s+${YEAR}\s+to)\s+${YEAR}`),
    (m) => range(Number(m[1] ?? m[2]), Number(m[3])),
  ],
  [
    pattern(String.raw`${OUT}(?:between|from|in|within)\s+${YEAR}\s*[-\u2013]\s*${YEAR}`),
    (m) => range(Number(m[1]), Number(m[2])),
  ],
  [BARE_RANGE, (m) => range(Number(m[1]), Number(m[2]))],
  [
    pattern(String.raw`${LEAD}(?:from|released|made|out)\s+(this|last)\s+year(?!['’])`),
    (m, thisYear) => {
      const year = m[1]?.toLowerCase() === "this" ? thisYear : thisYear - 1;
      return { from: year, to: year };
    },
  ],
  // "in the last year of his life" is a story.
  [
    pattern(String.raw`${OUT}(?:from|in|within|over)\s+(?:the\s+)?(?:last|past)\s+(?:(\d{1,2})\s+)?years?(?!\s+of\b)`),
    (m, thisYear) => ({ from: thisYear - Number(m[1] ?? 1) }),
  ],
  [pattern(String.raw`${OUT}after\s+${YEAR}`), (m) => ({ from: Number(m[1]) + 1 })],
  [pattern(String.raw`${OUT}since\s+${YEAR}(?!\s+to\s+\d)(?:\s+${ONWARDS})?`), (m) => ({ from: Number(m[1]) })],
  [
    pattern(String.raw`${OUT}(?:from|in|within)\s+${YEAR}(?!\s+to\s+\d)${OPEN_END}`),
    (m) => yearsOf(Number(m[1]), Number(m[1]), m),
  ],
  [pattern(String.raw`${OUT}before\s+${YEAR}`), (m) => ({ to: Number(m[1]) - 1 })],
  [
    pattern(String.raw`${OUT}(?:(?:from|in)\s+)?(?:the\s+)?['’]?(19\d0|20\d0|\d0)['’]?s${OPEN_END}`),
    (m) => {
      const typed = Number(m[1]);
      const from = typed >= 100 ? typed : typed >= 30 ? 1900 + typed : 2000 + typed;
      return yearsOf(from, from + 9, m);
    },
  ],
];
/** How many years back "new" goes. */
const NEW_YEARS = 2;
const NEW = String.raw`(?:brand\s+new|new|newest|newer|latest|(?:most\s+)?recent)`;
/** What they are about, said between "new" or a year and "films". A joining word starts something else. */
const TOPIC = String.raw`(?:(?!(?:about|and|as|at|by|for|from|in|like|not|of|on|or|other|the|to|with|without)\s)[\p{L}'’-]+\s+){1,3}`;
/** "new" here is part of a name: "new zealand films", "new wave movies". */
const NEW_IN_A_NAME = String.raw`(?:age|amsterdam|caledonia|delhi|england|guinea|hampshire|hollywood|jersey|mexico|orleans|south|testament|wave|world|years?|year['’]?s|york|zealand)`;
/** "new films about chefs": sure, whatever else is said. Not "a new series of murders". */
const NEW_TITLES = pattern(String.raw`${LEAD}${NEW}(?=\s+(?:films|movies|shows|tv\s+(?:shows|series))(?![\p{L}\p{N}'’-]))`);
/** "space movies": what they are about, then the kind. */
const ABOUT_TITLES = String.raw`${TOPIC}(?:films|movies|shows|releases)(?![\p{L}\p{N}'’-])`;
/** "recent space movies". Counts only at the front, or "orange is the new black movies" would be read. */
const NEW_ABOUT = pattern(
  String.raw`(?:the\s+(?=latest|newest|most))?${NEW}(?=\s+(?!${NEW_IN_A_NAME}\s)${ABOUT_TITLES})`,
);
const AT_THE_FRONT = /^\W*(?:(?:(?:show|find)\s+me|find|any|some|good|great|(?:the\s+)?best)\s+)*$/iu;
/** "space movies 2026". Not "movies about london 2012", where the year goes with the place. */
const TITLES_BEFORE = /(?<![\p{L}\p{N}'’-])(?:films|movies|shows|releases)[\s,]+$/iu;
/** "2026 space movies". */
const TITLES_AFTER = new RegExp(String.raw`^\s+${ABOUT_TITLES}`, "iu");
/** "new sci-fi" and "sci-fi 2026" count only when all the rest is filters, or "new york" and "2012" would be read. */
const NEW_ALONE = pattern(LEAD + NEW);
const YEAR_ALONE = pattern(YEAR);
/** More than one title is asked for, so a year beside it is not a name: "2012 films", but not "2012 film". */
const SEVERAL = pattern(String.raw`(?:films|movies|shows|series|tv|releases)`);
/** "1923 series" is one show, so these are the ones that make a year in front of them no name. */
const SURELY_SEVERAL = pattern(String.raw`(?:films|movies|shows|releases)`);
/** In front, a year older than this may be a title: "1917 war", but not "2024 horror". */
const RECENT_YEARS = 10;
/** Before a year or decade, these rule it out or make it about something else: "not from the 90s", "in his 40s". */
const NOT_A_RELEASE = /\b(?:set|about|early|late|mid|after|before|since|to|of|not|no|his|her|their|my|your|our)$/iu;

/** "90 minutes", "2 hours", "an hour and a half", "1h 30m", "two and a half hours" or "half an hour". */
const DURATION = [
  String.raw`(?:(?<count>\d(?:\.\d+)?|an?|one|two|three|four)(?<halfBefore>\s+and\s+a\s+half)?`,
  String.raw`\s*-?(?:hours?|hrs?|h)`,
  String.raw`(?:(?<halfAfter>\s+and\s+a\s+half)|\s*(?:and\s+)?(?<extra>[0-5]?\d)\s*(?:minutes?|mins?|m)?)?`,
  String.raw`|(?<minutes>\d{2,3})\s*-?(?:minutes?|mins?|m)|(?<halfHour>half\s+an\s+hour))`,
].join("");
const LONG = String.raw`(?:\s+(?:long|in\s+length|(?:an?|per|each)\s+episode|each|episodes))?`;
const A_LENGTH = String.raw`(?:(?:with\s+)?(?:an?\s+)?(?:length|run\s?time|running\s+time)\s+(?:of\s+)?)`;
const LASTING = String.raw`(?:(?:and|that\s+is|that\s+are)\s+)?(?:${A_LENGTH}|(?:lasting|running|runs?)\s+)?`;
const SHORTER = [
  String.raw`(?:under|below|(?:less|shorter)\s+than|at\s+most|up\s+to`,
  String.raw`|(?:no|not|nothing)\s+(?:over|(?:longer|more)\s+than))`,
].join("");
/** Not "or under 90 minutes", which starts a second length. */
const OR_LESS = String.raw`(?:\s+(?:or\s+(?:less|under|shorter)(?!\s+(?:\d|an?\s|one\s|two\s|half\s))|max(?:imum)?))`;
const LENGTH = pattern(String.raw`${LASTING}${SHORTER}\s+${DURATION}${OR_LESS}?${LONG}`);
/** "90 minutes or less". */
const LENGTH_OR_LESS = pattern(String.raw`${LASTING}${DURATION}${OR_LESS}${LONG}`);
/** Beside these a length is ruled out, or part of a story: "solved in under 24 hours", "less than an hour to live". */
const NOT_BEFORE =
  /\b(?:(?:no|not|nothing|never)(?:\s+(?:films?|movies?|shows?|series|anything))?|in|within|for|has|have|had|with|got|takes?|taking|took)\s*$/iu;
const NOT_AFTER =
  /^\s*(?:to(?!\s+watch\b)|left|remaining|before|until|after|later|into|of|away|from\s+now|apart|(?:a|per|each|every)\s+(?:day|night|week))\b/iu;
const COUNTS: Record<string, number> = { a: 1, an: 1, one: 1, two: 2, three: 3, four: 4 };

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
  const found: { number: number; part: Part; bareAtStart: boolean }[] = [];
  const taken = (part: Part) => found.some((other) => part.start < other.part.end && other.part.start < part.end);
  for (const match of RATING_PATTERNS.flatMap((regex) => matches(text, regex))) {
    const part = span(match);
    if (!taken(part)) found.push({ number: Number(match[1]), part, bareAtStart: false });
  }
  for (const match of matches(text, PLUS)) {
    const part = span(match);
    const before = text.slice(0, part.start);
    const after = text.slice(part.end);
    // "ages 7+", "kids 7 or above" and "7+ seasons" are not scores.
    if (/\b(?:age[sd]?|kids|children)\s*$/iu.test(before) || /^\s*(?:hours|minutes|seasons|episodes|years)\b/iu.test(after)) continue;
    if (taken(part)) continue;
    found.push({ number: Number(match[2]), part, bareAtStart: part.start === 0 && !match[1] && !match[3] });
  }
  const [only, second] = found.filter(({ part }) => !/\b(?:not|no)\s*$/iu.test(text.slice(0, part.start)));
  if (!only || second || only.number > 10) return null;
  // The nearest choice at or below. Under the lowest one there is none.
  const value = RATINGS.filter((choice) => Number(choice) <= only.number).at(-1);
  return value ? { value, part: only.part, bareAtStart: only.bareAtStart } : null;
}

function minutesOf(groups: Record<string, string | undefined>): number {
  if (groups.halfHour) return 30;
  if (groups.minutes) return Number(groups.minutes);
  const count = groups.count?.toLowerCase() ?? "";
  const half = groups.halfBefore || groups.halfAfter ? 30 : 0;
  return Math.round((COUNTS[count] ?? Number(count)) * 60) + half + Number(groups.extra ?? 0);
}

function readLength(text: string, options: Options): { value: string; part: Part } | null {
  const found = matches(text, LENGTH).map((match) => ({ match, orLess: false }));
  for (const match of matches(text, LENGTH_OR_LESS)) {
    // "under 2 hours or less" is one length, not two.
    const { start, end } = span(match);
    if (!found.some((other) => start < span(other.match).end && span(other.match).start < end)) {
      found.push({ match, orLess: true });
    }
  }
  const [only, second] = found;
  if (!only || second) return null;
  const minutes = minutesOf(only.match.groups ?? {});
  const part = span(only.match);
  if (minutes < 1 || minutes > MAX_RUNTIME_MINUTES) return null;
  if (NOT_BEFORE.test(text.slice(0, part.start)) || NOT_AFTER.test(text.slice(part.end))) return null;
  // "30 Minutes or Less" is a film, so that one counts only with shows, a genre, an age rating or a country.
  const rest = without(text, [part]);
  const aTitle = only.orLess && minutes === 30 && readKind(rest) !== "show";
  if (aTitle && Object.keys(readChoices(rest, options)).length === 0) return null;
  return { value: String(minutes), part };
}

/** `bare` when a range stands with no word that says it is about when a title came out. */
function readYears(text: string, thisYear: number): { from?: number; to?: number; parts: Part[]; bare?: boolean } {
  const out: { from?: number; to?: number; parts: Part[]; bare?: boolean } = { parts: [] };
  const found: { years: NonNullable<Years>; part: Part }[] = [];
  for (const [regex, read] of YEAR_PATTERNS) {
    for (const match of matches(text, regex)) {
      const part = span(match);
      const before = text.slice(0, part.start).replace(/(?:\s+(?:in|from|the))*\s*$/iu, "");
      if (NOT_A_RELEASE.test(before)) continue;
      if (found.some((other) => part.start < other.part.end && other.part.start < part.end)) continue;
      const years = read(match, thisYear);
      if (!years) continue;
      found.push({ years, part });
      if (regex === BARE_RANGE) out.bare = true;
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
    ["sci-fi", "scifi", "sci fi", "sifi", "si-fi", "science fiction"],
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

/** The years a filter keeps, or nothing when it has none. */
export function yearsSaid(from: number | undefined, to: number | undefined): string {
  if (from !== undefined && to !== undefined) return from === to ? String(from) : `${from} to ${to}`;
  if (from !== undefined) return `${from} or later`;
  return to === undefined ? "" : `${to} or earlier`;
}

/** A search as one request in plain words, filters included. */
export function describeSearch(words: string, filters: LibraryFilters): string {
  const { year_from: from, year_to: to, min_rating: rating, genre, country, age_rating: age } = filters;
  const { max_minutes: minutes } = filters;
  const years = yearsSaid(from, to);
  return [
    words,
    years && `released ${from === to ? "in " : ""}${years}`,
    rating !== undefined && `rated ${rating} or higher on IMDb`,
    genre,
    country && `from ${country}`,
    age && `age rating ${age}`,
    minutes !== undefined && `${minutes} minutes or shorter`,
  ]
    .filter(Boolean)
    .join(", ");
}

/** Words one letter away from a genre that are not that genre spelled wrong. */
const NOT_A_GENRE = new Set(["auction", "mastery", "realty"]);
/** Shorter genres are one letter away from too many other words. */
const SPELLED_MIN = 6;

/** Whether one letter added, left out, changed or swapped with the next turns `typed` into `name`. */
function oneLetterOff(typed: string, name: string): boolean {
  let start = 0;
  while (start < typed.length && typed[start] === name[start]) start += 1;
  const [a, b] = [typed.slice(start), name.slice(start)];
  const swapped = a.length > 1 && a[0] === b[1] && a[1] === b[0] && a.slice(2) === b.slice(2);
  return swapped || a.slice(1) === b || a === b.slice(1) || a.slice(1) === b.slice(1);
}

/** The text with "horor" and "commedies" spelled as the genres they stand for. */
function withGenresSpelled(text: string, genres: string[]): string {
  const names = [...genreNames(genres).keys()].filter((name) => /^\p{L}+$/u.test(name));
  const long = names.filter((name) => name.length >= SPELLED_MIN && !names.includes(name.slice(0, -1)));
  return text.replace(/\p{L}{5,}/gu, (typed) => {
    const word = typed.toLowerCase();
    if (NOT_A_GENRE.has(word) || FILLER.has(word) || names.includes(word)) return typed;
    return long.find((name) => name[0] === word[0] && oneLetterOff(word, name)) ?? typed;
  });
}

const NOTHING_HELD: Options = { genres: [], age_ratings: [], countries: [] };

/** The filters in what was typed, named as the address has them, and the words left to search for. */
export function readQuery(
  text: string,
  /** What the library holds; with none, no genre, age rating or country is read. */
  options: Options = NOTHING_HELD,
  thisYear = new Date().getFullYear(),
): { words: string; filters: Found } {
  const spelled = withGenresSpelled(text, options.genres);
  // One word alone may be a title. With words left over, what was typed is searched for as it is.
  if (spelled !== text && /\S\s+\S/.test(text)) {
    const read = readSpelled(spelled, options, thisYear);
    if (read.filters.genre) return read;
  }
  return readSpelled(text, options, thisYear);
}

/** Praise, "new" and a year with no word that introduces it. What is read here never replaces a number or a year given. */
function readLoose(
  text: string,
  taken: Part[],
  given: { rating: boolean; years: boolean },
  options: Options,
  thisYear: number,
): { filters: Found; parts: Part[] } {
  const find = (regex: RegExp, beside: Part[] = taken) =>
    matches(text, regex)
      .map(span)
      .filter(({ start, end }) => !beside.some((part) => start < part.end && part.start < end))
      .filter(({ start }) => !/\b(?:not|no|nothing)\s*$/iu.test(text.slice(0, start)));
  const rated = find(RATED_HIGHLY);
  const newTitles = find(NEW_TITLES);
  const sure = [...taken, ...rated, ...newTitles];
  const praised = find(PRAISED, sure);
  const newAlone = find(NEW_ALONE, sure);
  const yearAt = given.years ? [] : find(YEAR_ALONE, sure);
  const year = yearAt.length === 1 && yearAt[0] ? Number(text.slice(yearAt[0].start, yearAt[0].end)) : undefined;

  const parts = [...rated, ...newTitles];
  let isNew = newTitles.length > 0;
  let isRated = rated.length > 0;
  const filters: Found = {};
  const loose = [...praised, ...newAlone, ...yearAt];
  const rest = without(text, [...sure, ...loose]);
  const choices = Object.keys(readChoices(rest, options));
  const chosen = choices.length > 0;
  const asked = sure.length > 0 || praised.length > 0;
  const several = matches(rest, SEVERAL).length > 0;
  const named = chosen || asked || several || (newAlone.length > 0 && readKind(rest) !== undefined);
  // "1917 war" and "Argentina, 1985" may be titles.
  const inFront = year !== undefined && /^\W*(?:the\s+)?$/iu.test(text.slice(0, yearAt[0]?.start));
  const aTitle =
    (inFront && year < thisYear - RECENT_YEARS && matches(rest, SURELY_SEVERAL).length === 0) ||
    (year !== undefined && !asked && !several && choices.join() === "country");
  const usable = yearAt.length < 2 && (year ?? 0) <= thisYear + 1 && !aTitle;
  if (loose.length > 0 && usable && named && (chosen || onlyFiller(rest))) {
    parts.push(...loose);
    isNew ||= newAlone.length > 0;
    isRated ||= praised.length > 0;
    if (year) Object.assign(filters, { from: String(year), to: String(year) });
  } else {
    // Other words are left, so each counts only right beside "films" or what they are about.
    // What was read already is no word: "highly rated recent space movies".
    const left = (from: number, to: number) =>
      without(
        text.slice(from, to),
        sure
          .filter((part) => part.start >= from && part.end <= to)
          .map((part) => ({ start: part.start - from, end: part.end - from })),
      );
    const newAbout = find(NEW_ABOUT, sure).filter(({ start }) => AT_THE_FRONT.test(left(0, start)));
    parts.push(...newAbout);
    isNew ||= newAbout.length > 0;
    if (year && yearAt[0] && year <= thisYear + 1) {
      const before = left(0, yearAt[0].start);
      const after = left(yearAt[0].end, text.length);
      const last = TITLES_BEFORE.test(before) && /^[\s.,!?]*$/u.test(after);
      const first = year >= thisYear - RECENT_YEARS && AT_THE_FRONT.test(before) && TITLES_AFTER.test(after);
      if (last || first) {
        parts.push(...yearAt);
        Object.assign(filters, { from: String(year), to: String(year) });
      }
    }
  }
  if (isRated && !given.rating) filters.rating = HIGHLY_RATED;
  if (isNew && !given.years && !filters.from) filters.from = String(thisYear - NEW_YEARS);
  return { filters, parts };
}

function readSpelled(text: string, options: Options, thisYear: number): { words: string; filters: Found } {
  const filters: Found = {};
  const rating = readRating(text);
  const length = readLength(text, options);
  const onlyFilters = (rest: string) => onlyFiller(rest) || Object.keys(readChoices(rest, options)).length > 0;
  let years = readYears(text, thisYear);
  // "The Great War 1914-1918" may be a title or a story, so a bare range counts only beside other filters.
  const others = [length, rating].flatMap((found) => found?.part ?? []);
  if (years.bare && !onlyFilters(without(text, [...years.parts, ...others]))) {
    years = { parts: [] };
  }
  const parts = [...years.parts];
  if (length) {
    filters.length = length.value;
    parts.push(length.part);
  }
  if (years.from !== undefined) filters.from = String(years.from);
  if (years.to !== undefined) filters.to = String(years.to);
  // "7+ Up" may be a title: a bare "7+" up front counts only when nothing but filters and filler follows.
  if (rating) {
    const rest = without(text, [...parts, rating.part]);
    if (!rating.bareAtStart || onlyFilters(rest)) {
      filters.rating = rating.value;
      parts.push(rating.part);
    }
  }
  const given = { rating: filters.rating !== undefined, years: years.parts.length > 0 };
  const loose = readLoose(text, parts, given, options, thisYear);
  Object.assign(filters, loose.filters);
  parts.push(...loose.parts);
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
    // Each separator run is matched one way only. A repeated group here froze the tab on a long run of dots.
    .replace(/^[\s,.;:]+|[\s,.;:]+(?:(?:and|with)[\s,.;:]+)*(?:and|with)?$/giu, "");
  return { words, filters };
}

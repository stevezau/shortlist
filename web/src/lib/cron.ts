import { joinList, plural } from "@/lib/format";
/**
 * Cron helpers for the schedule pickers: read plain English into a cron expression, and read a cron
 * expression back out as a sentence.
 *
 * Owners are not sysadmins. A bare five-field cron box gives no feedback on what it means, so a typo
 * would save happily and the scheduler would silently fall back to its built-in default
 * (`_resolve_watch_cron` and friends in server/scheduler.py log a warning nobody reads). `describeCron` closes that loop before the save,
 * and `parseNaturalSchedule` means most people never have to write cron at all.
 */

/** "03:30" (+ optional weekly day) → the `schedule.cron` string, or null when that is not a time of day. */
export function cronFromTime(time: string, weekly = false): string | null {
  const match = /^(\d{1,2}):(\d{2})$/.exec(time);
  const hours = Number(match?.[1]);
  const minutes = Number(match?.[2]);
  if (!match || hours > 23 || minutes > 59) return null;
  return `${minutes} ${hours} * * ${weekly ? "0" : "*"}`;
}

/**
 * Whether a cron string is one the simple Run at + Nightly/Weekly presets can round-trip losslessly.
 * The presets ONLY ever emit nightly (`* * *` dow `*`) or Sunday-weekly (dow `0`) — cronFromTime
 * writes `0` for weekly and timeFromCron collapses any non-`*` dow to "weekly", so `0` is the sole
 * weekday they can represent. Every other cron (a non-Sunday weekday, steps, ranges, lists, specific
 * months) would be silently flattened, so it must open as-is in Custom mode instead.
 */
export function isPresetCron(cron: string): boolean {
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5) return false;
  const [minuteField, hourField, domField, monthField, dowField] = parts as [
    string,
    string,
    string,
    string,
    string,
  ];
  const minutes = Number(minuteField);
  const hours = Number(hourField);
  const clockOk =
    Number.isInteger(minutes) &&
    minutes >= 0 &&
    minutes <= 59 &&
    Number.isInteger(hours) &&
    hours >= 0 &&
    hours <= 23;
  const dailyFields = domField === "*" && monthField === "*";
  const dowOk = dowField === "*" || dowField === "0"; // only nightly or Sunday-weekly round-trip
  return clockOk && dailyFields && dowOk;
}

/** Best-effort inverse of cronFromTime; falls back to 03:30 nightly. */
export function timeFromCron(cron: string): { time: string; weekly: boolean } {
  const parts = cron.trim().split(/\s+/);
  const minutes = Number(parts[0]);
  const hours = Number(parts[1]);
  if (
    parts.length === 5 &&
    Number.isInteger(minutes) &&
    minutes >= 0 &&
    minutes <= 59 &&
    Number.isInteger(hours) &&
    hours >= 0 &&
    hours <= 23
  ) {
    return {
      time: `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`,
      weekly: parts[4] !== "*",
    };
  }
  return { time: "03:30", weekly: false };
}

const DAY_NAMES = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

/** A written-out weekday or its abbreviation, plural or not ("mondays", "thurs"). */
const DAY =
  "(sun(?:day)?|mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?|sat(?:urday)?)s?";
const DAY_RANGE = new RegExp(`\\b${DAY} ?(?:-|to|through|thru) ?${DAY}\\b`);
const ONE_DAY = new RegExp(`\\b${DAY}\\b`);

/** Words that add nothing to a schedule, so they may be left over once it has been read. */
const FILLER_WORDS = new Set(["a", "and", "at", "each", "every", "on", "run", "runs", "the"]);

const MONTH_TOKENS = [
  "jan",
  "feb",
  "mar",
  "apr",
  "may",
  "jun",
  "jul",
  "aug",
  "sep",
  "oct",
  "nov",
  "dec",
];
const DOW_TOKENS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];

/** Per-field bounds and allowed names, in cron field order. Day-of-week allows 7 as a second Sunday,
 *  and both name lists are accepted because APScheduler's `CronTrigger.from_crontab` accepts them. */
const FIELDS: Array<{ min: number; max: number; names: string[] }> = [
  { min: 0, max: 59, names: [] }, // minute
  { min: 0, max: 23, names: [] }, // hour
  { min: 1, max: 31, names: [] }, // day of month
  { min: 1, max: 12, names: MONTH_TOKENS }, // month
  { min: 0, max: 7, names: DOW_TOKENS }, // day of week
];

function isValidField(
  field: string,
  { min, max, names }: { min: number; max: number; names: string[] },
): boolean {
  if (!field) return false;
  return field.split(",").every((part) => {
    const segments = part.split("/");
    if (segments.length > 2) return false;
    const [range = "", step] = segments;
    if (step !== undefined && (!/^\d+$/.test(step) || Number(step) < 1)) {
      return false;
    }
    // The first and last value the part walks: `*` and `N/step` run to the end of the field.
    let [first, last] = [min, max];
    if (range !== "*") {
      const bounds = range.split("-");
      if (bounds.length > 2) return false;
      const values = bounds.map((bound) => boundValue(bound, min, max, names));
      if (values.some((value) => value === null)) return false;
      const [low = min, high] = values as number[];
      // The scheduler refuses a reversed range. A named one ending on Sunday is not reversed: the
      // scheduler reads `sat-sun` as 6-7, Sunday's second number (server/scheduler.py crontab_trigger).
      const endsOnSunday =
        names === DOW_TOKENS && bounds[1]?.toLowerCase() === "sun" && low > 0;
      [first, last] = [low, endsOnSunday ? 7 : (high ?? max)];
      if (first > last) return false;
    }
    // The scheduler refuses a step wider than the values it walks, except on the day of week, which
    // it expands itself (crontab_trigger).
    return step === undefined || names === DOW_TOKENS || Number(step) <= last - first;
  });
}

/** One bound of a range as a number, or null when it is neither an allowed name nor in range. */
function boundValue(
  bound: string,
  min: number,
  max: number,
  names: string[],
): number | null {
  const named = names.indexOf(bound.toLowerCase());
  if (named >= 0) return named + min;
  if (!/^\d+$/.test(bound)) return null;
  const value = Number(bound);
  return value >= min && value <= max ? value : null;
}

/** Whether a string is a five-field cron expression the scheduler will accept. */
export function isValidCron(expression: string): boolean {
  const fields = expression.trim().split(/\s+/);
  return (
    fields.length === FIELDS.length &&
    FIELDS.every((spec, i) => isValidField(fields[i] ?? "", spec))
  );
}

/** The most days each month can have, February in a leap year. */
const MONTH_DAYS = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

/** Whether a valid cron names only dates no year has, such as 31 February. Mirrors `never_runs` on the server. */
export function neverRuns(expression: string): boolean {
  if (!isValidCron(expression)) return false;
  const [, , day = "", month = "", weekday = ""] = expression.trim().split(/\s+/);
  // With a day and a weekday both named, either one is enough.
  if (day.startsWith("*") || !weekday.startsWith("*")) return false;
  const firstDay = Math.min(...day.split(",").map((part) => (part.startsWith("*") ? 1 : parseInt(part, 10))));
  return month.split(",").every((part) => {
    const [range = "", step] = part.split("/");
    const [low, high] = range === "*" ? [1, 12] : range.split("-").map((bound) => boundValue(bound, 1, 12, MONTH_TOKENS));
    const last = high ?? (step === undefined ? low : 12);
    for (let number = low ?? 1; number <= (last ?? 12); number += Number(step ?? 1)) {
      if (firstDay <= (MONTH_DAYS[number - 1] ?? 0)) return false;
    }
    return true;
  });
}

/** Whether a valid cron leaves at least a week between two runs: one time, on one weekday or on dates 7 days apart. */
export function isAtMostWeekly(expression: string): boolean {
  if (!isValidCron(expression)) return false;
  const [minute = "", hour = "", day = "", , weekday = ""] = expression.trim().split(/\s+/);
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour)) return false;
  if (weekday !== "*") return day === "*" && /^(\d|[a-z]{3})$/i.test(weekday);
  if (!/^\d+(,\d+)*$/.test(day)) return false;
  const dates = [...new Set(day.split(",").map(Number))].sort((a, b) => a - b);
  // The shortest month has 28 days.
  return dates.every((date, at) => (dates[at + 1] ?? (dates[0] ?? 0) + 28) - date >= 7);
}

type TimeOfDay = {
  hour: number;
  minute: number;
  /** A clock time from 1 to 12 written without "am" or "pm". */
  halfUnstated?: boolean;
};

/** Finds `pattern` in what is left of the input and removes it, unless `accept` refuses the match. */
type Take = (pattern: RegExp, accept?: (match: RegExpMatchArray) => boolean) => RegExpMatchArray | null;

// An explicit "at …" comes first. Without it, only unambiguous forms count: "9pm" or "21:30".
const CLOCK_TIMES = [
  /\bat (\d{1,2})(?:[:.](\d{2}))? ?(am|pm)?\b/,
  /\b(\d{1,2})(?:[:.](\d{2}))? ?(am|pm)\b/,
  /\b(\d{1,2}):(\d{2})\b/,
];

function toTimeOfDay(match: RegExpMatchArray): TimeOfDay {
  let hour = Number(match[1]);
  const minute = match[2] ? Number(match[2]) : 0;
  if (match[3] === "pm" && hour < 12) hour += 12;
  if (match[3] === "am" && hour === 12) hour = 0;
  return { hour, minute, halfUnstated: !match[3] && hour >= 1 && hour <= 12 };
}

function takeTimeOfDay(take: Take): TimeOfDay | null {
  if (take(/\b(noon|midday)\b/)) return { hour: 12, minute: 0 };
  if (take(/\bmidnight\b/)) return { hour: 0, minute: 0 };
  const isClockTime = (match: RegExpMatchArray) => {
    const { hour, minute } = toTimeOfDay(match);
    return hour <= 23 && minute <= 59;
  };
  for (const pattern of CLOCK_TIMES) {
    const match = take(pattern, isClockTime);
    if (match) return toTimeOfDay(match);
  }
  return null;
}

/** Every weekday named, as the cron day-of-week field. `*` when none is. */
function takeDaysOfWeek(take: Take): string {
  const days = new Set<number>();
  const dayNumber = (name = "") => DOW_TOKENS.indexOf(name.slice(0, 3));
  const addRange = (from: number, to: number) => {
    for (let day = from; ; day = (day + 1) % 7) {
      days.add(day);
      if (day === to) return;
    }
  };

  if (take(/\bweekdays?\b/)) addRange(1, 5);
  if (take(/\bweekends?\b/)) addRange(6, 0);
  for (let range = take(DAY_RANGE); range; range = take(DAY_RANGE)) {
    addRange(dayNumber(range[1]), dayNumber(range[2]));
  }
  for (let day = take(ONE_DAY); day; day = take(ONE_DAY)) days.add(dayNumber(day[1]));

  if (days.size === 0 || days.size === 7) return "*";
  const list = [...days].sort((a, b) => a - b).join(",");
  return list === "1,2,3,4,5" ? "1-5" : list;
}

/** Whether cron can repeat every `step` of `size` evenly. `*\/45` minutes fires at :00 and :45. */
function isEvenStep(step: number, size: number): boolean {
  return step >= 1 && step < size && size % step === 0;
}

/**
 * The minute and hour fields of "every 15 minutes", "every 4 hours at 17 past" or "hourly".
 * `undefined` when the text names no interval, null when cron cannot keep the one it names.
 */
function takeInterval(take: Take): [string, string] | null | undefined {
  if (take(/\btwice (?:a|per|each) day\b/)) return ["0", "*/12"];
  if (take(/\bevery minute\b/)) return ["*", "*"];

  const everyMinutes = take(/\bevery (\d+) ?(?:minutes?|mins?|m)\b/);
  if (everyMinutes) {
    const n = Number(everyMinutes[1]);
    if (!isEvenStep(n, 60)) return null;
    return [n === 1 ? "*" : `*/${n}`, "*"];
  }

  const everyHours = take(/\bevery (\d+) ?(?:hours?|hrs?|h)\b/);
  if (!everyHours && !take(/\b(hourly|every hour)\b/)) return undefined;
  const n = everyHours ? Number(everyHours[1]) : 1;
  if (!isEvenStep(n, 24)) return null;
  // "at 17 past" keeps its offset.
  const past = take(
    /\b(?:at )?(\d{1,2}) ?(?:(?:minutes?|mins?) )?past\b/,
    (match) => Number(match[1]) <= 59,
  );
  return [String(Number(past?.[1] ?? 0)), n === 1 ? "*" : `*/${n}`];
}

/**
 * Read a schedule written however the owner thinks about it and return a cron expression.
 *
 * Understands intervals ("every 15 minutes", "every 4 hours at 17 past", "hourly"), clock times
 * ("every day at 3:30am", "nightly at 4am") and weekdays ("mondays and thursdays at 9pm", "monday to
 * friday at 6am"). An input that is already valid cron passes straight through. Returns null unless
 * the whole input was understood, so the caller can say so rather than saving a guess.
 */
export function parseNaturalSchedule(input: string): string | null {
  const text = input.trim().toLowerCase().replace(/\s+/g, " ");
  if (!text) return null;
  if (isValidCron(text)) return text;

  let rest = text.replace(/[,&]|\.$/g, " ").replace(/\s+/g, " ");
  const take: Take = (pattern, accept = () => true) => {
    const match = rest.match(pattern);
    if (!match || !accept(match)) return null;
    rest = `${rest.slice(0, match.index)} ${rest.slice((match.index ?? 0) + match[0].length)}`.replace(/\s+/g, " ");
    return match;
  };

  const partOfDay = take(/\bevery (morning|evening|night)\b/)?.[1];
  const daily = take(/\b(everyday|every day|daily|nightly|each day|once (?:a|per|each) day)\b/) !== null;
  const dow = takeDaysOfWeek(take);
  if (dow !== "*") take(/\b(weekly|every week)\b/);
  const interval = takeInterval(take);
  if (interval === null) return null;
  // With no time given, midnight is the literal reading of "every Monday" — the caller shows the
  // description back, so it self-corrects.
  const time = interval ? null : takeTimeOfDay(take);
  if (rest.split(" ").some((word) => word && !FILLER_WORDS.has(word))) return null;

  // "every evening at 9" would save 9 AM, and only a night has an obvious time when none is given.
  if (partOfDay && partOfDay !== "morning" && time?.halfUnstated) return null;
  if (partOfDay && partOfDay !== "night" && !time) return null;
  if (partOfDay && interval) return null; // cron can't keep an interval to part of the day
  if (interval) return `${interval[0]} ${interval[1]} * * ${dow}`;
  if (!time && !daily && !partOfDay && dow === "*") return null;
  const { hour, minute } = time ?? { hour: 0, minute: 0 };
  return `${minute} ${hour} * * ${dow}`;
}

function formatClock(hour: number, minute: number): string {
  const suffix = hour < 12 ? "AM" : "PM";
  const twelve = hour % 12 === 0 ? 12 : hour % 12;
  return `${twelve}:${String(minute).padStart(2, "0")} ${suffix}`;
}

function describeDayOfWeek(dow: string): string | null {
  if (dow === "*") return "Every day";
  if (/^(1-5|mon-fri)$/i.test(dow)) return "Every weekday";
  // A single day or a list of them ("1,4", "mon,thu"); ranges and steps stay undescribed.
  const days = new Set<number>();
  for (const token of dow.toLowerCase().split(",")) {
    const day = /^[0-7]$/.test(token)
      ? Number(token) % 7
      : DOW_TOKENS.indexOf(token);
    if (day < 0) return null;
    days.add(day);
  }
  // Monday first, Sunday last, the way a week reads ("Saturday and Sunday", not "Sunday and Saturday").
  const names = [...days]
    .sort((a, b) => ((a + 6) % 7) - ((b + 6) % 7))
    .map((day) => DAY_NAMES[day] ?? "");
  return `Every ${joinList(names)}`;
}

/**
 * The clock time a once-a-day cron fires, as "05:45" — short enough for a chip label.
 *
 * Returns null for anything that is not "every day at a fixed time", because a bare "05:45" would
 * misdescribe a weekday-only cron ("45 5 * * 1", Mondays) or a stepped one ("17 every-4-hours").
 * The caller falls back to a label with no time in it rather than showing a wrong one.
 */
export function dailyCronTime(expression: string): string | null {
  if (!isValidCron(expression)) return null;
  const [minute = "", hour = "", dom, month, dow] = expression
    .trim()
    .split(/\s+/);
  if (dom !== "*" || month !== "*" || dow !== "*") return null;
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour)) return null;
  return `${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`;
}

/**
 * A cron expression as a sentence — "Every 4 hours, at 17 minutes past".
 *
 * Covers the shapes the pickers can produce plus the common hand-written ones. Returns "" for an
 * expression it can't phrase (day-of-month rules, month lists, odd step combinations) rather than
 * risking a wrong description; the caller treats that as "valid, just not describable".
 */
export function describeCron(expression: string): string {
  if (!isValidCron(expression)) return "";
  const [minute = "", hour = "", dom, month, dow = ""] = expression
    .trim()
    .split(/\s+/);
  if (dom !== "*" || month !== "*") return "";

  // Only an even step reads as "every N": the others restart at the top of the hour or day.
  const everyN = (field: string, size: number) => {
    const n = /^\*\/\d+$/.test(field) ? Number(field.slice(2)) : 0;
    return isEvenStep(n, size) ? n : null;
  };

  if (dow === "*") {
    const minuteStep = everyN(minute, 60);
    if (minute === "*" && hour === "*") return "Every minute";
    if (minuteStep && hour === "*") return `Every ${minuteStep} minutes`;

    // An even step moved off the hour: "10,40" is every 30 minutes.
    const listed = /^\d+(,\d+)+$/.test(minute) ? minute.split(",").map(Number) : [];
    const apart = 60 / listed.length;
    if (hour === "*" && listed.length && listed.every((m, i) => m === (listed[0] ?? 0) + i * apart)) {
      const first = listed[0] ?? 0;
      return `Every ${apart} minutes${first ? `, starting at ${plural(first, "minute")} past` : ""}`;
    }

    const past = /^\d+$/.test(minute) ? Number(minute) : null;
    if (past === null) return "";
    const offset =
      past === 0 ? "" : `, at ${plural(past, "minute")} past`;
    if (hour === "*") {
      return past === 0 ? "Every hour, on the hour" : `Every hour${offset}`;
    }
    const hourStep = everyN(hour, 24);
    if (hourStep) return `Every ${hourStep} hours${offset}`;
  }

  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour)) return "";
  const day = describeDayOfWeek(dow);
  return day ? `${day} at ${formatClock(Number(hour), Number(minute))}` : "";
}

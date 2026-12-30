import { describe, expect, it } from "vitest";

import {
  cronFromTime,
  dailyCronTime,
  describeCron,
  isAtMostWeekly,
  isPresetCron,
  isValidCron,
  neverRuns,
  parseNaturalSchedule,
  timeFromCron,
} from "@/lib/cron";

import scheduleWords from "./schedule-words.json";
import cases from "./schedules-never-run.json";

describe("isAtMostWeekly", () => {
  it.each(["0 19 * * 2", "0 19 * * tue", "0 6 1 * *", "0 6 1,15 * *", "30 18 1,8,15,22 * *", "0 19 * * 0", "0 6 * * 7"])("allows %s", (cron) =>
    expect(isAtMostWeekly(cron)).toBe(true),
  );
  it.each(["*/30 * * * *", "0 6 * * *", "0 6 * * 1,4", "0 6 * * 1-5", "0 6,18 * * 2", "0 6 1,5 * *", "0 6 1,28 * *", "0 6 1 * 2", "0 6 1 * tue", "0 6 * * mon,thu"])(
    "refuses %s",
    (cron) => expect(isAtMostWeekly(cron)).toBe(false),
  );
});

describe("isValidCron", () => {
  it.each([
    "* * * * *",
    "0 3 * * *",
    "17 */4 * * *",
    "*/15 * * * *",
    "0 9 * * 1-5",
    "30 4 * * 0,6",
    "0 0 1 1 *",
    "0 12 * jan mon", // APScheduler accepts month/day names, so we must too
    "0 4 * * sat-sun", // a named range may end on Sunday: the scheduler reads it as ending on 7
    "0 4 * * mon-sun",
    "0 4 1 * 1", // day of month and weekday together: the scheduler runs on either
    "*/59 * * * *",
    "0-20/20 * * * *",
    "0 3 * * */9", // the scheduler takes any step on the weekday field
  ])("accepts %s", (expression) => {
    expect(isValidCron(expression)).toBe(true);
  });

  it.each([
    "",
    "0 3 * *", // four fields
    "0 3 * * * *", // six fields
    "60 3 * * *", // minute out of range
    "0 24 * * *", // hour out of range
    "0 3 * 13 *", // month out of range
    "0 3 * * 8", // day-of-week out of range
    "every 4 hours",
    "*/0 * * * *", // a zero step is not a schedule
    "0 3 * * mon-fri-sat", // three-part range
    // Reversed ranges: the scheduler refuses them, so saving one answered 422 after the box said valid.
    "0 3 * * 5-2",
    "0 3 * * sat-mon",
    "0 3 20-10 * *",
    "10-5 3 * * *",
    // A step wider than the range it walks: the scheduler refuses these too.
    "*/60 * * * *",
    "*/90 * * * *",
    "0 */24 * * *",
    "0 */30 * * *",
    "0 0 */31 * *",
    "5/90 * * * *",
    "0-10/20 * * * *",
  ])("rejects %s", (expression) => {
    expect(isValidCron(expression)).toBe(false);
  });
});

describe("parseNaturalSchedule", () => {
  it.each([
    ["every 15 minutes", "*/15 * * * *"],
    ["every 5 min", "*/5 * * * *"],
    ["every minute", "* * * * *"],
    ["hourly", "0 * * * *"],
    ["every hour", "0 * * * *"],
    ["every 4 hours", "0 */4 * * *"],
    ["every 4 hours at 17 past", "17 */4 * * *"],
    ["every 2 hrs", "0 */2 * * *"],
    ["twice a day", "0 */12 * * *"],
    ["every day at 3:30am", "30 3 * * *"],
    ["nightly at 4am", "0 4 * * *"],
    ["daily at 21:15", "15 21 * * *"],
    ["every day at noon", "0 12 * * *"],
    ["at midnight", "0 0 * * *"],
    ["9pm", "0 21 * * *"],
    ["12am", "0 0 * * *"],
    ["mondays at 9pm", "0 21 * * 1"],
    ["every sunday at 4:30am", "30 4 * * 0"],
    ["weekdays at 6am", "0 6 * * 1-5"],
    ["weekends at 10am", "0 10 * * 0,6"],
    ["mondays and thursdays at 9pm", "0 21 * * 1,4"],
    ["mon, wed and fri at 6am", "0 6 * * 1,3,5"],
    ["monday to friday at 6am", "0 6 * * 1-5"],
    ["fri-mon at 6am", "0 6 * * 0,1,5,6"],
    ["weekly on monday at 3am", "0 3 * * 1"],
    ["once a day at 3am", "0 3 * * *"],
    ["hourly on weekdays", "0 * * * 1-5"],
    ["every 30 minutes on weekends", "*/30 * * * 0,6"],
    ["every night at 3am", "0 3 * * *"],
    ["every night", "0 0 * * *"],
    ["every night at 21:00", "0 21 * * *"],
    ["every morning at 6am", "0 6 * * *"],
    ["every morning at 6", "0 6 * * *"],
    ["every evening at 9pm", "0 21 * * *"],
  ])("reads %s as %s", (input, expected) => {
    expect(parseNaturalSchedule(input)).toBe(expected);
  });

  it("passes a cron expression through untouched", () => {
    expect(parseNaturalSchedule("17 */4 * * *")).toBe("17 */4 * * *");
  });

  it("is case- and whitespace-insensitive", () => {
    expect(parseNaturalSchedule("  Every  4   Hours ")).toBe("0 */4 * * *");
  });

  it.each([
    "",
    "   ",
    "sometime",
    "every evening at 9", // 9 AM or 9 PM
    "every night at 9",
    "every evening",
    "every morning",
    "every night every 2 hours",
    "as often as possible",
    "every 90 minutes", // no cron field expresses this
    "every 40 hours",
    // More was said than a schedule here can hold, so no part of it may be dropped.
    "every other day at 3am",
    "every month at 3am",
    "1st of the month at 3am",
    "every 2 weeks on monday",
    "every weekday except friday at 6am",
    "twice a day at 9am",
    "every 4 hours at 3am",
    "9am and 9pm",
    "at 9 in the evening",
    // Cron would run these unevenly: */45 fires at :00 and :45.
    "every 45 minutes",
    "every 5 hours",
  ])("returns null for %s rather than guessing", (input) => {
    expect(parseNaturalSchedule(input)).toBeNull();
  });

  it("does not read an interval's number as a clock time", () => {
    // "every 6 hours" must not become "6am" — the interval branch has to win.
    expect(parseNaturalSchedule("every 6 hours")).toBe("0 */6 * * *");
  });

  it("round-trips its own output through describeCron", () => {
    const cron = parseNaturalSchedule("every monday at 9:45pm");
    expect(cron).toBe("45 21 * * 1");
    expect(describeCron(cron ?? "")).toBe("Every Monday at 9:45 PM");
  });
});

describe("describeCron", () => {
  it.each([
    ["* * * * *", "Every minute"],
    ["*/15 * * * *", "Every 15 minutes"],
    ["10,40 * * * *", "Every 30 minutes, starting at 10 minutes past"],
    ["0,30 * * * *", "Every 30 minutes"],
    ["1,16,31,46 * * * *", "Every 15 minutes, starting at 1 minute past"],
    ["10,45 * * * *", ""], // uneven, so there is no one interval to name
    ["0 * * * *", "Every hour, on the hour"],
    ["17 * * * *", "Every hour, at 17 minutes past"],
    ["1 * * * *", "Every hour, at 1 minute past"],
    ["0 */4 * * *", "Every 4 hours"],
    ["17 */4 * * *", "Every 4 hours, at 17 minutes past"],
    ["30 3 * * *", "Every day at 3:30 AM"],
    ["0 0 * * *", "Every day at 12:00 AM"],
    ["0 12 * * *", "Every day at 12:00 PM"],
    ["0 21 * * 1", "Every Monday at 9:00 PM"],
    ["30 4 * * 0", "Every Sunday at 4:30 AM"],
    ["30 4 * * 7", "Every Sunday at 4:30 AM"], // cron's second Sunday
    ["0 6 * * 1-5", "Every weekday at 6:00 AM"],
    ["0 10 * * 0,6", "Every Saturday and Sunday at 10:00 AM"],
    // A list of days (issue #123: "0 4 * * 1,4" showed no description at all).
    ["0 4 * * 1,4", "Every Monday and Thursday at 4:00 AM"],
    ["0 4 * * 1,3,5", "Every Monday, Wednesday and Friday at 4:00 AM"],
    ["0 4 * * 0,1", "Every Monday and Sunday at 4:00 AM"],
    ["0 4 * * 4,1,4", "Every Monday and Thursday at 4:00 AM"],
    ["0 4 * * mon,thu", "Every Monday and Thursday at 4:00 AM"],
    ["0 4 * * fri", "Every Friday at 4:00 AM"],
  ])("describes %s as %s", (expression, expected) => {
    expect(describeCron(expression)).toBe(expected);
  });

  it.each([
    "not a cron",
    "0 3 * *",
    "0 3 1 * *", // day-of-month rules are valid but we don't phrase them
    "0 3 * 6 *", // month restriction, likewise
    "0 3 * * 1-3", // an arbitrary weekday range
    "*/45 * * * *", // fires at :00 and :45, so not "every 45 minutes"
    "0 */5 * * *",
  ])("returns empty for %s rather than a wrong sentence", (expression) => {
    expect(describeCron(expression)).toBe("");
  });
});

it.each(Object.entries(scheduleWords))("says %s as the server does", (expression, words) => {
  expect(describeCron(expression).replace(/^Every/, "every")).toBe(words);
});

describe("dailyCronTime", () => {
  it("reads the clock time out of a once-a-day cron, zero-padded", () => {
    // The label on the "Built-in" chip: short enough for a chip, and the time the job runs at.
    expect(dailyCronTime("45 5 * * *")).toBe("05:45");
    expect(dailyCronTime("0 3 * * *")).toBe("03:00");
    expect(dailyCronTime("17 4 * * *")).toBe("04:17");
    expect(dailyCronTime("15 6 * * *")).toBe("06:15");
  });

  it("returns null for anything a bare clock time would misdescribe", () => {
    // "05:45" beside a Monday-only or every-five-hours cron would be a chip that lies about when the
    // job runs, which is worse than a chip with no time on it.
    expect(dailyCronTime("45 5 * * 1")).toBeNull();
    expect(dailyCronTime("17 */4 * * *")).toBeNull();
    expect(dailyCronTime("*/15 * * * *")).toBeNull();
    expect(dailyCronTime("0 3 1 * *")).toBeNull();
    expect(dailyCronTime("")).toBeNull();
    expect(dailyCronTime("nonsense")).toBeNull();
  });
});

describe("cronFromTime / timeFromCron", () => {
  it("round-trips a nightly time through cron and back", () => {
    const cron = cronFromTime("03:30", false);
    expect(cron).toBe("30 3 * * *");
    expect(timeFromCron(cron!)).toEqual({ time: "03:30", weekly: false });
  });

  it("round-trips a weekly time, marking the weekly flag", () => {
    const cron = cronFromTime("22:05", true);
    expect(cron).toBe("5 22 * * 0");
    expect(timeFromCron(cron!)).toEqual({ time: "22:05", weekly: true });
  });

  it.each(["99:99", "24:00", "07:60", "not-a-time", "07:zz", "07", ""])("refuses %j, which is no time of day", (time) => {
    expect(cronFromTime(time)).toBeNull();
  });

  it("recognises only the crons the presets truly round-trip (nightly + Sunday-weekly)", () => {
    expect(isPresetCron("30 3 * * *")).toBe(true); // nightly
    expect(isPresetCron("5 22 * * 0")).toBe(true); // weekly (Sunday — the only weekday presets emit)
  });

  it("treats anything the presets would flatten as a custom cron", () => {
    // A non-Sunday weekday can't round-trip: the presets only ever write dow 0, and timeFromCron
    // would relabel this as "weekly Sunday" and overwrite it — so it must stay Custom.
    expect(isPresetCron("0 4 * * 1")).toBe(false); // Mondays
    expect(isPresetCron("0 4 * * 6")).toBe(false); // Saturdays
    expect(isPresetCron("0 */6 * * *")).toBe(false); // step hours
    expect(isPresetCron("0 4 * * 1,3,5")).toBe(false); // day-of-week list
    expect(isPresetCron("0 4 1 * *")).toBe(false); // specific day of month
    expect(isPresetCron("0 4 * 6 *")).toBe(false); // specific month
    expect(isPresetCron("30 3 * *")).toBe(false); // too few fields
    expect(isPresetCron("")).toBe(false);
  });

  it("falls back to 03:30 nightly for a cron it cannot parse", () => {
    expect(timeFromCron("garbage")).toEqual({ time: "03:30", weekly: false });
    expect(timeFromCron("60 25 * * *")).toEqual({
      time: "03:30",
      weekly: false,
    });
    expect(timeFromCron("30 3 * *")).toEqual({ time: "03:30", weekly: false });
  });
});

describe("neverRuns", () => {
  // The server's own rule is tested with the same list (`test_scheduler_never_runs.py`).
  it.each(cases.never)("%s names no real date", (cron) => {
    expect(neverRuns(cron)).toBe(true);
  });

  it.each(cases.can)("%s can run", (cron) => {
    expect(neverRuns(cron)).toBe(false);
  });
});

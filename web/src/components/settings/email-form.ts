import { ApiError } from "@/lib/api";
import { REQUEST_SWITCHES } from "@/lib/request-emails";
import type { RequestEmailKind, Settings } from "@/lib/types";

/** How many titles of one kind an email may hold. */
export type Count = "0" | "1" | "2" | "3" | "5" | "8";

/** The three emails Shortlist sends. */
export type EmailKind = "picks" | RequestEmailKind;

export const EMAIL_NAMES: Record<EmailKind, string> = {
  picks: "Picks",
  asked: "We got your request",
  arrived: "Ready to watch",
};

/** The setting that holds an email's own template. Its mode has the same name and `_mode`. */
export const templateKey = (email: EmailKind) => (email === "picks" ? "email.template" : `email.${email}_template`);

/** One of the two emails about a title somebody added to their Watchlist. */
export interface RequestForm {
  on: boolean;
  subject: string;
  heading: string;
  note: string;
  /** In place of the standard lines under the headline. */
  text: string;
  /** Only "arrived" has one. */
  button: string;
  closing: string;
  templateMode: "standard" | "own";
  template: string;
}

/** Changes one box of a request email. */
export type SetRequestField = <K extends keyof RequestForm>(key: K, value: RequestForm[K]) => void;

export interface Form {
  asked: RequestForm;
  arrived: RequestForm;
  enabled: boolean;
  fromName: string;
  subject: string;
  note: string;
  standardWords: boolean;
  readyText: string;
  intro: string;
  readyHeading: string;
  readyButton: string;
  askHeading: string;
  askButton: string;
  when: "weekly" | "fortnightly" | "monthly" | "custom";
  day: number;
  audience: "nobody" | "chosen" | "everyone";
  skipQuiet: boolean;
  media: "both" | "movie" | "show";
  oneOfEach: boolean;
  readyCount: Count;
  count: Count;
  requestIn: "plex" | "overseerr";
  overseerrUrl: string;
  publicUrl: string;
  style: "light" | "dark";
  buttonColor: string;
  imagePosition: "full" | "left" | "center" | "right";
  imageUrl: string;
  requestButtonColor: string;
  imdbLinks: boolean;
  kindLabels: boolean;
  descriptions: boolean;
  reasons: boolean;
  genres: boolean;
  heading: string;
  inboxLine: string;
  /** `email.send_cron`, "" for the standard time. */
  sendCron: string;
  closing: string;
  templateMode: "standard" | "own";
  template: string;
}

/** Changes one box of the form. */
export type SetField = <K extends keyof Form>(key: K, value: Form[K]) => void;

function requestFrom(settings: Settings, kind: RequestEmailKind): RequestForm {
  const text = (key: string, fallback = "") => String(settings[`email.${kind}_${key}`] ?? fallback);
  return {
    on: settings[REQUEST_SWITCHES[kind].key] === true,
    subject: text("subject"),
    heading: text("heading"),
    note: text("note"),
    text: text("text"),
    button: text("button"),
    closing: text("closing"),
    templateMode: text("template_mode", "standard") as RequestForm["templateMode"],
    template: text("template"),
  };
}

/** The keys of one request email that differ from what is saved. "asked" has no button of its own. */
function requestChanges(kind: RequestEmailKind, form: RequestForm, saved: RequestForm): [string, unknown][] {
  const key = (name: keyof RequestForm) => {
    if (name === "on") return REQUEST_SWITCHES[kind].key;
    return `email.${kind}_${name === "templateMode" ? "template_mode" : name}`;
  };
  return (Object.keys(form) as (keyof RequestForm)[])
    .filter((name) => form[name] !== saved[name])
    // As for Picks: a template goes only while it is the one in use.
    .filter((name) => name !== "template" || form.templateMode === "own")
    .filter((name) => name !== "button" || kind === "arrived")
    .map((name) => [key(name), form[name]]);
}

export function formFrom(settings: Settings): Form {
  const text = (key: string, fallback = "") => String(settings[key] ?? fallback);
  return {
    asked: requestFrom(settings, "asked"),
    arrived: requestFrom(settings, "arrived"),
    enabled: settings["email.enabled"] === true,
    fromName: text("email.from_name"),
    subject: text("email.subject"),
    note: text("email.note"),
    standardWords: settings["email.standard_words"] !== false,
    readyText: text("email.ready_text"),
    intro: text("email.intro"),
    readyHeading: text("email.ready_heading"),
    readyButton: text("email.ready_button"),
    askHeading: text("email.ask_heading"),
    askButton: text("email.ask_button"),
    publicUrl: text("email.public_url"),
    when: text("email.when", "weekly") as Form["when"],
    day: Number(settings["email.day"] ?? 4),
    audience: text("email.audience", "nobody") as Form["audience"],
    skipQuiet: settings["email.skip_quiet"] === true,
    media: text("email.media", "both") as Form["media"],
    oneOfEach: settings["email.one_of_each"] === true,
    readyCount: text("email.ready_count", "0") as Count,
    count: text("email.count", "3") as Count,
    requestIn: text("email.request_in", "plex") as Form["requestIn"],
    overseerrUrl: text("email.overseerr_url"),
    style: text("email.style", "light") as Form["style"],
    buttonColor: text("email.button_color"),
    imagePosition: text("email.image_position", "full") as Form["imagePosition"],
    imageUrl: text("email.image_url"),
    requestButtonColor: text("email.request_button_color"),
    imdbLinks: settings["email.imdb_links"] !== false,
    kindLabels: settings["email.kind_labels"] === true,
    descriptions: settings["email.descriptions"] === true,
    reasons: settings["email.reasons"] !== false,
    genres: settings["email.genres"] !== false,
    heading: text("email.heading"),
    inboxLine: text("email.inbox_line"),
    sendCron: text("email.send_cron"),
    closing: text("email.closing"),
    templateMode: text("email.template_mode", "standard") as Form["templateMode"],
    template: text("email.template"),
  };
}

/** The settings that differ between the form and what is saved. */
export function changes(form: Form, saved: Form): Settings {
  const keys: Record<Exclude<keyof Form, RequestEmailKind>, [string, unknown]> = {
    enabled: ["email.enabled", form.enabled],
    fromName: ["email.from_name", form.fromName],
    subject: ["email.subject", form.subject],
    note: ["email.note", form.note],
    standardWords: ["email.standard_words", form.standardWords],
    readyText: ["email.ready_text", form.readyText],
    intro: ["email.intro", form.intro],
    readyHeading: ["email.ready_heading", form.readyHeading],
    readyButton: ["email.ready_button", form.readyButton],
    askHeading: ["email.ask_heading", form.askHeading],
    askButton: ["email.ask_button", form.askButton],
    publicUrl: ["email.public_url", form.publicUrl],
    when: ["email.when", form.when],
    day: ["email.day", form.day],
    audience: ["email.audience", form.audience],
    skipQuiet: ["email.skip_quiet", form.skipQuiet],
    media: ["email.media", form.media],
    oneOfEach: ["email.one_of_each", form.oneOfEach],
    readyCount: ["email.ready_count", Number(form.readyCount)],
    count: ["email.count", Number(form.count)],
    requestIn: ["email.request_in", form.requestIn],
    overseerrUrl: ["email.overseerr_url", form.overseerrUrl],
    style: ["email.style", form.style],
    buttonColor: ["email.button_color", form.buttonColor],
    imagePosition: ["email.image_position", form.imagePosition],
    imageUrl: ["email.image_url", form.imageUrl.trim()],
    requestButtonColor: ["email.request_button_color", form.requestButtonColor],
    imdbLinks: ["email.imdb_links", form.imdbLinks],
    kindLabels: ["email.kind_labels", form.kindLabels],
    descriptions: ["email.descriptions", form.descriptions],
    reasons: ["email.reasons", form.reasons],
    genres: ["email.genres", form.genres],
    heading: ["email.heading", form.heading],
    inboxLine: ["email.inbox_line", form.inboxLine],
    sendCron: ["email.send_cron", form.sendCron],
    closing: ["email.closing", form.closing],
    templateMode: ["email.template_mode", form.templateMode],
    template: ["email.template", form.template],
  };
  // The server checks a template whenever it is sent, so one with a mistake, kept in the form behind the Standard
  // look, would refuse every other change.
  const sent = (key: keyof typeof keys) =>
    form[key] !== saved[key] && (key !== "template" || form.templateMode === "own");
  return Object.fromEntries([
    ...(Object.keys(keys) as (keyof typeof keys)[]).filter(sent).map((key) => keys[key]),
    ...requestChanges("asked", form.asked, saved.asked),
    ...requestChanges("arrived", form.arrived, saved.arrived),
  ]) as Settings;
}

/** A refused save, with the setting called by its name on this page. */
export function named(error: unknown): unknown {
  if (!(error instanceof ApiError)) return error;
  return new ApiError(
    error.status,
    error.message
      .replace("email.public_url: ", "Web address of Shortlist ")
      .replace("email.overseerr_url: ", "Web address of Overseerr ")
      .replace("email.image_url: ", "Web address of this image ")
      // This refusal is a sentence of its own.
      .replace("email.send_cron: ", ""),
  );
}

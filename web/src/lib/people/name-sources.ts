/** Where a person's name can come from, as the server names each source (`services/people/names.py`). */
export const NAME_SOURCE_LABELS: Record<string, string> = {
  shown_name: "Name they see",
  nickname: "Nickname",
  tautulli: "Tautulli name",
  username: "Plex username",
};

/** `row.user_name` and `email.user_name`. */
export type NameChoice = "username" | "shortlist";

export const NAME_CHOICES: { value: NameChoice; label: string }[] = [
  { value: "username", label: "Plex username" },
  { value: "shortlist", label: "Name in Shortlist" },
];

export const OWNER_ORDER = ["nickname", "tautulli", "username"];

/** The order each choice stands for, for a page that shows it before any person is picked. */
export const CHOICE_ORDERS: Record<NameChoice, string[]> = {
  username: ["shown_name", "username"],
  shortlist: ["shown_name", ...OWNER_ORDER],
};

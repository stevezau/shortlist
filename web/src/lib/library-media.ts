/** The films-or-shows choice on the Library page. */
export type Media = "both" | "movie" | "show";

export const MEDIA_OPTIONS: { value: Media; label: string }[] = [
  { value: "both", label: "Films and shows" },
  { value: "movie", label: "Films" },
  { value: "show", label: "Shows" },
];

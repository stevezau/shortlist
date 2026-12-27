import type { EmailStatus } from "@/lib/types";

type Person = EmailStatus["people"][number];

/** The server's `wants_email`, for one person under "Who gets it". */
export function wantsEmail(audience: "nobody" | "chosen" | "everyone", chosen: boolean | null): boolean {
  if (chosen === false || audience === "nobody") return false;
  return audience === "everyone" || chosen === true;
}

/** Why no tick could send this person anything, or null. */
export function cannotGet(person: Person, addressesRead: boolean): string | null {
  if (person.restricted) return "Age limit on Plex";
  if (addressesRead && !person.address) return "No email address";
  return null;
}

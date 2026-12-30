import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect } from "vitest";

type Words = Record<string, unknown> & { titles: { title: string; year: number }[]; ready?: { title: string; year: number }[] };

/** A stand-in for the email the server draws: every word of a made-up preview, so a test can look for one. */
export function withHtml<T extends Words>(preview: T): T & { html: string } {
  const words = Object.values(preview).filter((value) => typeof value === "string" && value);
  const titles = [...preview.titles, ...(preview.ready ?? [])].map((title) => `${title.title} (${title.year})`);
  return { ...preview, html: [...words, ...titles].map((line) => `<p>${line}</p>`).join("") };
}

const email = () => screen.queryByTitle(/^The email: /)?.getAttribute("srcdoc") ?? "";

/** Waits until the email on the page holds `words`. */
export const emailShows = (words: string) => waitFor(() => expect(email()).toContain(`<p>${words}</p>`));

export const emailLacks = (words: string) => expect(email()).not.toContain(words);

/** Goes to one of the email form's tabs, once the status has said which to open on. */
export const openTab = async (name: "What’s in it" | "Words" | "Look" | "Sending") =>
  userEvent.click(await screen.findByRole("tab", { name }));

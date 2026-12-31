import { useState } from "react";

import { Button } from "@/components/ui/button";
import { LIBRARY_BOX_ID } from "@/lib/library-titles";

const READ_KEY = "shortlist.library.intro-read";

function wasRead(): boolean {
  try {
    return localStorage.getItem(READ_KEY) === "1";
  } catch {
    return false;
  }
}

const PARTS = [
  { title: "Shortlist uses it", line: "to pick titles for people’s rows and find similar ones." },
  { title: "You can use it", line: "to search by story, person or mood as well as by title." },
  {
    title: "What leaves your server",
    line: "Search runs on your server. Your AI gets something only if you let it help with searches, search for one person or press Look further with AI.",
  },
];

/** What the page is for, until it has been read once. */
export function LibraryIntro() {
  const [read, setRead] = useState(wasRead);
  if (read) return null;
  const close = () => {
    setRead(true);
    try {
      localStorage.setItem(READ_KEY, "1");
    } catch {
      // Without storage it comes back next time.
    }
    // The button is gone, so the keyboard goes on from the box under it.
    document.getElementById(LIBRARY_BOX_ID)?.focus();
  };
  return (
    <section aria-labelledby="library-intro" className="space-y-4 rounded-xl border bg-card p-4 sm:p-5">
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-4">
          <h2 id="library-intro" className="text-lg font-semibold">
            What is this page?
          </h2>
          <Button type="button" variant="outline" size="sm" className="shrink-0" onClick={close}>
            Got it
          </Button>
        </div>
        <p className="max-w-3xl text-sm">
          Shortlist keeps its own searchable copy of your Plex libraries: titles, plots, genres, cast, directors and
          ratings. It also works out what each title is about, so it can tell which ones are alike.
        </p>
      </div>
      <dl className="grid gap-4 text-sm sm:grid-cols-3">
        {PARTS.map((part) => (
          <div key={part.title}>
            <dt className="font-medium">{part.title}</dt>
            <dd className="text-muted-foreground">{part.line}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

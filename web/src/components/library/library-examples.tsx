import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { readQuery } from "@/lib/library-query";
import { queryKeys, useLibraryStatus } from "@/lib/queries";
import { DOCS_LIBRARY_SEARCH_URL } from "@/lib/support";
import type { LibraryFilterOptions } from "@/lib/types";

/** One of each kind of search: by what a title is about, by its facts, and by who is in it. */
const BY_DESCRIPTION = "people stranded in space";
const EXAMPLES = ["sci-fi rated above 7", "Tom Hanks"];

const FOR_A_PERSON = [
  "Something like what they watched this week",
  "Good titles they have probably missed",
  "Something short and funny",
];

/** What can be typed, where the results will be. */
export function Examples({
  ready,
  media,
  options,
  sent,
  onPick,
}: {
  ready: boolean;
  media: "movie" | "show" | null;
  options: LibraryFilterOptions | undefined;
  /** What is typed goes to the owner's AI. */
  sent: boolean;
  onPick: (example: string) => void;
}) {
  const status = useLibraryStatus(true, () => false).data;
  // Any first year matches every dated title, best IMDb score first: a title to say "like" about that is held.
  const best = useQuery({
    queryKey: queryKeys.libraryFound("example", media, {}),
    queryFn: () => api.searchLibraryTitles("", media, { year_from: 1850 }),
    enabled: (status?.titles ?? 0) > 0,
  });
  if (!status || status.titles === 0) return null;
  // Only a name that reads back as a name: digits and punctuation can be taken for a filter or a second part.
  const known = best.data?.found.find(
    ({ title }) =>
      /^[\p{L} ]{2,30}$/u.test(title) &&
      Object.keys(readQuery(`like ${title}`, options ?? { genres: [], age_ratings: [], countries: [] }).filters)
        .length === 0,
  );
  const examples = [
    ...(status.enabled && status.ready > 0 ? [BY_DESCRIPTION] : []),
    ...EXAMPLES,
    // Last: it arrives after the rest, and the other buttons must not move under a press.
    ...(known ? [`like ${known.title}`] : []),
  ];
  return (
    <div className="space-y-3 pt-2">
      <p className="text-sm text-muted-foreground">
        Search in your own words. Say “like” and a title, or “but not” and a title, genre or person. Try one of these:
      </p>
      <Offered examples={examples} ready={ready} onPick={onPick} />
      <p className="text-sm text-muted-foreground">
        {!sent && "Nothing leaves your server. "}
        <a
          href={DOCS_LIBRARY_SEARCH_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          How search works
        </a>
      </p>
    </div>
  );
}

/** What can be asked for a person. */
export function ExamplesForPerson({ ready, onPick }: { ready: boolean; onPick: (example: string) => void }) {
  return (
    <div className="space-y-3 pt-2">
      <p className="text-sm text-muted-foreground">Say what they are in the mood for, or try one of these:</p>
      <Offered examples={FOR_A_PERSON} ready={ready} onPick={onPick} />
    </div>
  );
}

function Offered({
  examples,
  ready,
  onPick,
}: {
  examples: string[];
  ready: boolean;
  onPick: (example: string) => void;
}) {
  return (
    <ul aria-label="Examples" className="flex flex-wrap gap-2">
      {examples.map((example) => (
        <li key={example} className="min-w-0">
          <Button
            type="button"
            variant="outline"
            disabled={!ready}
            className="h-auto min-h-9 whitespace-normal text-left font-normal"
            onClick={() => onPick(example)}
          >
            {example}
          </Button>
        </li>
      ))}
    </ul>
  );
}

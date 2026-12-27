import { ChevronRight } from "lucide-react";

import { LibrarySearch } from "@/components/library/library-search";
import { LibraryStatusLines } from "@/components/library/library-status";
import { PageHeader } from "@/components/page-header";
import { DOCS_LIBRARY_SEARCH_URL } from "@/lib/support";

/** `/library`: search your own library, and see whether Shortlist's copy is up to date. */
export function LibraryPage() {
  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <PageHeader
          title="Library"
          subtitle="Shortlist keeps its own copy of your Plex library and keeps it up to date. Search it by title or by description."
          className="mb-0"
        />
        <details className="group text-sm text-muted-foreground">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              aria-hidden="true"
              className="size-4 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none"
            />
            How search works
          </summary>
          <div className="max-w-prose space-y-1 pt-2">
            <p>Each title’s plot, genres, director and main cast are turned into numbers on this server.</p>
            <p>A description is turned into numbers too, so it can find titles that mean the same thing.</p>
            <p>Nothing is sent out.</p>
            <a
              href={DOCS_LIBRARY_SEARCH_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-block underline underline-offset-4 hover:text-foreground"
            >
              Read more
            </a>
          </div>
        </details>
      </div>
      <LibraryStatusLines />
      <LibrarySearch />
    </div>
  );
}

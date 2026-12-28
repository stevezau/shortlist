import { LibraryHeader } from "@/components/library/library-header";
import { LibrarySearch } from "@/components/library/library-search";

/** `/library`: search your own library, and see whether Shortlist's copy is up to date. */
export function LibraryPage() {
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <LibrarySearch />
    </div>
  );
}

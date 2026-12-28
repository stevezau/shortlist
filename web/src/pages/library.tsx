import { LibraryHeader } from "@/components/library/library-header";
import { LibrarySearch } from "@/components/library/library-search";

/** `/library`: search your own library, and see when it was last checked. */
export function LibraryPage() {
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <LibrarySearch />
    </div>
  );
}

import { Navigate, useLocation, useSearchParams } from "react-router";

import { LibraryHeader } from "@/components/library/library-header";
import { LibraryIntro } from "@/components/library/library-intro";
import { LibrarySearch } from "@/components/library/library-search";
import { parseLike } from "@/lib/library-titles";

/** The address of the old Similar titles tab, as the search that does its job now. */
function fromSimilar(params: URLSearchParams): string {
  const out = new URLSearchParams(params);
  for (const key of ["tab", "title", "to", "as"]) out.delete(key);
  const to = params.get("to");
  if (to && parseLike(to)) {
    out.set("like", to);
    out.set("of", params.get("as") ?? "this title");
  } else if (params.get("title")) {
    out.set("q", params.get("title") ?? "");
  }
  return out.toString();
}

/** `/library`: find titles in your own library, by searching it or by asking an AI to pick from it. */
export function LibraryPage() {
  const [params] = useSearchParams();
  const { state } = useLocation();
  if (params.get("tab") === "similar") {
    return <Navigate to={{ search: fromSimilar(params) }} state={state} replace />;
  }
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <LibraryIntro />
      <LibrarySearch />
    </div>
  );
}

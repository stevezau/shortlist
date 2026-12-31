import { Navigate, useLocation, useSearchParams } from "react-router";

import { LibraryHeader } from "@/components/library/library-header";
import { LibraryIntro } from "@/components/library/library-intro";
import { LibrarySearch } from "@/components/library/library-search";
import { FILTER_KEYS } from "@/lib/library-filters";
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

/** The address of the old Let AI pick screen, as the same request in the one box. */
function fromLetAiPick(params: URLSearchParams): string {
  const out = new URLSearchParams(params);
  for (const key of ["tab", "ask"]) out.delete(key);
  const request = params.get("ask");
  if (request) {
    // It says the filters already.
    for (const key of ["say", ...FILTER_KEYS]) if (key !== "sort") out.delete(key);
    out.set("q", request);
  }
  return out.toString();
}

/** `/library`: find titles in your own library, for anyone or for one person. */
export function LibraryPage() {
  const [params] = useSearchParams();
  const { state } = useLocation();
  if (params.get("tab") === "similar") {
    return <Navigate to={{ search: fromSimilar(params) }} state={state} replace />;
  }
  if (params.get("tab") === "ai") {
    return <Navigate to={{ search: fromLetAiPick(params) }} state={state} replace />;
  }
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <LibraryIntro />
      <LibrarySearch />
    </div>
  );
}

import { useLocation, useSearchParams } from "react-router";

import { LetAiPick } from "@/components/library/let-ai-pick";
import { LibraryHeader } from "@/components/library/library-header";
import { LibraryIntro } from "@/components/library/library-intro";
import { LibrarySearch } from "@/components/library/library-search";
import { SimilarTitles } from "@/components/library/similar-titles";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { searchAsRequest } from "@/lib/library-query";

const TABS = [
  { value: "search", label: "Search" },
  { value: "similar", label: "Similar titles" },
  { value: "ai", label: "Let AI pick" },
] as const;

/** `/library`: find titles in your own library, by searching it, from one you know, or by asking an AI to pick from it. */
export function LibraryPage() {
  const [params, setParams] = useSearchParams();
  const { state } = useLocation();
  const tab = TABS.find(({ value }) => value === params.get("tab"))?.value ?? "search";
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <LibraryIntro />
      <Tabs
        id="library"
        ariaLabel="Ways to find titles"
        value={tab}
        options={TABS}
        onChange={(next) =>
          setParams(
            (current) => {
              const out = new URLSearchParams(current);
              if (next === "search") out.delete("tab");
              else out.set("tab", next);
              if (next !== "ai") return out;
              // What was searched for is a start on what to ask.
              if (!out.has("ask")) out.set("ask", searchAsRequest(out));
              if (!out.get("ask")) out.delete("ask");
              return out;
            },
            { state },
          )
        }
      />
      <TabPanel id="library" value={tab}>
        {tab === "ai" ? <LetAiPick /> : tab === "similar" ? <SimilarTitles /> : <LibrarySearch />}
      </TabPanel>
    </div>
  );
}

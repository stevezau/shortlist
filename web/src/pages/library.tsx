import { useLocation, useSearchParams } from "react-router";

import { LetAiPick } from "@/components/library/let-ai-pick";
import { LibraryHeader } from "@/components/library/library-header";
import { LibrarySearch } from "@/components/library/library-search";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { searchAsRequest } from "@/lib/library-query";

const TABS = [
  { value: "search", label: "Search" },
  { value: "ai", label: "Let AI pick" },
] as const;

/** `/library`: find titles in your own library, by searching it or by asking an AI to pick from it. */
export function LibraryPage() {
  const [params, setParams] = useSearchParams();
  const { state } = useLocation();
  const tab = params.get("tab") === "ai" ? "ai" : "search";
  return (
    <div className="space-y-6">
      <LibraryHeader />
      <Tabs
        id="library"
        ariaLabel="Ways to find titles"
        value={tab}
        options={TABS}
        onChange={(next) =>
          setParams(
            (current) => {
              const out = new URLSearchParams(current);
              if (next !== "ai") {
                out.delete("tab");
                return out;
              }
              out.set("tab", "ai");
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
        {tab === "ai" ? <LetAiPick /> : <LibrarySearch />}
      </TabPanel>
    </div>
  );
}

import { useState } from "react";
import { useSearchParams } from "react-router";

import { LibrarySearch } from "@/components/library/library-search";
import { LibraryStatusLines } from "@/components/library/library-status";
import { TryRow } from "@/components/library/try-row";
import { PageHeader } from "@/components/page-header";
import { TabPanel, Tabs } from "@/components/ui/tabs";

const TABS = [
  { value: "search", label: "Search" },
  { value: "try", label: "Try an AI row" },
] as const;

/** `/library`: search your own library, try an AI row, and see whether Shortlist's copy is up to date. */
export function LibraryPage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "try" ? "try" : "search";
  // Kept mounted once opened, so a list being made or just made survives a look at the other tab.
  const [tried, setTried] = useState(tab === "try");
  if (tab === "try" && !tried) setTried(true);

  return (
    <div className="space-y-5">
      <PageHeader title="Library" subtitle="Search what’s on your server, or try out an AI row." className="mb-0" />
      <LibraryStatusLines />
      <Tabs
        id="library"
        ariaLabel="Library"
        value={tab}
        options={TABS}
        onChange={(value) =>
          setParams((current) => {
            const next = new URLSearchParams(current);
            if (value === "try") next.set("tab", "try");
            else next.delete("tab");
            return next;
          })
        }
      />
      <TabPanel id="library" value="search" hidden={tab !== "search"}>
        {tab === "search" && <LibrarySearch />}
      </TabPanel>
      <TabPanel id="library" value="try" hidden={tab !== "try"}>
        {tried && <TryRow />}
      </TabPanel>
    </div>
  );
}

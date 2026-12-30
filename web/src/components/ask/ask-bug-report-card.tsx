import { ExternalLink, Search } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { AskBugReport } from "@/lib/api";
import { useVersion } from "@/lib/queries";
import { SECURITY_POLICY_URL, similarReportsUrl, writtenBugReportUrl } from "@/lib/support";

const PARTS = [
  { key: "what_happened", label: "What happened", rows: 5 },
  { key: "expected", label: "What you expected", rows: 3 },
  { key: "error", label: "The error", rows: 3 },
] as const;

/** A bug report Ask Shortlist wrote, to read, change and post on GitHub. It sends nothing itself. */
export function AskBugReportCard({ report }: { report: AskBugReport }) {
  const [written, setWritten] = useState(report);
  const [open, setOpen] = useState(false);
  const version = useVersion();
  const id = useId();
  const set = (values: Partial<AskBugReport>) => setWritten((current) => ({ ...current, ...values }));
  return (
    <Card>
      <CardHeader className="space-y-2 p-4">
        <h3 className="text-xs font-medium text-muted-foreground">Bug report, ready to check</h3>
        <p className="text-sm font-semibold [overflow-wrap:anywhere]">{written.title}</p>
      </CardHeader>
      <CardContent className="space-y-4 p-4 pt-0">
        {open ? (
          <div className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor={`${id}-title`}>Title</Label>
              <Input
                id={`${id}-title`}
                maxLength={120}
                value={written.title}
                onChange={(event) => set({ title: event.target.value })}
              />
            </div>
            {PARTS.map(({ key, label, rows }) => (
              <div key={key} className="space-y-1.5">
                <Label htmlFor={`${id}-${key}`}>{label}</Label>
                <Textarea
                  id={`${id}-${key}`}
                  rows={rows}
                  maxLength={1500}
                  value={written[key]}
                  onChange={(event) => set({ [key]: event.target.value })}
                />
              </div>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">
            It says what happened, what you expected and your version{written.error && ", with the error"}. Names,
            addresses and keys are taken out. GitHub shows it to everyone, so read it before you open it there.
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Close the report" : "Read and edit"}
          </Button>
          <Button variant="outline" size="sm" asChild>
            <a href={similarReportsUrl(written.title)} target="_blank" rel="noopener noreferrer">
              <Search aria-hidden="true" />
              See if it’s already reported
            </a>
          </Button>
          <Button size="sm" asChild>
            <a href={writtenBugReportUrl(written, version.data)} target="_blank" rel="noopener noreferrer">
              <ExternalLink aria-hidden="true" />
              Open on GitHub
            </a>
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">Nothing is posted until you press Submit on GitHub.</p>
        <p className="text-xs text-muted-foreground">
          Can someone see a row or data that isn’t theirs?{" "}
          <a
            href={SECURITY_POLICY_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium text-foreground underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            Report it privately
          </a>{" "}
          instead.
        </p>
      </CardContent>
    </Card>
  );
}

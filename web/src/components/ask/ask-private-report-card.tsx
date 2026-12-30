import { Lock } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { SECURITY_POLICY_URL } from "@/lib/support";

/** Where a privacy or security problem goes. Shown in place of a bug report, which everyone can read. */
export function AskPrivateReportCard() {
  return (
    <Card>
      <CardHeader className="space-y-2 p-4">
        <h3 className="text-xs font-medium text-muted-foreground">Private report</h3>
        <p className="text-sm font-semibold">Tell the maintainer without posting it in public</p>
      </CardHeader>
      <CardContent className="space-y-4 p-4 pt-0">
        <p className="text-sm text-muted-foreground">
          Only the maintainer can read it. Say who can see what, and which version of Shortlist you run.
        </p>
        <Button size="sm" asChild>
          <a href={SECURITY_POLICY_URL} target="_blank" rel="noopener noreferrer">
            <Lock aria-hidden="true" />
            Report it privately
          </a>
        </Button>
      </CardContent>
    </Card>
  );
}

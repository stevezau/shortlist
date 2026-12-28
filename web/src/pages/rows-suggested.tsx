import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { PageHeader } from "@/components/page-header";
import { RowWizard } from "@/components/rows/wizard/row-wizard";
import type { WizardAnswers } from "@/lib/rows/row-wizard";

/** "Choose your rows" for a server that is already set up. */
export function RowsSuggestedPage() {
  const navigate = useNavigate();
  const [answers, setAnswers] = useState<WizardAnswers>({});

  return (
    <div className="space-y-4">
      <PageHeader
        title={
          <>
            <Link to="/rows" className="font-normal text-muted-foreground hover:text-foreground">
              Rows
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            Choose your rows
          </>
        }
        subtitle="Answer two questions and see real titles before anything goes on Plex."
        className="mb-2"
      />
      <RowWizard
        answers={answers}
        onAnswers={setAnswers}
        onDone={(runId) => void navigate(runId === null ? "/rows" : `/runs/${runId}`)}
      />
    </div>
  );
}

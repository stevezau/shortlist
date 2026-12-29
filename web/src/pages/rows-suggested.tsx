import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { AI_ITEM } from "@/components/guide/guide-items";
import { PageHeader } from "@/components/page-header";
import { RowIdeas, RowIdeasOffer } from "@/components/rows/ideas/row-ideas";
import { RowWizard } from "@/components/rows/wizard/row-wizard";
import { aiAccess, useAgentStatus } from "@/lib/rows/agent";
import type { WizardAnswers } from "@/lib/rows/row-wizard";

/** "Choose your rows" for a server that is already set up. */
export function RowsSuggestedPage() {
  const navigate = useNavigate();
  const [answers, setAnswers] = useState<WizardAnswers>({});
  // Nothing about ideas until it is known whether there is an AI, and nothing when that can't be read.
  const status = useAgentStatus().data;
  const withAi = status !== undefined && aiAccess(status) !== "none";

  return (
    <div className="space-y-6">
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
        subtitle={
          withAi
            ? "Get ideas from your AI, or answer two questions. You see real titles before anything goes on Plex."
            : "Answer two questions and see real titles before anything goes on Plex."
        }
        className="mb-0"
      />
      {status && !withAi && <RowIdeasOffer to={AI_ITEM.to} />}
      {withAi && (
        <>
          <RowIdeas status={status} />
          <h2 className="pt-2 text-lg font-semibold">Or answer two questions</h2>
        </>
      )}
      <RowWizard
        answers={answers}
        onAnswers={setAnswers}
        onDone={(runId) => void navigate(runId === null ? "/rows" : `/runs/${runId}`)}
      />
    </div>
  );
}

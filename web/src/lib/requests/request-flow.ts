/**
 * What will actually happen to a title tonight, in one plain sentence.
 *
 * On the Overseerr route a title can be stopped in two places — Shortlist's own inbox and Overseerr's
 * approval queue — and which ones apply is decided by three settings that are nowhere near each
 * other on the page: the auto-send toggle, the two auto-send bars against the guardrails, and the
 * permissions of the account requests are filed as. Working that out in your head is the actual UX
 * problem; nothing was WRONG, it just could not be read.
 *
 * So the screen answers it instead. This is a pure function of those inputs, which is what lets the
 * summary be tested exhaustively rather than eyeballed.
 */

interface RequestFlowInput {
  /** Requests route through Overseerr rather than straight to Radarr/Sonarr. */
  viaSeerr: boolean;
  /** The strongest titles go out on their own, rather than every title waiting for approval. */
  autoSend: boolean;
  /** True when the auto-send bars are no higher than the guardrails, so everything qualifying goes. */
  everythingAutoSends: boolean;
  /**
   * Whether the chosen Overseerr account's requests skip Overseerr's approval queue.
   *
   * Three-valued, not two: an account can auto-approve films and not shows, and collapsing that to
   * a boolean made the card say "films will be approved automatically, while shows wait" while the
   * summary two blocks below said everything was filed for review — one screen contradicting
   * itself. `null` means not knowable yet (list still loading, instance unreachable), and the
   * summary then states what is certain and stays quiet about approval.
   */
  seerrApproves: "all" | "none" | "partial" | null;
  /**
   * The run's hard cap on titles sent without asking. Everything qualifying beyond it waits in the
   * inbox with reason "over your per-run limit of N" — so a summary promising "nothing waits
   * here" is false for any run that surfaces more than N titles, which at the default of 5 is most
   * of them.
   */
  maxPerRun: number;
}

interface RequestFlow {
  /** The sentence. Always present, always true of the current settings. */
  summary: string;
  /**
   * Set only when the settings make you approve the SAME title twice — once here, once in Overseerr.
   * Not an error: it is a legitimate (if rarely wanted) choice, so it is named rather than blocked.
   */
  doubleApproval?: string;
}

const WAITS = "waits on the Requests page for your yes";

export function describeRequestFlow(input: RequestFlowInput): RequestFlow {
  const { viaSeerr, autoSend, everythingAutoSends, seerrApproves, maxPerRun } =
    input;

  // What goes without asking, ending at the per-run cap: the overflow waits whatever the bars say.
  const sentWithoutAsking = (destination: string) =>
    `Titles that clear the higher numbers on the Which titles page ${destination} as soon as a run finds them, up to ${maxPerRun} per run. The rest wait on the Requests page.`;

  if (!viaSeerr) {
    // The Arr route has only ever had one gate, so there is nothing to disentangle.
    if (!autoSend)
      return {
        summary: `Every title that clears your rules ${WAITS}. Nothing is sent to Radarr or Sonarr without you.`,
      };
    return {
      summary: everythingAutoSends
        ? `Your numbers match your rules, so titles that clear them go to Radarr or Sonarr as soon as a run finds them, up to ${maxPerRun} per run. The rest wait on the Requests page.`
        : sentWithoutAsking("go to Radarr or Sonarr"),
    };
  }

  // Overseerr route. What "sent" means here depends entirely on the account it is filed as, which is
  // a fact "send" glosses over by meaning "added to your library".
  //
  // Two forms, because these phrases complete sentences with different subjects — "Titles that clear
  // the bars ..." against "once you approve it, it ...". One form for both produced
  // "Titles ... goes ... and is approved", which is the sort of thing that makes a screen feel
  // machine-written.
  const landsIn =
    seerrApproves === null
      ? "goes to Overseerr"
      : seerrApproves === "all"
        ? "goes to Overseerr, is approved automatically and starts downloading"
        : seerrApproves === "partial"
          ? "goes to Overseerr, where films are approved automatically and shows wait for your yes"
          : "is filed in Overseerr for you to approve there";
  const landsInPlural =
    seerrApproves === null
      ? "go to Overseerr"
      : seerrApproves === "all"
        ? "go to Overseerr, are approved automatically and start downloading"
        : seerrApproves === "partial"
          ? "go to Overseerr, where films are approved automatically and shows wait for your yes"
          : "are filed in Overseerr for you to approve there";

  if (!autoSend) {
    const summary = `Every title that clears your rules ${WAITS}. Nothing reaches Overseerr until you approve it. Once you do, it ${landsIn}.`;
    return seerrApproves === "none"
      ? {
          summary,
          doubleApproval:
            "You will approve each title twice (on the Requests page and in Overseerr). Choose to request the strongest ones and match those numbers to your rules under Which titles, or pick an account under Download options that approves automatically.",
        }
      : { summary };
  }

  if (everythingAutoSends) {
    // The setup that is possible today but undiscoverable: bars at the guardrails means Shortlist
    // stops deciding altogether and Overseerr becomes the only gate.
    // "…up to N per run", never "nothing waits here". `max_per_run` queues the overflow whatever the
    // bars say — measured against the real engine, a run surfacing 12 qualifying titles at the
    // default cap of 5 left SEVEN waiting, each with reason "over your per-run limit of 5", under
    // a sentence promising the inbox would be empty.
    return {
      summary: `Your numbers match your rules, so every qualifying title ${landsIn}, up to ${maxPerRun} per run. The rest wait on the Requests page.`,
    };
  }

  const summary = sentWithoutAsking(landsInPlural);
  return seerrApproves === "none"
    ? {
        summary,
        doubleApproval:
          "Titles that wait on the Requests page need approving again in Overseerr. To approve once, match the numbers under Which titles to your rules.",
      }
    : { summary };
}

/**
 * Do the auto-send bars let everything through?
 *
 * "No higher than", not "equal to": a bar BELOW the guardrail is just as inert as one that matches
 * it, and an owner who dragged it to zero to mean "send everything" would otherwise be told their
 * titles wait somewhere they do not.
 */
export function autoSendBarsMatchGuardrails(bars: {
  autoMinDemand: number;
  autoMinRating: number;
  minDemand: number;
  minRating: number;
}): boolean {
  return (
    bars.autoMinDemand <= bars.minDemand && bars.autoMinRating <= bars.minRating
  );
}

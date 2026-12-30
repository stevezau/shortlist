import { ExternalLink, Loader2 } from "lucide-react";
import { useState, type ComponentProps, type ReactNode } from "react";

import { CopyButton } from "@/components/copy-button";
import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { ProgressBar } from "@/components/ui/progress-bar";
import { planWords, signInUnderWay } from "@/lib/plans";
import { usePlanSignIn } from "@/lib/queries";
import type { PlanChoice, Plans, PlanSignIn as SignIn } from "@/lib/types";

import { PasteBackForm } from "./paste-back-form";

/** Choosing one of the plans and signing in to it. The server runs the sign-in, so leaving the page loses nothing. */
export function PlanSignIn({
  plans,
  replaces,
  onBegin,
  onCancel,
}: {
  plans: Plans;
  /** The AI in use, and its plan's id when it is one. */
  replaces?: { name: string; planId?: string };
  onBegin: () => void;
  onCancel: () => void;
}) {
  const { choices, plan } = plans;
  // One that made the plan on show is over.
  const signIn = plans.sign_in?.phase === "done" && plans.sign_in.id === plan?.id ? null : plans.sign_in;
  const ended = plan && !plan.connected ? plan.id : undefined;
  const [picked, setPicked] = useState<string>();
  const { start, paste, cancel } = usePlanSignIn();

  // Two ways to sign in to one plan are one choice.
  const planOf = (id: string | undefined) => choices.find((one) => one.id === id)?.other_way_to || id;
  const shown = planOf(picked ?? signIn?.id ?? ended);
  const choice = choices.find(({ id }) => id === shown);
  const otherWay = choices.find((one) => one.other_way_to === shown);
  const mine = signIn && planOf(signIn.id) === shown ? signIn : null;
  const begin = (planId: string) => {
    setPicked(planId);
    onBegin();
    paste.reset();
    start.mutate(planId);
  };

  return (
    <div className="space-y-4">
      <Segmented
        legend="Which plan do you have?"
        value={shown ?? null}
        options={choices
          .filter(({ id, other_way_to }) => !other_way_to && !(plan?.connected && planOf(plan.id) === id))
          .map(({ id, title, available }) => ({
            value: id,
            label: title,
            disabled: !available,
            reason: `${title} has no program for this kind of server.`,
          }))}
        onChange={(id) => {
          setPicked(id);
          onBegin();
          start.reset();
        }}
      />
      {choice &&
        (mine ? (
          <UnderWay
            choice={choices.find(({ id }) => id === mine.id) ?? choice}
            signIn={mine}
            paste={paste}
            onRestart={() => begin(mine.id)}
            onOtherWay={otherWay && mine.id !== otherWay.id ? () => begin(otherWay.id) : undefined}
            onCancel={() => {
              paste.reset();
              cancel.mutate();
              onCancel();
            }}
          />
        ) : (
          <Offer
            choice={choice}
            replaces={replaces && planOf(replaces.planId) !== choice.id ? replaces.name : undefined}
            starting={start.isPending}
            onContinue={() => begin(choice.id)}
            onOtherWay={otherWay && (() => begin(otherWay.id))}
          />
        ))}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
    </div>
  );
}

function Offer({
  choice,
  replaces,
  starting,
  onContinue,
  onOtherWay,
}: {
  choice: PlanChoice;
  replaces?: string;
  starting: boolean;
  onContinue: () => void;
  /** Starts the plan's second way to sign in, if it has one. */
  onOtherWay?: () => void;
}) {
  const words = planWords(choice);
  return (
    <div className="max-w-prose space-y-3 text-sm">
      {words.note && <p className="text-muted-foreground">{words.note}</p>}
      <p className="text-muted-foreground">
        {words.company} gets titles, plots and your requests, how many people watched a title for ideas and rows that use
        it, and people’s names and what they watched when you ask about them.
      </p>
      <p>
        Shortlist will use your plan for all its AI except poster images, including lists for each person. That counts
        towards your plan’s limits, and the company can limit or suspend accounts it thinks are misused.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" loading={starting} onClick={onContinue}>
          Continue with {choice.title}
        </Button>
        {choice.download_mb > 0 && (
          <span className="text-muted-foreground">
            Downloads {words.programAbout ?? words.program ?? "its program"} first ({choice.download_mb} MB).
          </span>
        )}
      </div>
      {onOtherWay && (
        <Button type="button" variant="ghost" size="sm" disabled={starting} onClick={onOtherWay}>
          Sign in another way, with no download
        </Button>
      )}
      {replaces && <p className="text-muted-foreground">This replaces {replaces}.</p>}
    </div>
  );
}

function UnderWay({
  choice,
  signIn,
  paste: finish,
  onRestart,
  onOtherWay,
  onCancel,
}: {
  choice: PlanChoice;
  signIn: SignIn;
  paste: Finish;
  onRestart: () => void;
  /** Starts the plan's second way to sign in, if it has one. */
  onOtherWay?: () => void;
  onCancel: () => void;
}) {
  const { site, program = "its program", turnOn } = planWords(choice);
  const otherWay = onOtherWay && (
    <Button type="button" variant="ghost" size="sm" onClick={onOtherWay}>
      Sign in another way
    </Button>
  );

  if (signIn.phase === "failed") {
    return (
      <div className="space-y-3">
        <p role="alert" className="max-w-prose text-sm text-destructive-text">
          {signIn.message}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onRestart}>
            Start again
          </Button>
          {otherWay}
          <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      </div>
    );
  }
  if (signIn.phase === "waiting" && choice.id === "chatgpt") {
    return <ChatGptSteps signIn={signIn} finish={finish} onRestart={onRestart} onCancel={onCancel} />;
  }
  if (signIn.phase === "waiting" && choice.pastes_code) {
    return (
      <PasteBackForm
        name={site}
        url={signIn.url}
        finish={finish}
        onRestart={onRestart}
        onCancel={onCancel}
        label="Paste the code here."
        isWhole={(pasted) => !/\s/.test(pasted)}
      >
        {(open, paste) => (
          <ol className={STEPS}>
            <li className="space-y-2">
              <p>Sign in to {site} and allow access.</p>
              {open}
            </li>
            <li>Copy the whole code it shows you.</li>
            <li>{paste}</li>
          </ol>
        )}
      </PasteBackForm>
    );
  }
  return (
    <div className="space-y-3">
      {signIn.phase === "downloading" && (
        <div className="max-w-sm space-y-2">
          <Busy>
            Downloading {program}
            {signIn.percent > 0 && `, ${signIn.percent}%`}
          </Busy>
          <ProgressBar
            done={signIn.percent}
            total={signIn.percent > 0 ? 100 : undefined}
            label={`Downloading ${program}`}
          />
        </div>
      )}
      {signIn.phase === "opening" && <Busy>Opening the sign-in</Busy>}
      {signIn.phase === "waiting" && <CodeSteps site={site} program={program} turnOn={turnOn} signIn={signIn} />}
      {/* "done" until the page has read the plan it made. */}
      {(signIn.phase === "checking" || signIn.phase === "done") && <Busy>Checking it works</Busy>}
      {signInUnderWay(signIn) && signIn.phase !== "checking" && (
        <div className="flex flex-wrap gap-2">
          {otherWay}
          <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}
    </div>
  );
}

type Finish = ComponentProps<typeof PasteBackForm>["finish"];

const STEPS = "max-w-prose list-decimal space-y-3 pl-5 text-sm";

function Busy({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />
      <span>{children}</span>
    </p>
  );
}

/** The page asks for a code Shortlist already has, so there is nothing to bring back. */
function CodeSteps({
  site,
  program,
  turnOn,
  signIn,
}: {
  site: string;
  program: string;
  turnOn: ReturnType<typeof planWords>["turnOn"];
  signIn: SignIn;
}) {
  return (
    <>
      <ol className={STEPS}>
        {turnOn && (
          <li className="space-y-2">
            <p>{turnOn.text}</p>
            <Button asChild variant="outline" size="sm">
              <a href={turnOn.url} target="_blank" rel="noreferrer">
                Open security settings
                <ExternalLink aria-hidden="true" />
              </a>
            </Button>
          </li>
        )}
        <li className="space-y-2">
          <p>Copy this code.</p>
          <div className="flex flex-wrap items-center gap-3">
            <span className="rounded-md border bg-elevated px-3 py-1.5 font-mono text-lg tracking-widest">
              {signIn.code}
            </span>
            <CopyButton text={signIn.code} />
          </div>
        </li>
        <li className="space-y-2">
          <p>
            Sign in to {site}, enter the code if it asks for one, and allow access.
            {turnOn && ` It asks about ${program}, the program Shortlist signs in with.`}
          </p>
          <Button asChild variant="outline" size="sm">
            <a href={signIn.url} target="_blank" rel="noreferrer">
              Open {site}
              <ExternalLink aria-hidden="true" />
            </a>
          </Button>
        </li>
      </ol>
      <Busy>Waiting for you to finish on {site}</Busy>
    </>
  );
}

/** Where the sign-in page ends up, which the server names inside the link it made. */
function pasteAddress(url: string): string | null {
  try {
    return new URL(url).searchParams.get("redirect_uri");
  } catch {
    return null;
  }
}

/**
 * ChatGPT sends the owner to an address on their own computer, where nothing answers. It looks like a fault, so
 * the steps say so before ChatGPT opens.
 */
function ChatGptSteps({
  signIn,
  finish,
  onRestart,
  onCancel,
}: {
  signIn: SignIn;
  finish: Finish;
  onRestart: () => void;
  onCancel: () => void;
}) {
  const callback = pasteAddress(signIn.url);
  return (
    <PasteBackForm
      name="ChatGPT"
      url={signIn.url}
      finish={finish}
      onRestart={onRestart}
      onCancel={onCancel}
      label="Paste the address here within 10 minutes."
      placeholder={callback ? `${callback}?code=…` : undefined}
      isWhole={(pasted) => callback !== null && pasted.startsWith(`${callback}?`)}
    >
      {(open, paste) => (
        <ol className={STEPS}>
          <li className="space-y-2">
            <p>Sign in to ChatGPT and allow Shortlist.</p>
            {open}
          </li>
          <li>
            You land on a page that can’t load. That is expected, and you’re nearly done. Copy its whole address, which
            starts with <span className="[overflow-wrap:anywhere]">http://127.0.0.1</span>.
          </li>
          <li>{paste}</li>
        </ol>
      )}
    </PasteBackForm>
  );
}

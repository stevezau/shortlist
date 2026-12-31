import { type ReactNode, useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import type { RequestsFormState } from "@/components/settings/requests/use-requests-form";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { useCollections } from "@/lib/queries";
import { sendsAsks } from "@/lib/requests/watchlist-modes";
import { overseerrLine, restLine, strongestLine } from "@/lib/requests/without-asking";

/** The server's ceiling (`MAX_WATCHLIST_WEEKLY`). */
const MAX_WEEKLY = 50;

/** The Watchlist settings, saved as they change or held until the owner answers. */
type WatchlistChoice = Pick<WatchlistFormState, "form" | "set">;

const ASKED = [
  {
    mode: "send_suggested",
    label: "Only if Shortlist suggested it",
    hint: "To them or to anyone else, in the email or the row in Plex.",
  },
  { mode: "send_all", label: "Anything they add", hint: "" },
] as const;

/** One kind of title that may go out on its own: a tick box, and what it covers. */
function Kind({
  label,
  line,
  checked,
  onChange,
  children,
}: {
  label: string;
  line: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  children?: ReactNode;
}) {
  const lineId = useId();
  return (
    <div className="rounded-md border text-sm has-[[data-kind]:checked]:border-primary">
      <label className="flex cursor-pointer items-start gap-3 px-3 py-2.5">
        <input
          type="checkbox"
          data-kind
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
          aria-label={label}
          aria-describedby={lineId}
          className="mt-0.5 size-4 shrink-0 accent-primary"
        />
        <span>
          <span className="block font-medium">{label}</span>
          <span id={lineId} className="block text-muted-foreground">
            {line}
          </span>
        </span>
      </label>
      {children && <div className="space-y-4 px-3 pb-3 pl-10">{children}</div>}
    </div>
  );
}

/** Titles people ask for, and which of those may go. */
function Asked({ watchlist }: { watchlist: WatchlistChoice }) {
  const { form, set } = watchlist;
  const weeklyId = useId();
  const sends = sendsAsks(form.mode);
  return (
    <Kind
      label="Titles someone asks for"
      line="Titles already on a Watchlist when you tick this still wait for you."
      checked={sends}
      onChange={(checked) => set({ mode: checked ? "send_suggested" : "wait" })}
    >
      {sends && (
        <>
          <fieldset className="space-y-2">
            <legend className="sr-only">Which of the titles someone asks for</legend>
            {ASKED.map(({ mode, label, hint }) => (
              <label key={mode} className="flex cursor-pointer items-start gap-3">
                <input
                  type="radio"
                  name="watchlist-mode"
                  checked={form.mode === mode}
                  onChange={() => set({ mode })}
                  aria-label={label}
                  aria-describedby={hint ? `watchlist-${mode}-hint` : undefined}
                  className="mt-0.5 size-4 shrink-0 accent-primary"
                />
                <span>
                  <span className="block">{label}</span>
                  {hint && (
                    <span id={`watchlist-${mode}-hint`} className="block text-muted-foreground">
                      {hint}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </fieldset>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor={weeklyId}>At most</label>
            <NumberInput
              id={weeklyId}
              aria-label="Most titles a week for one person"
              min={1}
              max={MAX_WEEKLY}
              value={form.weekly}
              onCommit={(weekly) => set({ weekly })}
              className="w-20"
            />
            <span>a week for each person</span>
          </div>
        </>
      )}
    </Kind>
  );
}

/** "What downloads without asking you?", the one question that decides what the owner has to approve. */
export function WithoutAsking({
  requests,
  watchlist,
  autoSend,
  onAutoSend,
  children,
}: {
  requests: RequestsFormState;
  watchlist: WatchlistChoice;
  autoSend: boolean;
  onAutoSend: (autoSend: boolean) => void;
  /** Goes under "Titles Shortlist finds on its own". */
  children?: ReactNode;
}) {
  const { form, ratingLabel, viaSeerr, seerrApproves } = requests;
  const { mode } = watchlist.form;
  const overseerr = viaSeerr ? overseerrLine(seerrApproves) : "";
  const rows = useCollections().data ?? [];
  const sendingRows = autoSend ? 0 : rows.filter((row) => row.enabled && row.req_auto_send === true).length;
  return (
    <div className="space-y-3">
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">What downloads without asking you?</legend>
        {mode !== "off" && <Asked watchlist={watchlist} />}
        <Kind
          label="Titles Shortlist finds on its own"
          line={strongestLine(form, ratingLabel)}
          checked={autoSend}
          onChange={onAutoSend}
        >
          {children}
        </Kind>
      </fieldset>
      {sendingRows > 0 && (
        <p className="text-sm">
          {sendingRows === 1 ? "1 row has its own setting and sends" : `${sendingRows} rows have their own setting and send`}{" "}
          titles without asking you.
        </p>
      )}
      <p className="text-sm">{restLine(autoSend || sendsAsks(mode) || sendingRows > 0)}</p>
      {overseerr && <p className="text-sm text-muted-foreground">{overseerr}</p>}
    </div>
  );
}

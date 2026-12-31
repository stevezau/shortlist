import { ChoiceCard } from "@/components/ai/choice-card";
import { EMAIL_NAMES, type EmailKind, type Form } from "@/components/settings/email-form";
import { cn } from "@/lib/utils";

const ABOUT: Record<EmailKind, string> = {
  picks: "A few titles they’d like",
  asked: "When their request comes in",
  arrived: "When that title is in Plex",
};

/** Which of the three emails the page is showing, and whether each is on as the form stands. */
export function EmailChoice({
  form,
  value,
  onChange,
}: {
  form: Form;
  value: EmailKind;
  onChange: (kind: EmailKind) => void;
}) {
  const on: Record<EmailKind, boolean> = { picks: form.enabled, asked: form.asked.on, arrived: form.arrived.on };
  return (
    // Stacked at `md` too: two menus beside the page leave little room there.
    <div
      role="radiogroup"
      aria-label="Which email"
      className="grid gap-3 sm:grid-cols-3 md:grid-cols-1 lg:grid-cols-3"
    >
      {(Object.keys(ABOUT) as EmailKind[]).map((kind) => (
        <ChoiceCard
          key={kind}
          name="email-which"
          title={EMAIL_NAMES[kind]}
          description={ABOUT[kind]}
          tag={
            <span className={cn("text-sm", on[kind] ? "text-success" : "text-muted-foreground")}>
              {on[kind] ? "On" : "Off"}
            </span>
          }
          checked={value === kind}
          onChoose={() => onChange(kind)}
        />
      ))}
    </div>
  );
}

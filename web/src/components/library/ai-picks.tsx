import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { personName } from "@/lib/people/user-names";
import type { User } from "@/lib/types";

/** Said wherever a press starts the longer AI search with an AI that is paid for by use. */
export const MAY_COST = "It uses your AI provider, which may cost money.";

/** Who a search is for. For a person, the AI picks from what they watched. */
export function ForPerson({
  value,
  users,
  onChange,
}: {
  /** The id in the address, or null for anyone. */
  value: string | null;
  /** Undefined until they are read. */
  users: User[] | undefined;
  onChange: (id: string | null) => void;
}) {
  const id = useId();
  const unknown = value !== null && !users?.some((user) => String(user.id) === value);
  return (
    <div className="mr-1 flex items-center gap-2.5">
      <Label htmlFor={id}>For</Label>
      <Select id={id} className="w-36" value={value ?? ""} onChange={(event) => onChange(event.target.value || null)}>
        <option value="">Anyone</option>
        {unknown && <option value={value}>{users ? "Someone turned off or gone" : "Loading"}</option>}
        {users?.map((user) => (
          <option key={user.id} value={user.id}>
            {personName(user)}
          </option>
        ))}
      </Select>
    </div>
  );
}

/** The way on from results that miss. */
export function LookFurther({
  none,
  onPlan,
  onLook,
}: {
  /** Nothing matched. */
  none: boolean;
  onPlan: boolean;
  onLook: () => void;
}) {
  return (
    <section
      aria-label="Look further"
      className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-xl border bg-card p-4"
    >
      <div className="min-w-0 flex-1 basis-64">
        <p className="font-medium">{none ? "Your AI can look further" : "Not what you wanted?"}</p>
        <p className="text-sm text-muted-foreground">
          {none ? "It" : "Your AI"} searches your library for this and says why it chose each title. Takes a minute or two.
          {!onPlan && ` ${MAY_COST}`}
        </p>
      </div>
      <Button type="button" variant="outline" onClick={onLook}>
        Look further
      </Button>
    </section>
  );
}

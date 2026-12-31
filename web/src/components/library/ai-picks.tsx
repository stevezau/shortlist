import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { personName } from "@/lib/people/user-names";
import { MAY_COST } from "@/lib/rows/agent";
import type { User } from "@/lib/types";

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
export function LookFurther({ onPlan, onLook }: { onPlan: boolean; onLook: () => void }) {
  return (
    <div className="space-y-1 sm:max-w-xs lg:max-w-md">
      <Button type="button" variant="outline" onClick={onLook}>
        Look further with AI
      </Button>
      <p className="text-xs text-muted-foreground">
        Shows each step, and a reason for each title. Takes a minute or two.
        {!onPlan && ` ${MAY_COST}`}
      </p>
    </div>
  );
}

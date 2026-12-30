import { useId, useState, type FormEvent } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { basePath } from "@/lib/base-path";
import { useSaveAssistantAddress } from "@/lib/queries";

/** Who can connect at this address, when it isn't everyone. */
function reach(address: string): string | null {
  const typed = address.trim().toLowerCase();
  if (!typed.startsWith("http://")) return null;
  return /^http:\/\/(localhost|127\.|\[::1\])/.test(typed)
    ? "Only apps on this machine can connect at this address."
    : "Apps on your home network can connect with a key, which is sent without encryption. Claude and ChatGPT on the web need an https:// address.";
}

/** The address AI apps reach Shortlist at, starting from the one this browser has open. Saving it turns access on. */
export function AssistantAddressForm({
  address: current,
  onSaved,
  onCancel,
}: {
  /** The address in use, when this changes one. */
  address?: string;
  onSaved?: () => void;
  onCancel?: () => void;
}) {
  const id = useId();
  const [address, setAddress] = useState(current ?? `${window.location.origin}${basePath}`);
  const save = useSaveAssistantAddress();
  const hint = reach(address);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate(address, { onSuccess: onSaved });
  };

  return (
    <form onSubmit={submit} className="max-w-xl space-y-2">
      <Label htmlFor={id}>Shortlist’s address</Label>
      <div className="flex flex-wrap gap-2">
        <Input
          id={id}
          value={address}
          onChange={(event) => {
            setAddress(event.target.value);
            save.reset();
          }}
          className="min-w-0 flex-1 basis-60"
          inputMode="url"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          aria-describedby={hint ? `${id}-hint` : undefined}
        />
        <Button type="submit" loading={save.isPending} disabled={!address.trim()}>
          {current === undefined ? "Turn on" : "Save"}
        </Button>
        {onCancel && (
          <Button type="button" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
      {hint && (
        <p id={`${id}-hint`} className="text-sm text-muted-foreground">
          {hint}
        </p>
      )}
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that address. Try again." />}
    </form>
  );
}

/** What stands where the connections would be while access is off. */
export function TurnOnAssistants({ error, setByContainer }: { error: string | null; setByContainer: boolean }) {
  return (
    <div className="space-y-3">
      {error && (
        <p role="alert" className="text-sm text-destructive-text">
          {error}
        </p>
      )}
      {setByContainer ? (
        <p className="text-sm">Correct SHORTLIST_MCP_URL in the container settings, then restart Shortlist.</p>
      ) : (
        <AssistantAddressForm />
      )}
    </div>
  );
}

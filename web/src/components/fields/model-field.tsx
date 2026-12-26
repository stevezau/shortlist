import { useState } from "react";

import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";

const CUSTOM_MODEL = "__custom__";

/**
 * The AI curator "model" picker: a real dropdown of the provider's available models, plus a
 * "Custom…" option that reveals a free-text box — so the owner can pick a known model OR type any id
 * to override. The current value is always offered as an option so it is never hidden while the list
 * loads (or when it's a custom id the provider doesn't list). Shared by the settings card and the
 * setup wizard so both behave identically.
 */
export function ModelField({
  id,
  value,
  placeholder,
  models,
  loading,
  error,
  blankNote,
  onChange,
}: {
  id: string;
  value: string;
  placeholder?: string;
  models: string[];
  loading: boolean;
  /** A FAILED model list is not an empty one. Both callers threaded `loading` but not this, so a bad
   *  key or an unreachable provider rendered exactly like "loaded, no models to offer" — the owner
   *  saw "Sensible default" and no reason to suspect the credential they had just entered. */
  error?: boolean;
  /** What leaving it blank means, where that is not the provider's default model. */
  blankNote?: string;
  onChange: (value: string) => void;
}) {
  const [custom, setCustom] = useState(false);
  const options =
    value && !models.includes(value) ? [value, ...models] : models;
  return (
    <div className="space-y-2">
      <Select
        id={id}
        value={custom ? CUSTOM_MODEL : value}
        onChange={(e) => {
          const next = e.target.value;
          if (next === CUSTOM_MODEL) {
            setCustom(true);
          } else {
            setCustom(false);
            onChange(next);
          }
        }}
      >
        <option value="">
          {loading
            ? "Loading models…"
            : error
              ? "Couldn't list models"
              : blankNote
                ? "Not set"
                : "Sensible default"}
        </option>
        {options.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
        <option value={CUSTOM_MODEL}>Custom…</option>
      </Select>
      {error && !loading && (
        <p className="text-xs text-destructive-text" role="alert">
          Couldn&rsquo;t load the model list. Check the key and the URL. To enter
          one yourself, choose Custom… and type its name.
        </p>
      )}
      {custom && (
        <Input
          type="text"
          aria-label="Custom model id"
          // Focus the box the user just revealed by choosing "Custom…".
          autoFocus
          placeholder={placeholder ?? "e.g. claude-sonnet-5"}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      <p className="text-xs text-muted-foreground">
        Pick a model, or choose “Custom…” to type any model id.{" "}
        {blankNote ?? "Blank = a sensible default."}
      </p>
    </div>
  );
}

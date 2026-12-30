import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { AI_CHOICES, type AiChoice } from "@/lib/providers";

import { ChoiceCard } from "./choice-card";

const ORDER: (AiChoice | "none")[] = ["key", "openrouter", "plan", "server"];

/** Which AI, as setup and Settings both ask it. `children` is what the chosen one asks for. Setup also offers none. */
export function AiPicker({
  value,
  onChange,
  withNone = false,
  children,
}: {
  value: AiChoice | "none" | null;
  onChange: (choice: AiChoice | "none") => void;
  withNone?: boolean;
  children?: ReactNode;
}) {
  return (
    <fieldset className="min-w-0 space-y-3">
      <legend className="sr-only">Which AI to connect</legend>
      {(withNone ? [...ORDER, "none" as const] : ORDER).map((id) => (
        <ChoiceCard
          key={id}
          title={AI_CHOICES[id].title}
          description={AI_CHOICES[id].line}
          tag={id === "key" && <Badge variant="accent">Recommended</Badge>}
          checked={value === id}
          onChoose={() => onChange(id)}
        >
          {value === id && id !== "none" && children}
        </ChoiceCard>
      ))}
    </fieldset>
  );
}

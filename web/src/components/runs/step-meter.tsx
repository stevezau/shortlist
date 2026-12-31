import { RUN_STAGES, STAGE_LABELS, stepPosition } from "@/lib/runs/run-stages";
import { cn } from "@/lib/utils";

const SIZES = {
  sm: { meter: "gap-[3px]", segment: "h-1 w-3.5" },
  md: { meter: "gap-1", segment: "h-1.5 w-6" },
};

/** How far one person's build has got, one segment a step. The status line beside it says the same in words. */
export function StepMeter({ stage, size = "sm" }: { stage: string; size?: keyof typeof SIZES }) {
  const at = stage === "done" ? RUN_STAGES.length : stepPosition(stage);
  return (
    <span aria-hidden="true" className={cn("flex shrink-0", SIZES[size].meter)}>
      {RUN_STAGES.map((name, index) => (
        <span
          key={name}
          title={STAGE_LABELS[name]}
          className={cn(
            "rounded-full",
            SIZES[size].segment,
            index < at ? "bg-muted-foreground" : index === at ? "bg-primary motion-safe:animate-pulse" : "bg-border-strong",
          )}
        />
      ))}
    </span>
  );
}

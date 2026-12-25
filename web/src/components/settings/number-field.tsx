import { Input } from "@/components/ui/input";
import { useNumberBuffer } from "@/lib/use-number-buffer";

/** Keep incomplete typing local; only a committed, bounded number reaches autosave. */
export function SettingsNumberField({ value, onCommit, min, max, step = 1, ...props }: {
  value: number; onCommit: (value: number) => void; min: number; max: number; step?: number;
  id: string; className?: string;
}) {
  const buffer = useNumberBuffer(value, (typed) => {
    const number = Number(typed);
    if (typed.trim() !== "" && Number.isFinite(number)) onCommit(Math.min(max, Math.max(min, Math.round(number / step) * step)));
  });
  return <Input {...props} {...buffer} type="number" min={min} max={max} step={step} />;
}

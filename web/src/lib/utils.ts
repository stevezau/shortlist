import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** To one decimal, the precision of a rating; stepping by 0.1 in binary gives 7.300000000000001. */
export const oneDecimal = (n: number): number => Math.round(n * 10) / 10;

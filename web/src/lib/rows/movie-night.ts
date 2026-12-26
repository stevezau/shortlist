import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { MovieNightEndsInput, MovieNightInput, MovieNightPreviewInput } from "@/lib/types";

export const MOOD_MAX = 500;

export type Ends = MovieNightEndsInput["ends"];

export const ENDS_OPTIONS: { value: Ends; label: string }[] = [
  { value: "tonight", label: "Tonight" },
  { value: "sunday", label: "Sunday" },
  { value: "next_sunday", label: "Next Sunday" },
  { value: "date", label: "Another date" },
];

/** `YYYY-MM-DD` in the browser's zone, `days` from today: the limits of the date box. */
export function dayFromNow(days: number): string {
  const day = new Date();
  day.setDate(day.getDate() + days);
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}

export function usePreviewMovieNight() {
  return useMutation({ mutationFn: (body: MovieNightPreviewInput) => api.previewMovieNight(body) });
}

export function useCreateMovieNight() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: MovieNightInput) => api.createMovieNight(body),
    onSuccess: () => client.invalidateQueries({ queryKey: queryKeys.collections }),
  });
}

export function useSetMovieNightEnd() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: MovieNightEndsInput & { id: number }) => api.setMovieNightEnd(id, body),
    onSuccess: () => client.invalidateQueries({ queryKey: queryKeys.collections }),
  });
}

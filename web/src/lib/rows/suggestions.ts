import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Suggestions } from "@/lib/types";

const suggestionsKey = ["suggestions"] as const;

export function useSuggestions() {
  // Asked again on every visit: saving a row elsewhere can answer a suggestion.
  return useQuery({ queryKey: suggestionsKey, queryFn: () => api.getSuggestions(), refetchOnMount: "always" });
}

export function useCheckSuggestions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.checkSuggestions(),
    onSuccess: (found: Suggestions) => queryClient.setQueryData(suggestionsKey, found),
  });
}

/** Accept one. The rows are read again: turning one off or refreshing it weekly has already been saved. */
export function useAcceptSuggestion() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.acceptSuggestion(id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: suggestionsKey });
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    },
  });
}

export function useDeclineSuggestion() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.declineSuggestion(id),
    onSettled: () => queryClient.invalidateQueries({ queryKey: suggestionsKey }),
  });
}

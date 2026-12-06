"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getLatestAIAnalysis, triggerAIAnalysis } from "@/services/ai";

export const aiKeys = {
  latest: ["ai", "latest"] as const,
};

export function useLatestAIAnalysis() {
  return useQuery({
    queryKey: aiKeys.latest,
    queryFn: getLatestAIAnalysis,
    refetchInterval: 300_000,
    staleTime: 300_000 - 10_000,
    retry: 1,
  });
}

export function useTriggerAIAnalysis() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: triggerAIAnalysis,
    onSuccess: (data) => {
      queryClient.setQueryData(aiKeys.latest, data);
      queryClient.invalidateQueries({ queryKey: aiKeys.latest });
    },
  });
}

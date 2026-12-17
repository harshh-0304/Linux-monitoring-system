import apiClient, { apiCall } from "./api";
import type { AIAnalysis } from "@/types/ai";
import { mockAIAnalysis } from "@/lib/mock-data";

export async function getLatestAIAnalysis(): Promise<AIAnalysis> {
  return apiCall(
    async () => {
      const { data } = await apiClient.get<AIAnalysis>("/ai/latest");
      return data;
    },
    mockAIAnalysis
  );
}

export async function triggerAIAnalysis(): Promise<AIAnalysis> {
  return apiCall(
    async () => {
      const { data } = await apiClient.post<AIAnalysis>("/ai/analyze", undefined, {
        timeout: 35_000,
      });
      return data;
    },
    mockAIAnalysis
  );
}

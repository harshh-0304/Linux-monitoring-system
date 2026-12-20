import apiClient, { apiCall } from "./api";
import type { HealthCheck, ReadinessCheck } from "@/types/api";
import { mockHealthCheck, mockReadiness } from "@/lib/mock-data";

// ── GET / — Health check ──
export async function fetchHealthCheck(): Promise<HealthCheck> {
  return apiCall(
    async () => {
      const { data } = await apiClient.get<HealthCheck>("/", {
        timeout: 5_000,
      });
      return data;
    },
    mockHealthCheck
  );
}

// ── GET /readyz — Readiness check ──
export async function fetchReadiness(): Promise<ReadinessCheck> {
  return apiCall(
    async () => {
      const { data } = await apiClient.get<ReadinessCheck>("/readyz", {
        timeout: 5_000,
        validateStatus: (status) => status === 200 || status === 503,
      });
      return data;
    },
    mockReadiness
  );
}

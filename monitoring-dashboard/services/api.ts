import axios from "axios";
import { API_BASE_URL, USE_MOCK_DATA } from "@/lib/constants";
import type { ApiError } from "@/types/api";

const isServer = typeof window === "undefined";
const proxyBase = "/api";
const directBase = API_BASE_URL;

export const apiClient = axios.create({
  baseURL: isServer ? directBase : proxyBase,
  timeout: 15_000,
  headers: {
    "Content-Type": "application/json",
  },
});

apiClient.interceptors.request.use((config) => {
  if (isServer) {
    const serverKey = process.env.API_KEY?.trim();
    if (serverKey) {
      config.headers["X-API-Key"] = serverKey;
    }
  }
  return config;
});

export function extractApiErrorMessage(raw: unknown): string {
  if (typeof raw === "string" && raw.trim()) {
    return raw.trim();
  }
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    if ("detail" in obj) {
      const detail = (raw as ApiError).detail;
      if (typeof detail === "string" && detail.trim()) {
        return detail;
      }
      if (Array.isArray(detail) && detail[0]?.msg) {
        return detail[0].msg;
      }
    }
    if (typeof obj.message === "string" && obj.message.trim()) {
      return obj.message.trim();
    }
    if (typeof obj.summary === "string" && obj.summary.trim()) {
      return obj.summary.trim();
    }
    if (Array.isArray(obj.issues) && obj.issues.length > 0) {
      const joined = obj.issues
        .filter((i): i is string => typeof i === "string" && i.trim().length > 0)
        .join("; ");
      if (joined) return joined;
    }
  }
  return "An unexpected error occurred";
}

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response) {
      return Promise.reject(new Error(extractApiErrorMessage(error.response.data)));
    }
    if (error?.code === "ECONNABORTED") {
      return Promise.reject(
        new Error("Request timed out. The backend took too long to respond.")
      );
    }
    if (error?.request) {
      return Promise.reject(
        new Error("No response from server. Check if the backend is running.")
      );
    }
    return Promise.reject(new Error(error?.message || "Request failed"));
  }
);

export async function apiCall<T>(
  fetcher: () => Promise<T>,
  mockFallback: () => T
): Promise<T> {
  if (USE_MOCK_DATA) {
    await new Promise((r) => setTimeout(r, 150));
    return mockFallback();
  }
  return fetcher();
}

export default apiClient;

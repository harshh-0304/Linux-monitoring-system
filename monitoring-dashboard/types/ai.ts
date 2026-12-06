export type AISeverity = "none" | "warning" | "critical";
export type AIStatus = "ok" | "pending" | "unavailable" | "rate_limited" | "error";

export interface AIAnalysis {
  anomaly_detected: boolean;
  severity: AISeverity;
  risk_level?: "low" | "medium" | "high" | "critical";
  confidence_score?: number;
  summary: string;
  analysis: string;
  recommended_action: string;
  raw_response: string;
  status?: AIStatus;
  analyzed_at?: string | null;
}

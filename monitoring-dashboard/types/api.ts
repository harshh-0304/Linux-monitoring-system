export interface HealthCheck {
  status: string;
  service: string;
}

export interface ReadinessCheck {
  status: "ready" | "not ready";
  scheduler_running?: boolean;
  last_metric_age_seconds?: number | null;
  issues?: string[];
}

export interface ApiError {
  detail: string | ApiErrorDetail[];
}

export interface ApiErrorDetail {
  type: string;
  loc: string[];
  msg: string;
  input: unknown;
}

export interface ApiResponse<T> {
  data: T | null;
  error: string | null;
  isLoading: boolean;
  isError: boolean;
}

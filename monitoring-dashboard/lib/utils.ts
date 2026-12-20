import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatBytes(bytes: number, decimals = 2): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const k = 1024;
  const sizes = ["B", "KB", "MB", "GB", "TB"];
  const rawIdx = Math.floor(Math.log(bytes) / Math.log(k));
  const i = Math.max(0, Math.min(sizes.length - 1, rawIdx));
  const precision = Math.max(0, decimals);
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(precision))} ${sizes[i]}`;
}

export function formatBytesPerSec(bytesPerSec: number): string {
  return `${formatBytes(bytesPerSec)}/s`;
}

export function formatPct(value: number, decimals = 1): string {
  if (!Number.isFinite(value)) return "0.0%";
  const precision = Math.max(0, Math.min(20, decimals));
  return `${value.toFixed(precision)}%`;
}

export function formatNumber(value: number, decimals = 0): string {
  if (!Number.isFinite(value)) return "0";
  return value.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

export function getPercentColor(
  value: number,
  warningThreshold: number,
  criticalThreshold: number
): string {
  if (!Number.isFinite(value)) return "text-zinc-400";
  if (value >= criticalThreshold) return "text-red-400";
  if (value >= warningThreshold) return "text-amber-400";
  return "text-emerald-400";
}

export function getStatusText(value: boolean): string {
  return value ? "Healthy" : "Unhealthy";
}

export function getStatusColor(value: boolean): string {
  return value ? "text-emerald-400" : "text-red-400";
}

export function timeAgo(timestamp: string): string {
  const then = new Date(timestamp).getTime();
  if (!Number.isFinite(then)) return "Unknown";
  const diffSec = Math.max(0, Math.floor((Date.now() - then) / 1000));

  if (diffSec < 5) return "just now";
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}d ago`;
}

export function truncate(str: string, maxLen: number): string {
  if (!str || maxLen <= 0) return "";
  if (str.length <= maxLen) return str;
  return str.slice(0, maxLen) + "...";
}

"use client";

import { useMemo } from "react";
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  CartesianGrid,
} from "recharts";
import { GlassCard } from "@/components/ui/GlassCard";
import { ChartSkeleton } from "@/components/ui/Skeleton";
import { ErrorState } from "@/components/ui/ErrorState";
import { EmptyState } from "@/components/ui/EmptyState";
import type { MetricSnapshot } from "@/types/metrics";

interface MetricChartProps {
  title: string;
  data: MetricSnapshot[] | undefined;
  isLoading: boolean;
  isError: boolean;
  onRetry?: () => void;
  dataKey: keyof MetricSnapshot;
  color?: string;
  gradientId?: string;
  unit?: string;
  height?: number;
  yAxisLabel?: string;
  yAxisWidth?: number;
  valueFormatter?: (value: number) => string;
}

const CustomTooltip = ({
  active,
  payload,
  label,
  unit,
  valueFormatter,
}: {
  active?: boolean;
  payload?: { value: number }[];
  label?: string;
  unit: string;
  valueFormatter?: (value: number) => string;
}) => {
  if (!active || !payload?.length) return null;
  const val = payload[0].value;
  return (
    <div className="rounded-[6px] border border-[#ebebeb] bg-white px-3 py-2 shadow-[0_2px_4px_rgba(0,0,0,0.05)]">
      <p className="text-xs text-[#8f8f8f] uppercase font-mono tracking-wider">{label}</p>
      <p className="text-sm font-semibold text-[#171717]">
        {valueFormatter ? valueFormatter(val) : `${val.toFixed(1)}${unit}`}
      </p>
    </div>
  );
};

export function MetricChart({
  title,
  data,
  isLoading,
  isError,
  onRetry,
  dataKey,
  color = "#3b82f6",
  gradientId = "gradient",
  unit = "%",
  height = 300,
  yAxisLabel,
  yAxisWidth = 40,
  valueFormatter,
}: MetricChartProps) {
  const chartData = useMemo(() => {
    if (!data || data.length === 0) return [];

    const valid = data
      .map((d) => ({ item: d, ts: Date.parse(d.timestamp) }))
      .filter((entry) => Number.isFinite(entry.ts))
      .sort((a, b) => a.ts - b.ts);

    if (valid.length === 0) return [];

    const showDate = valid[valid.length - 1].ts - valid[0].ts > 86_400_000;
    const maxPoints = 100;
    const step = Math.max(1, Math.ceil(valid.length / maxPoints));

    return valid
      .filter((_, i) => i === 0 || i === valid.length - 1 || i % step === 0)
      .map(({ item, ts }) => {
        const raw = Number(item[dataKey]);
        return {
          time: new Date(ts).toLocaleString("en-US", {
            ...(showDate ? { month: "short", day: "numeric" } : {}),
            hour: "2-digit",
            minute: "2-digit",
          }),
          value: Number.isFinite(raw) ? raw : 0,
        };
      });
  }, [data, dataKey]);

  if (isLoading) {
    return <ChartSkeleton pixelHeight={height} />;
  }

  if (isError) {
    return (
      <GlassCard className="p-5">
        <h3 className="text-sm font-semibold text-[#171717] mb-4">{title}</h3>
        <ErrorState
          title="Failed to load chart data"
          onRetry={onRetry}
        />
      </GlassCard>
    );
  }

  if (chartData.length === 0) {
    return (
      <GlassCard className="p-5">
        <h3 className="text-sm font-semibold text-[#171717] mb-4">{title}</h3>
        <EmptyState
          title="No data available"
          description="Waiting for metrics to be collected."
        />
      </GlassCard>
    );
  }

  const values = chartData.map((d) => d.value);
  const rawMin = Math.floor(Math.min(...values) * 0.95);
  const rawMax = Math.ceil(Math.max(...values) * 1.05);
  const minBound = unit === "%" ? Math.max(0, rawMin) : rawMin;
  const maxRaw = rawMax <= minBound ? minBound + 1 : rawMax;
  const maxVal = unit === "%" ? Math.min(100, maxRaw) : maxRaw;
  const minVal = minBound >= maxVal ? maxVal - 1 : minBound;

  return (
    <GlassCard className="p-5">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[#171717]">{title}</h3>
        {yAxisLabel && (
          <span className="text-xs text-[#8f8f8f] font-mono">{yAxisLabel}</span>
        )}
      </div>
      <div style={{ height: `${height}px` }}>
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={chartData} margin={{ top: 5, right: 5, bottom: 5, left: 0 }}>
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={color} stopOpacity={0.3} />
                <stop offset="100%" stopColor={color} stopOpacity={0.0} />
              </linearGradient>
            </defs>
            <CartesianGrid
              strokeDasharray="3 3"
              stroke="rgba(0,0,0,0.04)"
              vertical={false}
            />
            <XAxis
              dataKey="time"
              tick={{ fill: "#8f8f8f", fontSize: 11 }}
              axisLine={{ stroke: "rgba(0,0,0,0.06)" }}
              tickLine={false}
              interval="preserveStartEnd"
              minTickGap={40}
            />
            <YAxis
              domain={[minVal, maxVal]}
              tick={{ fill: "#8f8f8f", fontSize: 11 }}
              tickFormatter={valueFormatter}
              axisLine={false}
              tickLine={false}
              width={yAxisWidth}
            />
            <Tooltip content={<CustomTooltip unit={unit} valueFormatter={valueFormatter} />} />
            <Area
              type="monotone"
              dataKey="value"
              stroke={color}
              strokeWidth={2}
              fill={`url(#${gradientId})`}
              animationDuration={500}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </GlassCard>
  );
}

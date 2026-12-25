"use client";

import type { WorkspaceChartContent, WorkspaceChartPoint } from "./WorkspaceContext";

const WIDTH = 840;
const HEIGHT = 380;
const PAD = { top: 24, right: 24, bottom: 48, left: 64 };

function finite(value: number | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function collectValues(points: WorkspaceChartPoint[]): number[] {
  const values: number[] = [];
  for (const point of points) {
    for (const value of [
      point.actual,
      point.forecast,
      point.lo80,
      point.hi80,
      point.lo95,
      point.hi95,
      point.counterfactual,
    ]) {
      if (finite(value)) {
        values.push(value);
      }
    }
  }
  return values;
}

function linePath(
  points: WorkspaceChartPoint[],
  xAt: (index: number) => number,
  yAt: (value: number) => number,
  key: keyof WorkspaceChartPoint
): string {
  const commands: string[] = [];
  points.forEach((point, index) => {
    const value = point[key];
    if (!finite(value as number | undefined)) {
      return;
    }
    const command = commands.length === 0 ? "M" : "L";
    commands.push(`${command}${xAt(index).toFixed(2)},${yAt(value as number).toFixed(2)}`);
  });
  return commands.join(" ");
}

function bandPath(
  points: WorkspaceChartPoint[],
  xAt: (index: number) => number,
  yAt: (value: number) => number,
  lowKey: "lo80" | "lo95",
  highKey: "hi80" | "hi95"
): string {
  const upper: string[] = [];
  const lower: string[] = [];
  points.forEach((point, index) => {
    const low = point[lowKey];
    const high = point[highKey];
    if (!finite(low) || !finite(high)) {
      return;
    }
    upper.push(`${xAt(index).toFixed(2)},${yAt(high).toFixed(2)}`);
    lower.push(`${xAt(index).toFixed(2)},${yAt(low).toFixed(2)}`);
  });
  if (upper.length < 2) {
    return "";
  }
  return `M${upper.join(" L")} L${lower.reverse().join(" L")} Z`;
}

function formatTick(value: number): string {
  if (Math.abs(value) >= 1000) {
    return value.toLocaleString(undefined, { maximumFractionDigits: 0 });
  }
  return value.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

export type ChartViewProps = {
  chart: WorkspaceChartContent;
};

export function ChartView({ chart }: ChartViewProps) {
  const points = chart.points;
  const values = collectValues(points);
  const innerWidth = WIDTH - PAD.left - PAD.right;
  const innerHeight = HEIGHT - PAD.top - PAD.bottom;
  const minValue = values.length ? Math.min(...values) : 0;
  const maxValue = values.length ? Math.max(...values) : 1;
  const span = maxValue - minValue || 1;
  const yMin = Math.max(0, minValue - span * 0.08);
  const yMax = maxValue + span * 0.08;
  const ySpan = yMax - yMin || 1;

  const xAt = (index: number) =>
    PAD.left + (points.length <= 1 ? innerWidth / 2 : (index / (points.length - 1)) * innerWidth);
  const yAt = (value: number) => PAD.top + ((yMax - value) / ySpan) * innerHeight;

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((fraction) => yMin + fraction * ySpan);
  const xLabelIndexes =
    points.length <= 2
      ? points.map((_, index) => index)
      : [0, Math.floor((points.length - 1) / 2), points.length - 1];

  const band95 = bandPath(points, xAt, yAt, "lo95", "hi95");
  const band80 = bandPath(points, xAt, yAt, "lo80", "hi80");
  const actualPath = linePath(points, xAt, yAt, "actual");
  const forecastPath = linePath(points, xAt, yAt, "forecast");
  const counterfactualPath = linePath(points, xAt, yAt, "counterfactual");
  const interventionIndex = points.findIndex((point) => point.period === "post");

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="border-b border-zinc-200 bg-white px-4 py-3">
        <h2 className="text-base font-semibold text-zinc-900">{chart.title}</h2>
        <p className="mt-1 text-sm text-zinc-500">
          {chart.chartKind === "causal"
            ? "Actual series versus the estimated counterfactual."
            : "History, point forecast, and 80% / 95% prediction interval bands."}
        </p>
      </div>
      <div className="min-h-0 flex-1 overflow-auto bg-zinc-50 p-4">
        {points.length < 2 || values.length === 0 ? (
          <p className="text-sm text-zinc-600">Not enough chart points to render this series.</p>
        ) : (
          <div className="rounded-lg border border-zinc-200 bg-white p-3">
            <svg
              viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
              role="img"
              aria-label={chart.title}
              className="h-auto w-full"
            >
              {yTicks.map((tick) => (
                <g key={tick}>
                  <line
                    x1={PAD.left}
                    x2={WIDTH - PAD.right}
                    y1={yAt(tick)}
                    y2={yAt(tick)}
                    stroke="#e4e4e7"
                  />
                  <text
                    x={PAD.left - 8}
                    y={yAt(tick) + 4}
                    textAnchor="end"
                    className="fill-zinc-500"
                    fontSize="11"
                  >
                    {formatTick(tick)}
                  </text>
                </g>
              ))}
              {band95 ? <path d={band95} fill="#dbeafe" /> : null}
              {band80 ? <path d={band80} fill="#93c5fd" fillOpacity={0.55} /> : null}
              {interventionIndex > 0 ? (
                <line
                  x1={xAt(interventionIndex)}
                  x2={xAt(interventionIndex)}
                  y1={PAD.top}
                  y2={HEIGHT - PAD.bottom}
                  stroke="#a1a1aa"
                  strokeDasharray="4 4"
                />
              ) : null}
              {actualPath ? (
                <path d={actualPath} fill="none" stroke="#18181b" strokeWidth={2} />
              ) : null}
              {forecastPath ? (
                <path d={forecastPath} fill="none" stroke="#1d4ed8" strokeWidth={2} />
              ) : null}
              {counterfactualPath ? (
                <path
                  d={counterfactualPath}
                  fill="none"
                  stroke="#b45309"
                  strokeWidth={2}
                  strokeDasharray="6 4"
                />
              ) : null}
              {xLabelIndexes.map((index) => (
                <text
                  key={points[index]?.date ?? index}
                  x={xAt(index)}
                  y={HEIGHT - 18}
                  textAnchor="middle"
                  className="fill-zinc-500"
                  fontSize="11"
                >
                  {points[index]?.date ?? ""}
                </text>
              ))}
              {chart.yLabel ? (
                <text
                  x={16}
                  y={HEIGHT / 2}
                  transform={`rotate(-90 16 ${HEIGHT / 2})`}
                  textAnchor="middle"
                  className="fill-zinc-500"
                  fontSize="11"
                >
                  {chart.yLabel}
                </text>
              ) : null}
            </svg>
            <div className="mt-3 flex flex-wrap gap-4 text-xs text-zinc-600">
              {chart.chartKind === "forecast" ? (
                <>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-4 bg-zinc-900" /> History
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-4 bg-blue-700" /> Forecast
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-4 rounded-sm bg-blue-300" /> 80% interval
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-4 rounded-sm bg-blue-100" /> 95% interval
                  </span>
                </>
              ) : (
                <>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-4 bg-zinc-900" /> Actual
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-4 border-t-2 border-dashed border-amber-700" />{" "}
                    Counterfactual
                  </span>
                </>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

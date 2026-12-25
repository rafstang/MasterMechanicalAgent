"use client";

import { useFrontendTool } from "@copilotkit/react-core";
import { ChartView } from "./ChartView";
import { DataTableView } from "./DataTableView";
import { DocumentPreview } from "./DocumentPreview";
import {
  useWorkspace,
  type WorkspaceChartPoint,
} from "./WorkspaceContext";
import { WelcomeCards } from "./WelcomeCards";

function asNumber(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return undefined;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      return null;
    }
  }
  return null;
}

function asArray(value: unknown): unknown[] {
  if (Array.isArray(value)) {
    return value;
  }
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

function pointFromUnknown(value: unknown): WorkspaceChartPoint | null {
  const row = asRecord(value);
  if (!row) {
    return null;
  }
  const date = String(row.date ?? row.week_start ?? "").trim();
  if (!date) {
    return null;
  }
  return {
    date,
    actual: asNumber(row.actual ?? row.value),
    forecast: asNumber(row.forecast ?? row.point),
    lo80: asNumber(row.lo80 ?? row.lo_80),
    hi80: asNumber(row.hi80 ?? row.hi_80),
    lo95: asNumber(row.lo95 ?? row.lo_95),
    hi95: asNumber(row.hi95 ?? row.hi_95),
    counterfactual: asNumber(row.counterfactual),
    period: typeof row.period === "string" ? row.period : undefined,
  };
}

function normalizeChartPoints(input: {
  points?: unknown;
  historical?: unknown;
  forecast?: unknown;
  series?: unknown;
}): WorkspaceChartPoint[] {
  const direct = asArray(input.points)
    .map(pointFromUnknown)
    .filter((point): point is WorkspaceChartPoint => point !== null);
  if (direct.length > 0) {
    return direct;
  }

  const series = asRecord(input.series) ?? {};
  const causal = asArray(series.actual_vs_counterfactual)
    .map(pointFromUnknown)
    .filter((point): point is WorkspaceChartPoint => point !== null);
  if (causal.length > 0) {
    return causal;
  }

  const historical = asArray(input.historical ?? series.historical)
    .map(pointFromUnknown)
    .filter((point): point is WorkspaceChartPoint => point !== null);
  const forecast = asArray(input.forecast ?? series.forecast)
    .map(pointFromUnknown)
    .filter((point): point is WorkspaceChartPoint => point !== null);
  if (historical.length > 0 && forecast.length > 0) {
    const last = historical[historical.length - 1];
    forecast.unshift({
      date: last.date,
      actual: last.actual,
      forecast: last.actual,
    });
  }
  return [...historical, ...forecast];
}

export function WorkspacePanel() {
  const { content, setContent, clearContent } = useWorkspace();

  useFrontendTool({
    name: "display_in_workspace",
    description:
      "Show a table, chart, or document in the main workspace panel when chat space is too narrow for the full result.",
    parameters: [
      {
        name: "type",
        type: "string",
        description:
          'Content type: "table", "chart", or "document". Omit when passing columns+rows (table), points/series (chart), or mimeType+url (document).',
      },
      {
        name: "title",
        type: "string",
        description: "Title shown in the workspace header",
        required: true,
      },
      {
        name: "columns",
        type: "string[]",
        description: "Table column headers (table type only)",
      },
      {
        name: "rows",
        type: "object[]",
        description: "Table row values as arrays of strings aligned to columns (table type only)",
      },
      {
        name: "chartKind",
        type: "string",
        description: 'Chart kind: "forecast" or "causal" (chart type only)',
      },
      {
        name: "yLabel",
        type: "string",
        description: "Y-axis label (chart type only)",
      },
      {
        name: "points",
        type: "object[]",
        description:
          "Chart points with date plus actual/forecast/interval or actual/counterfactual fields (chart type only)",
      },
      {
        name: "series",
        type: "object",
        description:
          "Optional analytics tool series payload: historical+forecast, or actual_vs_counterfactual (chart type only)",
      },
      {
        name: "mimeType",
        type: "string",
        description: "Document MIME type (document type only)",
      },
      {
        name: "url",
        type: "string",
        description: "Document data URL (document type only)",
      },
      {
        name: "filename",
        type: "string",
        description: "Original filename (document type only)",
      },
    ],
    handler: async ({
      type,
      title,
      columns,
      rows,
      chartKind,
      yLabel,
      points,
      series,
      mimeType,
      url,
      filename,
    }: {
      type?: string;
      title: string;
      columns?: string[];
      rows?: Array<string[] | Record<string, unknown>>;
      chartKind?: string;
      yLabel?: string;
      points?: unknown;
      series?: unknown;
      mimeType?: string;
      url?: string;
      filename?: string;
    }) => {
      const chartPoints = normalizeChartPoints({ points, series });
      const resolvedType =
        type ??
        (columns && rows
          ? "table"
          : chartPoints.length > 0
            ? "chart"
            : mimeType && url
              ? "document"
              : undefined);

      if (resolvedType === "table" && columns && rows) {
        const normalizedRows = rows.map((row) =>
          Array.isArray(row) ? row.map((cell) => String(cell ?? "")) : columns.map(() => "")
        );
        setContent({ type: "table", title, columns, rows: normalizedRows });
        return "Displayed table in workspace.";
      }
      if (resolvedType === "chart" && chartPoints.length > 0) {
        const kind = chartKind === "causal" ? "causal" : "forecast";
        setContent({
          type: "chart",
          title,
          chartKind: kind,
          yLabel,
          points: chartPoints,
        });
        return "Displayed chart in workspace.";
      }
      if (resolvedType === "document" && mimeType && url) {
        setContent({ type: "document", title, mimeType, url, filename });
        return "Displayed document in workspace.";
      }
      return "Workspace display skipped: missing fields.";
    },
  });

  if (!content) {
    return (
      <div className="flex flex-1 items-center justify-center p-8">
        <WelcomeCards />
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-end border-b border-zinc-200 bg-white px-4 py-2">
        <button
          type="button"
          onClick={clearContent}
          className="rounded-md border border-zinc-300 px-3 py-1.5 text-sm text-zinc-700 hover:bg-zinc-50"
        >
          Back to welcome
        </button>
      </div>
      <div className="min-h-0 flex-1">
        {content.type === "table" ? (
          <DataTableView table={content} />
        ) : content.type === "chart" ? (
          <ChartView chart={content} />
        ) : (
          <DocumentPreview document={content} />
        )}
      </div>
    </div>
  );
}

import type { AdminMonitorDataQuality } from "@/api/generated/models/adminMonitorDataQuality";
import type { AdminMonitorDataQualityCheck } from "@/api/generated/models/adminMonitorDataQualityCheck";
import type { StatusEnum } from "@/api/generated/models/statusEnum";
import { Badge } from "@/components/ui/badge";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTime } from "@/utils/formatDateTime";

const CHECK_LABELS: Record<string, string> = {
  Q1: "Ingest freshness",
  Q2: "Metrics completeness",
  Q3: "Job volume vs weekday median",
  Q4: "Accounting freshness",
};

/** Status text is always shown next to the color, so color is never the only cue. */
const STATUS_BADGES: Record<StatusEnum, { label: string; className: string }> = {
  ok: { label: "OK", className: "bg-emerald-600 text-white hover:bg-emerald-600" },
  warn: { label: "Warning", className: "bg-amber-500 text-black hover:bg-amber-500" },
  fail: { label: "Failing", className: "bg-red-600 text-white hover:bg-red-600" },
  unknown: { label: "Unknown", className: "bg-zinc-500 text-white hover:bg-zinc-500" },
};

const SECTION_TITLE = "Data quality (Q1-Q4)";

const numberFormat = new Intl.NumberFormat("en-US", {
  notation: "standard",
  maximumFractionDigits: 2,
});

function formatWithUnit(value: number | null, unit: string): string {
  if (value === null) return "—";
  const number = numberFormat.format(value);
  return unit === "%" ? `${number}%` : `${number} ${unit}`;
}

/**
 * Threshold cell text. The server breaches a threshold when the value reaches it
 * in the bad direction, which is upward when the fail threshold is above the
 * warn threshold (ages) and downward otherwise (shares).
 */
function formatThreshold(check: AdminMonitorDataQualityCheck, threshold: number | null): string {
  if (threshold === null) return "—";
  const higherIsWorse = check.warn === null || check.fail === null || check.fail >= check.warn;
  return `${higherIsWorse ? "≥" : "≤"} ${formatWithUnit(threshold, check.unit)}`;
}

export function dataQualitySectionTitle(dataQuality: AdminMonitorDataQuality | null): string {
  if (!dataQuality) return SECTION_TITLE;
  const count = (status: StatusEnum) =>
    dataQuality.checks.filter((check) => check.status === status).length;
  const parts = [
    [count("fail"), "failing"],
    [count("warn"), "warning"],
    [count("unknown"), "unknown"],
  ]
    .filter(([n]) => Number(n) > 0)
    .map(([n, label]) => `${n} ${label}`);
  return `${SECTION_TITLE} — ${parts.length ? parts.join(", ") : "all OK"}`;
}

/** Staff Admin Monitor `section=data_quality`: the four checks with thresholds and status. */
export default function AdminMonitorDataQualityPanel({
  dataQuality,
}: {
  dataQuality: AdminMonitorDataQuality;
}) {
  if (dataQuality.checks.length === 0) {
    return <p className="text-muted-foreground">No data-quality checks returned.</p>;
  }
  return (
    <div className="space-y-2" data-testid="data-quality-panel">
      <p className="text-sm text-muted-foreground">
        Computed at {formatDateTime(dataQuality.computed_at)}.
      </p>
      <div className="rounded-md border">
        <Table className="border-0 text-sm">
          <TableCaption className="sr-only">
            Data-quality checks with their measured value, warn and fail thresholds, and status
          </TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead scope="col">Check</TableHead>
              <TableHead scope="col">Value</TableHead>
              <TableHead scope="col">Warn at</TableHead>
              <TableHead scope="col">Fail at</TableHead>
              <TableHead scope="col">Status</TableHead>
              <TableHead scope="col">Detail</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {dataQuality.checks.map((check) => {
              const badge = STATUS_BADGES[check.status] ?? STATUS_BADGES.unknown;
              return (
                <TableRow
                  key={check.id}
                  data-testid={`data-quality-row-${check.id}`}
                  data-status={check.status}
                >
                  <TableHead scope="row" className="font-normal">
                    <span className="font-medium">{check.id}</span>{" "}
                    <span>{CHECK_LABELS[check.id] ?? check.id}</span>
                  </TableHead>
                  <TableCell data-testid="data-quality-value">
                    {formatWithUnit(check.value, check.unit)}
                  </TableCell>
                  <TableCell data-testid="data-quality-warn">
                    {formatThreshold(check, check.warn)}
                  </TableCell>
                  <TableCell data-testid="data-quality-fail">
                    {formatThreshold(check, check.fail)}
                  </TableCell>
                  <TableCell data-testid="data-quality-status">
                    <Badge className={badge.className}>{badge.label}</Badge>
                  </TableCell>
                  <TableCell className="whitespace-normal break-words">{check.detail}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
    </div>
  );
}

"use client";

import { ChevronRight } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import BannerErrorMessage from "@/components/BannerErrorMessage";
import BokehPlotWithLimitation from "@/components/BokehPlotWithLimitation";
import LoadingMessage from "@/components/LoadingMessage";
import PageStateRoot from "@/components/PageStateRoot";
import SortableTableHeader from "@/components/SortableTableHeader";
import { TextLink } from "@/components/TextLink";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { usePowerEfficiencySection } from "@/hooks/use-power-efficiency";
import { useTableSort } from "@/hooks/useTableSort";
import { cn } from "@/lib/utils";
import { useSession } from "@/session-context";
import type { BokehJsonItem } from "@/types/bokeh";
import type {
  PowerEfficiencyBucketChoice,
  PowerEfficiencyBucketRow,
  PowerEfficiencyChartSectionName,
  PowerEfficiencySectionData,
} from "@/types/view-models";
import { formatDateTime } from "@/utils/formatDateTime";
import { formatDecimalStandard } from "@/utils/formatDecimal";
import { formatGpuClockThrottleReasons } from "@/utils/gpuClockThrottleReasons";
import { contentPageState, type PageState } from "@/utils/page-state";
import type { SortDirection } from "@/utils/table-sort-a11y";
import { useDocumentTitle } from "@/utils/useDocumentTitle";

const PAGE_TITLE = "Power Usage and Efficiency of Computation";
const DEFAULT_DAYS = 30;
const STAFF_REQUIRED_MESSAGE =
  "Staff access required: this page is available to staff accounts only.";

const BUCKET_ITEMS: { value: PowerEfficiencyBucketChoice; label: string }[] = [
  { value: "auto", label: "Automatic" },
  { value: "day", label: "Day" },
  { value: "week", label: "Week (ISO, Monday start)" },
  { value: "month", label: "Calendar month" },
];

const BUCKET_NAMES: Record<string, string> = { day: "day", week: "ISO week", month: "month" };

/** Units whose values are whole counts. */
const COUNT_UNITS = new Set(["jobs", "hosts", "count"]);

const wholeNumber = new Intl.NumberFormat("en-US", {
  notation: "standard",
  maximumFractionDigits: 0,
});

/** Plain-decimal display (never scientific notation); `N/A` for a missing value. */
function formatValue(value: unknown, units = ""): string {
  if (value === null || value === undefined || value === "") return "N/A";
  const n = Number(value);
  if (!Number.isFinite(n)) return "N/A";
  const text = COUNT_UNITS.has(units) ? wholeNumber.format(n) : formatDecimalStandard(n);
  return units === "%" ? `${text}%` : text;
}

function headerLabel(label: string, units: string): string {
  return units ? `${label} (${units})` : label;
}

type SortValue = number | string | null;

type DataColumn<R> = {
  key: string;
  label: string;
  render: (row: R) => ReactNode;
  sortValue: (row: R) => SortValue;
};

function numberSort(value: unknown): SortValue {
  if (value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function timeSort(value: unknown): SortValue {
  const t = Date.parse(String(value ?? ""));
  return Number.isFinite(t) ? t : null;
}

/** Ascending/descending comparison with missing values last in both directions. */
function compareSortValues(a: SortValue, b: SortValue, direction: SortDirection): number {
  if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
  const order = a < b ? -1 : a > b ? 1 : 0;
  return direction === "asc" ? order : -order;
}

const sortHeaderClassName =
  "h-auto p-0 text-left font-medium text-foreground no-underline hover:no-underline";

/** Sortable table: the accessible alternative to each chart (WCAG 1.1.1). */
function SortableDataTable<R>({
  columns,
  rows,
  caption,
  rowKey,
  initialSort,
  emptyMessage,
  testId,
}: {
  columns: DataColumn<R>[];
  rows: R[];
  caption: string;
  rowKey: (row: R, index: number) => string;
  initialSort: { column: string; direction: SortDirection };
  emptyMessage: string;
  testId: string;
}) {
  const { sort, onSort } = useTableSort(initialSort.column, initialSort.direction, "desc");
  const sortedRows = useMemo(() => {
    const column = columns.find((c) => c.key === sort.column);
    if (!column) return rows;
    return [...rows].sort((a, b) =>
      compareSortValues(column.sortValue(a), column.sortValue(b), sort.direction),
    );
  }, [columns, rows, sort.column, sort.direction]);

  return (
    <div className="rounded-md border" data-testid={testId}>
      <Table className="border-0 text-sm">
        <TableCaption className="sr-only">{caption}</TableCaption>
        <TableHeader>
          <TableRow>
            {columns.map((column) => (
              <SortableTableHeader
                key={column.key}
                column={column.key}
                sortKey={sort.column}
                sortDir={sort.direction}
                onSort={onSort}
                buttonClassName={sortHeaderClassName}
              >
                {column.label}
              </SortableTableHeader>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {sortedRows.map((row, index) => (
            <TableRow key={rowKey(row, index)} data-testid={`${testId}-row`}>
              {columns.map((column) => (
                <TableCell key={column.key}>{column.render(row)}</TableCell>
              ))}
            </TableRow>
          ))}
          {rows.length === 0 && (
            <TableRow>
              <TableCell colSpan={columns.length} className="text-center text-muted-foreground">
                {emptyMessage}
              </TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>
    </div>
  );
}

type BucketRecord = PowerEfficiencyBucketRow & Record<string, unknown>;

/** Bucket label, with the clipped first/last bucket marked in text (not color alone). */
function bucketColumn<R extends { label: string; bucket_start: string; partial?: boolean }>(): DataColumn<R> {
  return {
    key: "bucket_start",
    label: "Bucket",
    render: (row) => (row.partial ? `${row.label} (partial)` : row.label),
    sortValue: (row) => timeSort(row.bucket_start),
  };
}

function bucketRowColumns(
  data: PowerEfficiencySectionData<PowerEfficiencyChartSectionName>,
): DataColumn<BucketRecord>[] {
  const valueColumn = (key: string, label: string, units: string): DataColumn<BucketRecord> => ({
    key,
    label: headerLabel(label, units),
    render: (row) => {
      const text = formatValue(row[key], units);
      if (key === "machine_use_pct" && row.over_capacity === true) {
        return `${text} (capped; raw ${formatValue(row.machine_use_raw_pct, "%")})`;
      }
      return text;
    },
    sortValue: (row) => numberSort(row[key]),
  });
  return [
    bucketColumn<BucketRecord>(),
    valueColumn("jobs", "Jobs", "jobs"),
    valueColumn("node_hours", "Node-hours", "node-hours"),
    ...data.series.map((s) => valueColumn(s.key, s.label, s.units)),
  ];
}

type IndicatorsData = PowerEfficiencySectionData<"indicators">;
type FlagRow = IndicatorsData["flag_rows"][number];
type SentinelRow = IndicatorsData["sentinel_rows"][number];
type TopJob = IndicatorsData["top_jobs"][number];

const FLAG_COLUMNS: DataColumn<FlagRow>[] = [
  bucketColumn<FlagRow>(),
  {
    key: "flag",
    label: "Clock event reason",
    render: (row) => formatGpuClockThrottleReasons(row.flag) || row.flag_label,
    sortValue: (row) => row.flag,
  },
  {
    key: "jobs",
    label: "Jobs",
    render: (row) => formatValue(row.jobs, "jobs"),
    sortValue: (row) => row.jobs,
  },
  {
    key: "energy_kwh",
    label: "Energy (kWh)",
    render: (row) => formatValue(row.energy_kwh),
    sortValue: (row) => numberSort(row.energy_kwh),
  },
  {
    key: "fallback_jobs",
    label: "Jobs decoded from the maximum reason value",
    render: (row) => formatValue(row.fallback_jobs, "jobs"),
    sortValue: (row) => row.fallback_jobs,
  },
];

const SENTINEL_COLUMNS: DataColumn<SentinelRow>[] = [
  { key: "type", label: "Type", render: (row) => row.type, sortValue: (row) => row.type },
  {
    key: "code",
    label: "Code",
    render: (row) => `${row.code} ${row.code_name}`,
    sortValue: (row) => row.code,
  },
  {
    key: "description",
    label: "Meaning",
    render: (row) => row.description,
    sortValue: (row) => row.description,
  },
  {
    key: "runs",
    label: "Runs",
    render: (row) => formatValue(row.runs, "count"),
    sortValue: (row) => row.runs,
  },
  {
    key: "hosts",
    label: "Hosts",
    render: (row) => formatValue(row.hosts, "hosts"),
    sortValue: (row) => row.hosts,
  },
  {
    key: "first_start",
    label: "First start",
    render: (row) => formatDateTime(row.first_start),
    sortValue: (row) => timeSort(row.first_start),
  },
  {
    key: "last_end",
    label: "Last end",
    render: (row) => formatDateTime(row.last_end),
    sortValue: (row) => timeSort(row.last_end),
  },
];

function topJobThrottleText(job: TopJob): string {
  const decoded =
    (job.throttle_mask != null ? formatGpuClockThrottleReasons(job.throttle_mask) : "") ||
    job.throttle_flags.join(", ");
  if (!decoded) return job.throttle_source == null ? "N/A" : "None";
  return job.throttle_source === "max_fallback"
    ? `${decoded} (from the maximum reason value)`
    : decoded;
}

const TOP_JOB_COLUMNS: DataColumn<TopJob>[] = [
  {
    key: "jid",
    label: "Job",
    render: (row) => (
      <TextLink href={`/machine/job/${encodeURIComponent(row.jid)}/`}>{row.jid}</TextLink>
    ),
    sortValue: (row) => row.jid,
  },
  { key: "username", label: "User", render: (row) => row.username, sortValue: (row) => row.username },
  {
    key: "start_time",
    label: "Start",
    render: (row) => formatDateTime(row.start_time),
    sortValue: (row) => timeSort(row.start_time),
  },
  {
    key: "end_time",
    label: "End",
    render: (row) => formatDateTime(row.end_time),
    sortValue: (row) => timeSort(row.end_time),
  },
  ...(
    [
      ["nhosts", "Hosts", "hosts"],
      ["node_hours", "Node-hours", "node-hours"],
      ["energy_kwh", "Energy", "kWh"],
      ["cpu_energy_kwh", "CPU energy", "kWh"],
      ["gpu_energy_kwh", "GPU energy", "kWh"],
      ["mean_node_power_w", "Mean node power", "W"],
      ["cpu_allocation_use_pct", "CPU allocation use", "%"],
      ["gpu_util_pct", "GPU utilization per GPU", "%"],
      ["cpu_gflop_per_wh", "CPU GFLOP per Wh", "GFLOP/Wh"],
      ["gpu_gflop_per_wh", "GPU GFLOP per Wh (estimated)", "GFLOP/Wh"],
      ["node_gflop_per_wh", "Node GFLOP per Wh (CPU + estimated GPU)", "GFLOP/Wh"],
    ] as const
  ).map(
    ([key, label, units]): DataColumn<TopJob> => ({
      key,
      label: headerLabel(label, units),
      render: (row) => formatValue(row[key], units),
      sortValue: (row) => numberSort(row[key]),
    }),
  ),
  {
    key: "throttle_mask",
    label: "GPU clock event reasons",
    render: topJobThrottleText,
    sortValue: (row) => row.throttle_mask,
  },
];

const SECTION_DEFS: {
  section: PowerEfficiencyChartSectionName;
  title: string;
  description: string;
  defaultOpen: boolean;
}[] = [
  {
    section: "energy_efficiency",
    title: "Energy and efficiency",
    description:
      "Energy per bucket next to CPU, GPU and whole-node efficiency. GPU GFLOP per Wh is estimated from GPU pipe duty cycles, not counted; node GFLOP per Wh also covers nodes with one combined CPU+GPU module power (GH200).",
    defaultOpen: true,
  },
  {
    section: "machine_use",
    title: "Machine use",
    description:
      "Allocated node-hours over the capacity of the distinct hosts that ran a job. Idle nodes that ran no job are not seen, so capacity is a lower bound and machine use an upper bound.",
    defaultOpen: false,
  },
  {
    section: "precision",
    title: "Computation mix (floating point and integer)",
    description:
      "Energy-weighted CPU instruction rates by precision and GPU pipe activity by precision.",
    defaultOpen: false,
  },
  {
    section: "indicators",
    title: "CPU and GPU indicators",
    description:
      "GPU clock event (throttle) reasons decoded as on Job Detail, their time shares, PCIe replays, monitor read failures and the jobs that used the most energy.",
    defaultOpen: false,
  },
];

function IndicatorTables({ data }: { data: IndicatorsData }) {
  const [sentinelsOpen, setSentinelsOpen] = useState(false);
  return (
    <>
      <h4 className="mt-4 mb-2 font-semibold">GPU clock event reasons per bucket</h4>
      <SortableDataTable
        columns={FLAG_COLUMNS}
        rows={data.flag_rows}
        caption="Jobs and energy per decoded GPU clock event reason and bucket"
        rowKey={(row) => `${row.bucket_start}-${row.flag}`}
        initialSort={{ column: "bucket_start", direction: "asc" }}
        emptyMessage="No GPU clock event reasons in this window."
        testId="power-efficiency-flag-table"
      />
      <Collapsible
        open={sentinelsOpen}
        onOpenChange={setSentinelsOpen}
        className="mt-4"
        data-testid="power-efficiency-sentinels"
      >
        <CollapsibleTrigger
          render={<Button type="button" variant="outline" size="sm" className="h-auto whitespace-normal text-left" />}
        >
          <ChevronRight
            className={cn("size-3 shrink-0 transition-transform", sentinelsOpen && "rotate-90")}
            aria-hidden
          />
          Monitor read-failure runs ({formatValue(data.sentinel_rows.length, "count")} rows from{" "}
          {formatValue(data.sentinel_host_count, "hosts")} reporting hosts)
        </CollapsibleTrigger>
        <CollapsibleContent className="mt-2">
          <p className="mb-2 text-sm text-muted-foreground">
            Only hosts on a monitor build that reports read-failure codes appear here (
            {formatValue(data.sentinel_host_count, "hosts")} in this window).
          </p>
          <SortableDataTable
            columns={SENTINEL_COLUMNS}
            rows={data.sentinel_rows}
            caption="Monitor read-failure runs per type and code"
            rowKey={(row) => `${row.type}-${row.code}`}
            initialSort={{ column: "runs", direction: "desc" }}
            emptyMessage="No monitor read failures in this window."
            testId="power-efficiency-sentinel-table"
          />
        </CollapsibleContent>
      </Collapsible>
      <h4 className="mt-4 mb-2 font-semibold">
        Top {formatValue(data.top_jobs.length, "jobs")} jobs by energy
      </h4>
      <SortableDataTable
        columns={TOP_JOB_COLUMNS}
        rows={data.top_jobs}
        caption="Jobs that used the most energy in the window, with efficiency and GPU clock event reasons"
        rowKey={(row) => row.jid}
        initialSort={{ column: "energy_kwh", direction: "desc" }}
        emptyMessage="No jobs with energy data in this window."
        testId="power-efficiency-top-jobs"
      />
    </>
  );
}

function ChartSection({
  section,
  title,
  description,
  defaultOpen,
  days,
  bucket,
}: (typeof SECTION_DEFS)[number] & {
  days: number;
  bucket: PowerEfficiencyBucketChoice;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const { data, error, initialLoading, sectionBusy } = usePowerEfficiencySection(section, {
    days,
    bucket,
    enabled: open,
  });
  const headingId = `power-efficiency-${section}-heading`;
  const sectionState = !open
    ? "collapsed"
    : initialLoading || sectionBusy
      ? "loading"
      : error
        ? "error"
        : "ready";
  const columns = useMemo(() => (data ? bucketRowColumns(data) : []), [data]);

  return (
    <Collapsible
      open={open}
      onOpenChange={setOpen}
      className="mb-4 rounded-[var(--radius)] border border-border"
      data-testid={`power-efficiency-${section}-section`}
      data-section-state={sectionState}
    >
      <h2 id={headingId} className="m-0 text-base">
        <CollapsibleTrigger
          render={
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-auto min-h-11 w-full justify-start whitespace-normal rounded-t-[var(--radius)] rounded-b-none border-0 bg-muted px-3 py-2 text-left font-semibold hover:bg-accent"
            />
          }
        >
          <ChevronRight
            className={cn("size-3 shrink-0 transition-transform", open && "rotate-90")}
            aria-hidden
          />
          {title}
        </CollapsibleTrigger>
      </h2>
      <CollapsibleContent
        className="border-t border-border px-3 py-2 sm:px-4"
        role="region"
        aria-labelledby={headingId}
      >
        <p className="mb-2 text-sm text-muted-foreground">{description}</p>
        {initialLoading && <LoadingMessage message={`Loading ${title}…`} />}
        {error && !initialLoading && (
          <BannerErrorMessage
            variant="inline"
            className="mb-2"
            message={`Error loading ${title}: ${error}`}
          />
        )}
        {data && !error && (
          <div className={cn(sectionBusy && "opacity-55")} aria-busy={sectionBusy}>
            {data.notes.length > 0 && (
              <ul className="mb-3 list-disc pl-5 text-sm" data-testid={`power-efficiency-${section}-notes`}>
                {data.notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            )}
            {data.plot ? (
              <BokehPlotWithLimitation
                id={`power-efficiency-${section}-plot`}
                item={data.plot as BokehJsonItem}
                embedAriaLabel={`${title} chart; the table below lists the same values`}
                hostClassName="mb-3 w-full"
              />
            ) : (
              <p className="mb-3 text-sm text-muted-foreground">No chart: no jobs in this window.</p>
            )}
            <SortableDataTable
              columns={columns}
              rows={data.rows as BucketRecord[]}
              caption={`${title} per ${BUCKET_NAMES[data.bucket] ?? data.bucket}`}
              rowKey={(row) => row.bucket_start}
              initialSort={{ column: "bucket_start", direction: "asc" }}
              emptyMessage="No buckets in this window."
              testId={`power-efficiency-${section}-table`}
            />
            {data.section === "indicators" && <IndicatorTables data={data} />}
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  );
}

function SummaryCards({ data }: { data: PowerEfficiencySectionData<"summary"> }) {
  const t = data.totals;
  const cards: [string, string][] = [
    ["Jobs", formatValue(t.jobs, "jobs")],
    ["Node-hours", formatValue(t.node_hours)],
    ["Energy (kWh)", formatValue(t.energy_kwh)],
    ["Node-hours with energy data", formatValue(t.energy_coverage_pct, "%")],
    ["Mean node power (W)", formatValue(t.mean_node_power_w)],
    ["CPU allocation use", formatValue(t.cpu_allocation_use_pct, "%")],
    ["GPU utilization per GPU", formatValue(t.gpu_util_pct, "%")],
    ["GPUs active", formatValue(t.gpu_active_pct, "%")],
    ["Distinct hosts seen (lower bound of capacity)", formatValue(t.distinct_hosts, "hosts")],
  ];
  return (
    <dl
      className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3"
      data-testid="power-efficiency-summary-cards"
    >
      {cards.map(([label, value]) => (
        <div key={label} className="rounded-md border border-border p-3">
          <dt className="text-sm text-muted-foreground">{label}</dt>
          <dd className="m-0 text-xl font-semibold">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function PowerEfficiency() {
  useDocumentTitle(PAGE_TITLE);
  const session = useSession();
  const staffDenied = session != null && !session.is_staff;
  const [days, setDays] = useState(DEFAULT_DAYS);
  const [inputDays, setInputDays] = useState(String(DEFAULT_DAYS));
  const [bucket, setBucket] = useState<PowerEfficiencyBucketChoice>("auto");
  const [validationError, setValidationError] = useState<string | null>(null);
  const summary = usePowerEfficiencySection("summary", {
    days,
    bucket,
    enabled: !staffDenied,
  });

  let pageState: PageState;
  if (staffDenied) pageState = "error";
  else if (summary.initialLoading) pageState = "loading";
  else if (summary.error) pageState = "error";
  else
    pageState = contentPageState({
      busy: summary.sectionBusy,
      empty: (summary.data?.totals.jobs ?? 0) === 0,
    });

  const summaryData = summary.data;
  return (
    <PageStateRoot state={pageState}>
      <h1 className="mb-3 text-2xl font-semibold tracking-tight">{PAGE_TITLE}</h1>
      {staffDenied ? (
        <BannerErrorMessage variant="inline" message={STAFF_REQUIRED_MESSAGE} />
      ) : (
        <>
          <p className="mb-3 text-muted-foreground">
            Energy use over time next to CPU and GPU efficiency, machine use, the floating-point
            and integer computation mix, and CPU and GPU indicators. A job&apos;s node-hours and
            energy are split over the buckets its run overlaps, assuming uniform power.
          </p>
          <form
            noValidate
            className="mb-4 flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              const n = Number(inputDays);
              if (!Number.isInteger(n) || n < 1 || n > 365) {
                setValidationError("Days must be a whole number between 1 and 365.");
                return;
              }
              setValidationError(null);
              setDays(n);
            }}
          >
            <div className="space-y-1">
              <Label htmlFor="power-efficiency-days">Window (days):</Label>
              <Input
                id="power-efficiency-days"
                type="number"
                min="1"
                max="365"
                className="w-24"
                value={inputDays}
                aria-invalid={validationError ? true : undefined}
                aria-describedby={validationError ? "power-efficiency-days-error" : undefined}
                onChange={(e) => setInputDays(e.target.value)}
              />
            </div>
            <Button type="submit" variant="outline" size="sm" className="min-h-9">
              Apply
            </Button>
            <div className="space-y-1">
              <Label htmlFor="power-efficiency-bucket">Bucket:</Label>
              <Select
                items={BUCKET_ITEMS}
                value={bucket}
                onValueChange={(value) => {
                  if (value) setBucket(value as PowerEfficiencyBucketChoice);
                }}
              >
                <SelectTrigger id="power-efficiency-bucket" className="w-56">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {BUCKET_ITEMS.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {validationError && (
              <p id="power-efficiency-days-error" className="w-full text-sm text-destructive">
                {validationError}
              </p>
            )}
          </form>

          <section aria-labelledby="power-efficiency-summary-heading" className="mb-6">
            <h2 id="power-efficiency-summary-heading" className="mb-2 text-lg font-semibold">
              Window summary
            </h2>
            {summary.initialLoading && <LoadingMessage message="Loading window summary…" />}
            {summary.error && !summary.initialLoading && (
              <BannerErrorMessage
                variant="inline"
                message={`Error loading the window summary: ${summary.error}`}
              />
            )}
            {summaryData && !summary.error && (
              <div className={cn(summary.sectionBusy && "opacity-55")} aria-busy={summary.sectionBusy}>
                <p className="mb-2 text-sm text-muted-foreground" data-testid="power-efficiency-window">
                  {formatDateTime(summaryData.window_start)} to{" "}
                  {formatDateTime(summaryData.window_end)} ({summaryData.timezone}), last{" "}
                  {formatValue(summaryData.days, "count")} days, one bucket per{" "}
                  {BUCKET_NAMES[summaryData.bucket] ?? summaryData.bucket}
                  {summaryData.bucket_requested === "auto" ? " (chosen automatically)" : ""}.
                </p>
                <SummaryCards data={summaryData} />
              </div>
            )}
          </section>

          {SECTION_DEFS.map((def) => (
            <ChartSection key={def.section} {...def} days={days} bucket={bucket} />
          ))}
        </>
      )}
    </PageStateRoot>
  );
}

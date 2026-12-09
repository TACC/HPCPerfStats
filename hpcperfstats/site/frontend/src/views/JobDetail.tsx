"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { Printer } from "lucide-react";
import { memo, useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { TextLink } from "@/components/TextLink";
import { useJobDetailQuery } from "@/hooks/use-job-detail";
import { useJobPlotsQuery } from "@/hooks/use-job-plots";
import type { BokehJsonItem } from "@/types/bokeh";
import type { JobDetailResponse } from "@/api/generated/models/jobDetailResponse";
import type {
  JobMetricCell,
} from "@/types/view-models";
import BannerErrorMessage from "../components/BannerErrorMessage";
import PageStateRoot from "../components/PageStateRoot";
import BokehEmbed from "../components/BokehEmbed";
import TabStatusMessage from "../components/TabStatusMessage";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";
import { contentPageState } from "@/utils/page-state";
import { formatDateTime } from "../utils/formatDateTime";
import { formatDecimalStandard } from "../utils/formatDecimal";
import { formatGpuClockThrottleReasons } from "../utils/gpuClockThrottleReasons";
import {
  PROC_AVG_KEYS,
  buildProcTable,
  type ProcListEntry,
} from "../utils/proc-table";
import { isSafeHttpUrl } from "../utils/safe-external-url";
import { useSession } from "../session-context";
import { VariableInfoLabel } from "../components/VariableInfoLabel";
import { useDocumentTitle } from "../utils/useDocumentTitle";
import PageBreadcrumbs from "../components/PageBreadcrumbs";
import {
  getJobMetricShortLabel,
  getJobWattHoursResourcesTitle,
  getJobWattHoursShortLabel,
  jobHasGpuForWattHoursLabel,
} from "../utils/jobMetricDisplayLabels";
import {
  groupJobMetricsBySourceSection,
  partitionJobMetricRows,
  type JobMetricSourceSectionId,
} from "../utils/jobMetricSourceSections";
import {
  readTabFromSearchParams,
} from "../utils/sync-tab-search-param";
import { useMachineRouteParams } from "../hooks/use-machine-route-params";
import { replaceTabInHistory } from "../utils/replace-tab-history";
import { JOB_PLOT_CONFIGS, gpuRooflinePlotName } from "@/utils/job-detail-plots";
import { sortByPlotReadiness } from "@/utils/job-detail-plot-readiness-order";
import {
  JOB_DETAIL_PERFORMANCE_POLL_INTERVAL_MS,
  JOB_DETAIL_PERFORMANCE_POLL_MAX_ATTEMPTS,
  isJobDetailAnalysisPlotTab,
  isJobDetailPlotPerformanceTransitional,
  isJobDetailPlotsPerformanceReady,
  jobDetailPlotGateMessage,
  jobDetailPlotPerformanceSortRank,
  type JobDetailPerformanceBadge,
} from "@/utils/job-detail-performance-gate";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  JOB_DETAIL_PRINT_AFTERPRINT_FALLBACK_MS,
  JOB_DETAIL_PRINT_NO_DATA_MESSAGE,
  JOB_DETAIL_PRINT_READY_TIMEOUT_MS,
  isJobDetailPrintReady,
  isMultiprecisionPrintSettled,
  isPrintScopedPlotSettled,
  jobDetailPrintClickAction,
  type JobDetailPrintPlotKey,
} from "@/utils/job-detail-print";
import {
  mergePrintMultiprecisionFreeze,
  mergePrintPlotsFreeze,
  type PrintMultiprecisionFreeze,
} from "@/utils/job-detail-print-freeze";
import {
  captureJobDetailPrintBokehSnapshots,
  disposeJobDetailPrintBokehTargets,
  waitForPrintBokehCanvases,
} from "@/utils/job-detail-print-snapshot";
import type { JobPlotsState } from "@/types/view-models";

const JOB_DETAIL_COMPACT_TABLE_CLASS =
  "border text-sm [&_td]:px-[0.45rem] [&_td]:py-[0.2rem] [&_td]:align-middle [&_td]:leading-[1.3] [&_th]:px-[0.45rem] [&_th]:py-[0.2rem] [&_th]:align-middle [&_th]:leading-[1.3]";

/** Metrics tables only: wrap value cells so long text does not force horizontal scroll. */
const JOB_DETAIL_METRICS_TABLE_CLASS = cn(
  JOB_DETAIL_COMPACT_TABLE_CLASS,
  "job-detail-metrics-table mb-0 w-full [&_td]:min-w-0 [&_td]:whitespace-normal [&_td]:break-words [&_td]:[overflow-wrap:anywhere]",
);

const JOB_DETAIL_METRICS_VALUE_CELL_CLASS =
  "min-w-0 whitespace-normal break-words [overflow-wrap:anywhere]";

/** Format distinct stored artifact schema ints for staff diagnostics. */
export function formatArtifactSchemaList(values: number[] | undefined | null): string {
  if (!values || values.length === 0) return "none";
  if (values.length === 1) return String(values[0]);
  const sorted = [...values].sort((a, b) => a - b);
  const consecutive =
    sorted[sorted.length - 1]! - sorted[0]! === sorted.length - 1 &&
    sorted.every((n, i) => i === 0 || n === sorted[i - 1]! + 1);
  if (consecutive) return `${sorted[0]}–${sorted[sorted.length - 1]}`;
  return sorted.join(", ");
}

type JobAnalysisTab =
  | "metrics"
  | "summary"
  | "roofline"
  | "multiprecisionMix"
  | "processes"
  | "execHosts"
  | "device";

type JobPlotConfig = (typeof JOB_PLOT_CONFIGS)[number];

type JobPlotConfigKey = JobPlotConfig["key"];

type JobMetricDisplayRow = JobMetricCell & {
  metric: string;
  units?: string | null;
  /** Host-data / catalog lineage from API metrics_list[].type */
  type?: string | null;
};

type JobSummaryRow = {
  jid?: string | number;
  username?: string;
  account?: string;
  start_time?: string | null;
  end_time?: string | null;
  runtime?: string | number | null;
  timelimit?: string | number | null;
  queue?: string;
  jobname?: string;
  state?: string;
  ncores?: string | number | null;
  nhosts?: string | number | null;
  performance?: JobDetailPerformanceBadge | null;
};

type XaltLibsetEntry = [string, string];
type XaltData = {
  exec_path?: string[];
  cwd?: string[];
  libset?: XaltLibsetEntry[];
};

type JobDetailViewData = JobDetailResponse & {
  job_data?: JobSummaryRow;
  host_list?: string[];
  fsio?: Record<string, Array<number | null>>;
  xalt_data?: XaltData;
  schema?: Record<string, string[] | string>;
  client_url?: string | null;
  server_url?: string | null;
  gpu_active?: string | number | null;
  gpu_utilization_max?: string | number | null;
  gpu_utilization_mean?: string | number | null;
  gpu_count?: string | number | null;
  gpu_inventory?: Array<{
    host?: string;
    dev?: string;
    type?: string;
    util_max?: number | null;
    util_mean?: number | null;
    power_max_w?: number | null;
    sample_count?: number | null;
  }>;
  multiprecision_cpu_plot_item?: BokehJsonItem | null;
  multiprecision_cpu_unavailable_reason?: string | null;
  multiprecision_gpu_plot_item?: BokehJsonItem | null;
  multiprecision_gpu_unavailable_reason?: string | null;
  metrics_list?: JobMetricDisplayRow[];
  proc_list?: ProcListEntry[];
  staff_metrics_distinct_time_count?: string | number | null;
  staff_artifact_contract?: JobDetailResponse["staff_artifact_contract"];
};

type PlotPanelProps = {
  item?: BokehJsonItem | null;
  id: string;
  plotName: string;
  unavailableReason?: string | null;
  isLoading: boolean;
  /** Default ``"width"``; set false for fixed-size pies that must not stretch. */
  maximizeInContainer?: boolean | "width";
  onPlotReadyChange?: (ready: boolean) => void;
  /** When false, skip IntersectionObserver gate (needed for print prep embeds). */
  deferEmbedUntilVisible?: boolean;
  /** Print prep: suppress global resize/maximize storms. */
  previewMode?: boolean;
  /** Print prep: one-shot resize + canvas wait before ready (with previewMode). */
  printCaptureLayout?: boolean;
  /** Print prep: stagger concurrent embed_item starts. */
  embedStaggerIndex?: number;
};

/** Stagger indices for rank-0 print-mounted embeds. */
const PRINT_EMBED_STAGGER: Record<JobDetailPrintPlotKey, number> = {
  summary_plot: 0,
  roofline: 1,
  gpu_roofline: 2,
  multiprecision_cpu: 3,
  multiprecision_gpu: 4,
};

type PlotPanelInfo = {
  key: JobPlotConfig["panelKey"];
  item: BokehJsonItem | null;
  isLoading: boolean;
  id: string;
  plotName: string;
  unavailableReason: string | null;
};

const JOB_DETAIL_ANALYSIS_TABS: ReadonlySet<JobAnalysisTab> = new Set([
  "metrics",
  "summary",
  "roofline",
  "multiprecisionMix",
  "processes",
  "execHosts",
  "device",
]);

function fsioResourceLabel(key: string): string {
  if (key === "llite") return "Lustre";
  if (key === "nfs") return "NFS";
  if (key === "beegfs") return "BeeGFS";
  return key;
}

/**
 * Metric value text, or the reason it has none. The API already applies the
 * audience split (researchers only get reasons they should see, otherwise
 * null), so any reason present is shown as is; a valued row may carry a
 * quality note (staff) that follows the value.
 */
function formatJobMetricCell(
  obj: JobMetricCell & { metric?: string },
  ncores?: string | number | null,
  gpuCount?: string | number | null,
): string {
  if (obj.value == null || obj.value === "") {
    return obj.no_data_reason || "Data not available.";
  }
  const value = formatJobMetricValue(obj, ncores, gpuCount);
  return obj.no_data_reason ? `${value} (${obj.no_data_reason})` : value;
}

/** DCGM clock event reason bitmask metrics shown as named flags. */
const GPU_CLOCK_REASON_METRICS = new Set([
  "max_gpu_clock_event_reasons",
  "gpu_clock_reasons_or",
]);

function formatJobMetricValue(
  obj: JobMetricCell & { metric?: string },
  ncores?: string | number | null,
  gpuCount?: string | number | null,
): string {
  if (obj.metric && GPU_CLOCK_REASON_METRICS.has(obj.metric)) {
    const decoded = formatGpuClockThrottleReasons(Number(obj.value));
    if (decoded) return decoded;
  }
  const formatted = formatDecimalStandard(obj.value);
  if (
    obj.metric === "avg_cpuusage" &&
    ncores != null &&
    ncores !== "" &&
    !Number.isNaN(Number(ncores))
  ) {
    return `${formatted} out of ${formatDecimalStandard(ncores)}`;
  }
  if (
    (obj.metric === "detail_gpu_util_mean" || obj.metric === "detail_gpu_util_max") &&
    gpuCount != null &&
    gpuCount !== "" &&
    !Number.isNaN(Number(gpuCount))
  ) {
    const outOf = Number(gpuCount) * 100;
    return `${formatted} out of ${formatDecimalStandard(outOf)}`;
  }
  return formatted;
}

function showMetricUnitsSuffix(
  obj: JobMetricDisplayRow,
): boolean {
  if (!obj.units) return false;
  // Decoded throttle flags are prose; hide the wire units [#].
  if (
    obj.metric &&
    GPU_CLOCK_REASON_METRICS.has(obj.metric) &&
    obj.value != null &&
    obj.value !== "" &&
    formatGpuClockThrottleReasons(Number(obj.value))
  ) {
    return false;
  }
  return true;
}

const EFFECTIVE_VECTOR_WIDTH_METRIC = "avg_vector_width_combined";
const EFFECTIVE_VECTOR_WIDTH_LABEL = "Effective vector width (DP / SP)";

/** Combine DP/SP effective vector width into one Metrics-tab display row. */
function buildMetricsDisplayList(metrics: JobMetricDisplayRow[]): JobMetricDisplayRow[] {
  const width64 = metrics.find((m) => m.metric === "avg_vector_width_64b");
  const width32 = metrics.find((m) => m.metric === "avg_vector_width_32b");
  if (!width64 && !width32) {
    return metrics;
  }

  const dpFormatted =
    width64?.value != null && width64.value !== ""
      ? formatDecimalStandard(width64.value)
      : null;
  const spFormatted =
    width32?.value != null && width32.value !== ""
      ? formatDecimalStandard(width32.value)
      : null;
  let combinedValue: string | number | null = null;
  if (dpFormatted != null && spFormatted != null) {
    combinedValue = `${dpFormatted} / ${spFormatted}`;
  } else if (dpFormatted != null) {
    combinedValue = dpFormatted;
  } else if (spFormatted != null) {
    combinedValue = spFormatted;
  }

  const combined: JobMetricDisplayRow = {
    metric: EFFECTIVE_VECTOR_WIDTH_METRIC,
    value: combinedValue,
    units: null,
    type: width64?.type ?? width32?.type ?? "pmc",
    no_data_reason:
      combinedValue == null
        ? width64?.no_data_reason || width32?.no_data_reason || null
        : null,
  };

  const out: JobMetricDisplayRow[] = [];
  let inserted = false;
  for (const row of metrics) {
    if (row.metric === "avg_vector_width_64b" || row.metric === "avg_vector_width_32b") {
      if (!inserted) {
        out.push(combined);
        inserted = true;
      }
      continue;
    }
    out.push(row);
  }
  return out;
}

function resolveGpuCountForDisplay(
  gpuCount: string | number | null | undefined,
  metricsList: JobMetricDisplayRow[],
): string | number | null {
  if (gpuCount != null && gpuCount !== "" && !Number.isNaN(Number(gpuCount))) {
    return gpuCount;
  }
  const detail = metricsList.find((m) => m.metric === "detail_gpu_count");
  if (detail?.value != null && detail.value !== "" && !Number.isNaN(Number(detail.value))) {
    return detail.value;
  }
  return null;
}

function analysisTabFromSearchParams(
  searchParams: URLSearchParams | { get: (key: string) => string | null },
): JobAnalysisTab {
  const rawTab = readTabFromSearchParams(searchParams, "tab", "metrics");
  return JOB_DETAIL_ANALYSIS_TABS.has(rawTab as JobAnalysisTab)
    ? (rawTab as JobAnalysisTab)
    : "metrics";
}

function buildJobDetailTitle({
  error,
  loading,
  data,
  pk,
}: {
  error: string | null;
  loading: boolean;
  data: JobDetailViewData | null;
  pk: string;
}): string {
  if (error) return pk ? `Job ${pk} (error)` : "Job detail";
  if (loading && pk) return `Loading job ${pk}`;
  if (data?.job_data?.jid) return `Job ${data.job_data.jid}`;
  return pk ? `Job ${pk}` : "Job detail";
}

function renderJobEntityLink(
  value: string | undefined,
  to: string,
  fallbackText: string,
): ReactNode {
  return value ? <TextLink href={to}>{value}</TextLink> : fallbackText;
}

const PlotPanel = memo(function PlotPanel({
  item,
  id,
  plotName,
  unavailableReason,
  isLoading,
  maximizeInContainer = "width",
  onPlotReadyChange,
  deferEmbedUntilVisible,
  previewMode,
  printCaptureLayout,
  embedStaggerIndex,
}: PlotPanelProps) {
  const plotDescId = `${id}-plot-desc`;
  return (
    <div className="relative min-w-0 w-full">
      <p id={plotDescId} className="sr-only">
        Interactive performance chart. Scales to the available width. Numerical detail may not be read
        by assistive technology.
      </p>
      <BokehEmbed
        item={item}
        id={id}
        plotName={plotName}
        unavailableReason={unavailableReason}
        isLoadingExternal={isLoading}
        wrapperClassName="job-detail-plot-embed w-full min-w-0 min-h-[340px]"
        ariaDescribedBy={plotDescId}
        maximizeInContainer={maximizeInContainer}
        onPlotReadyChange={onPlotReadyChange}
        deferEmbedUntilVisible={deferEmbedUntilVisible}
        previewMode={previewMode}
        printCaptureLayout={printCaptureLayout}
        embedStaggerIndex={embedStaggerIndex}
      />
    </div>
  );
});

export default function JobDetail() {
  const session = useSession();
  const isStaff = !!session?.is_staff;
  const { flatParams } = useMachineRouteParams();
  const pk = flatParams.pk ?? "";
  const rawSearchParams = useSearchParams();
  const pathname = usePathname();
  const {
    data: jobDetailData,
    error,
    initialLoading,
    detailBusy,
    detailsLoading,
    detailFetchWarning,
    loadFullDetail,
    loadDetailWithoutDeferParts,
    refetchDetail,
  } = useJobDetailQuery(pk);
  const data = jobDetailData as JobDetailViewData | null;
  const [analysisTab, setAnalysisTabState] = useState<JobAnalysisTab>(() =>
    analysisTabFromSearchParams(rawSearchParams),
  );
  const [printLayoutActive, setPrintLayoutActive] = useState(false);
  const [printIncludesPlots, setPrintIncludesPlots] = useState(false);
  const [printPreparing, setPrintPreparing] = useState(false);
  const [printNoDataOpen, setPrintNoDataOpen] = useState(false);
  const [gpuInventoryOpen, setGpuInventoryOpen] = useState(false);
  const [metricsNotComputedOpen, setMetricsNotComputedOpen] = useState<
    Partial<Record<JobMetricSourceSectionId, boolean>>
  >({});
  const [printEmbedReady, setPrintEmbedReady] = useState<
    Partial<Record<JobDetailPrintPlotKey, boolean>>
  >({});
  const [printFrozenPlots, setPrintFrozenPlots] = useState<JobPlotsState | null>(null);
  const [printFrozenMp, setPrintFrozenMp] = useState<PrintMultiprecisionFreeze | null>(
    null,
  );
  /** React-owned PNG data URLs for print, keyed by embed id; never mutate embed divs. */
  const [printPlotSnapshots, setPrintPlotSnapshots] = useState<Record<string, string>>(
    {},
  );
  const [printSnapshotsReady, setPrintSnapshotsReady] = useState(false);
  const printOpenedRef = useRef(false);
  const printFinishStartedRef = useRef(false);
  const printPrepStartedAtRef = useRef<number | null>(null);
  const printAfterPrintCleanupRef = useRef<(() => void) | null>(null);
  const printIncludesPlotsRef = useRef(false);
  const [printPollTick, setPrintPollTick] = useState(0);

  useEffect(() => {
    setAnalysisTabState(analysisTabFromSearchParams(rawSearchParams));
    // Re-sync tab from URL when navigating to a different job identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- pk identity only
  }, [pk]);

  useEffect(() => {
    printAfterPrintCleanupRef.current?.();
    printAfterPrintCleanupRef.current = null;
    setPrintLayoutActive(false);
    setPrintIncludesPlots(false);
    printIncludesPlotsRef.current = false;
    setPrintPreparing(false);
    setPrintNoDataOpen(false);
    setPrintEmbedReady({});
    setPrintFrozenPlots(null);
    setPrintFrozenMp(null);
    setPrintPlotSnapshots({});
    setPrintSnapshotsReady(false);
    printOpenedRef.current = false;
    printFinishStartedRef.current = false;
    printPrepStartedAtRef.current = null;
  }, [pk]);

  const performanceSortRank = jobDetailPlotPerformanceSortRank(
    data?.job_data?.performance,
  );
  const performancePlotsReady = isJobDetailPlotsPerformanceReady(performanceSortRank);
  const plotGateMessage = jobDetailPlotGateMessage(performanceSortRank);
  const printMountsPlotPanels = printLayoutActive && printIncludesPlots;
  const plotSurfaceActive =
    printMountsPlotPanels || isJobDetailAnalysisPlotTab(analysisTab);

  const plotsEnabled =
    !!pk &&
    !initialLoading &&
    !error &&
    !!data &&
    performancePlotsReady &&
    (printLayoutActive ||
      analysisTab === "summary" ||
      analysisTab === "roofline");
  const { plots, plotsLoading, plotsFetchFailed, retryJobPlots } = useJobPlotsQuery(
    pk,
    plotsEnabled,
  );

  useEffect(() => {
    if (!printMountsPlotPanels) return;
    setPrintFrozenPlots((prev) => mergePrintPlotsFreeze(prev, plots));
  }, [printMountsPlotPanels, plots]);

  useEffect(() => {
    if (!printMountsPlotPanels || !data) return;
    const detailView = data as JobDetailViewData;
    setPrintFrozenMp((prev) =>
      mergePrintMultiprecisionFreeze(prev, {
        cpuItem: detailView.multiprecision_cpu_plot_item,
        cpuReason: detailView.multiprecision_cpu_unavailable_reason,
        gpuItem: detailView.multiprecision_gpu_plot_item,
        gpuReason: detailView.multiprecision_gpu_unavailable_reason,
      }),
    );
  }, [printMountsPlotPanels, data]);

  const plotsForPanels =
    printMountsPlotPanels && printFrozenPlots ? printFrozenPlots : plots;

  const hasDetailData = !!data;
  useEffect(() => {
    if (!pk || initialLoading || !hasDetailData || !plotSurfaceActive) return;
    if (!isJobDetailPlotPerformanceTransitional(performanceSortRank)) return;

    let attempts = 0;
    let cancelled = false;
    let timer: number | undefined;
    const tick = () => {
      if (cancelled) return;
      attempts += 1;
      void refetchDetail();
      if (attempts >= JOB_DETAIL_PERFORMANCE_POLL_MAX_ATTEMPTS) return;
      timer = window.setTimeout(tick, JOB_DETAIL_PERFORMANCE_POLL_INTERVAL_MS);
    };
    timer = window.setTimeout(tick, JOB_DETAIL_PERFORMANCE_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [
    pk,
    initialLoading,
    hasDetailData,
    plotSurfaceActive,
    performanceSortRank,
    refetchDetail,
  ]);

  useEffect(() => {
    if (!pk || initialLoading) return;
    if (printMountsPlotPanels || analysisTab === "multiprecisionMix") {
      // Keep multiprecision deferred until Performance Data rank 0.
      if (performancePlotsReady) {
        loadDetailWithoutDeferParts(["xalt", "proc"]);
      } else {
        loadDetailWithoutDeferParts(["xalt", "proc", "multiprecision"]);
      }
    } else if (analysisTab === "processes" || analysisTab === "execHosts") {
      loadDetailWithoutDeferParts(["multiprecision"]);
    } else if (analysisTab === "device") {
      loadFullDetail();
    }
  }, [
    analysisTab,
    printMountsPlotPanels,
    pk,
    initialLoading,
    performancePlotsReady,
    loadFullDetail,
    loadDetailWithoutDeferParts,
  ]);

  const markPrintEmbedReady = useCallback((key: JobDetailPrintPlotKey, ready: boolean) => {
    setPrintEmbedReady((prev) => {
      if (prev[key] === ready) return prev;
      return { ...prev, [key]: ready };
    });
  }, []);

  const endPrintLayout = useCallback(() => {
    printAfterPrintCleanupRef.current?.();
    printAfterPrintCleanupRef.current = null;
    setPrintLayoutActive(false);
    setPrintIncludesPlots(false);
    printIncludesPlotsRef.current = false;
    setPrintPreparing(false);
    setPrintEmbedReady({});
    setPrintFrozenPlots(null);
    setPrintFrozenMp(null);
    setPrintPlotSnapshots({});
    setPrintSnapshotsReady(false);
    printOpenedRef.current = false;
    printFinishStartedRef.current = false;
    printPrepStartedAtRef.current = null;
  }, []);

  /** Capture React-owned snapshots (if plots), then open print after paint. */
  const finishPrintPrep = useCallback(() => {
    if (printOpenedRef.current || printSnapshotsReady || printFinishStartedRef.current) {
      return;
    }
    printFinishStartedRef.current = true;
    if (printIncludesPlotsRef.current && pk) {
      void (async () => {
        await waitForPrintBokehCanvases(pk, { timeoutMs: 2500 });
        if (printOpenedRef.current) return;
        const snaps = captureJobDetailPrintBokehSnapshots(pk);
        setPrintPlotSnapshots(snaps);
        // Dispose only captured targets; keep live embeds when capture missed canvases.
        disposeJobDetailPrintBokehTargets(pk, Object.keys(snaps));
        setPrintPreparing(false);
        setPrintSnapshotsReady(true);
      })();
      return;
    }
    setPrintPlotSnapshots({});
    setPrintPreparing(false);
    setPrintSnapshotsReady(true);
  }, [pk, printSnapshotsReady]);

  useEffect(() => {
    if (!printSnapshotsReady || !printLayoutActive) return;
    if (printOpenedRef.current) return;
    printOpenedRef.current = true;

    let rafOuter = 0;
    let rafInner = 0;
    rafOuter = window.requestAnimationFrame(() => {
      rafInner = window.requestAnimationFrame(() => {
        const onAfterPrint = () => {
          endPrintLayout();
        };
        window.addEventListener("afterprint", onAfterPrint);
        const fallback = window.setTimeout(() => {
          endPrintLayout();
        }, JOB_DETAIL_PRINT_AFTERPRINT_FALLBACK_MS);
        printAfterPrintCleanupRef.current = () => {
          window.removeEventListener("afterprint", onAfterPrint);
          window.clearTimeout(fallback);
        };
        window.print();
      });
    });
    return () => {
      window.cancelAnimationFrame(rafOuter);
      window.cancelAnimationFrame(rafInner);
    };
  }, [printSnapshotsReady, printLayoutActive, endPrintLayout]);

  const startPrintPrep = useCallback(() => {
    const action = jobDetailPrintClickAction(performanceSortRank);
    if (action === "no_data") {
      setPrintNoDataOpen(true);
      return;
    }
    printAfterPrintCleanupRef.current?.();
    printAfterPrintCleanupRef.current = null;
    printOpenedRef.current = false;
    printFinishStartedRef.current = false;
    printPrepStartedAtRef.current = Date.now();
    setPrintEmbedReady({});
    setPrintFrozenPlots(null);
    setPrintFrozenMp(null);
    setPrintPlotSnapshots({});
    setPrintSnapshotsReady(false);
    setGpuInventoryOpen(true);
    const withPlots = action === "print_with_plots";
    printIncludesPlotsRef.current = withPlots;
    setPrintIncludesPlots(withPlots);
    setPrintLayoutActive(true);
    setPrintPreparing(true);
  }, [performanceSortRank]);

  useEffect(() => {
    if (!printPreparing || !printLayoutActive || !data) return;

    const detailView = data as JobDetailViewData;
    const plotsReadySource = plotsForPanels ?? plots;
    const mpCpuItem =
      printFrozenMp?.cpuItem ?? detailView.multiprecision_cpu_plot_item;
    const mpCpuReason =
      printFrozenMp?.cpuReason ?? detailView.multiprecision_cpu_unavailable_reason;
    const mpGpuItem =
      printFrozenMp?.gpuItem ?? detailView.multiprecision_gpu_plot_item;
    const mpGpuReason =
      printFrozenMp?.gpuReason ?? detailView.multiprecision_gpu_unavailable_reason;

    const multiprecisionSettled = isMultiprecisionPrintSettled({
      detailsLoading: printFrozenMp ? false : detailsLoading,
      cpuItem: mpCpuItem,
      cpuReason: mpCpuReason,
      gpuItem: mpGpuItem,
      gpuReason: mpGpuReason,
    });

    const summarySettled = isPrintScopedPlotSettled({
      loading: !!plotsReadySource?.summary_plot?.loading,
      item: plotsReadySource?.summary_plot?.plotItem,
      embedReady: !!printEmbedReady.summary_plot,
    });
    const rooflineSettled = isPrintScopedPlotSettled({
      loading: !!plotsReadySource?.roofline?.loading,
      item: plotsReadySource?.roofline?.plotItem,
      embedReady: !!printEmbedReady.roofline,
    });
    const gpuRooflineSettled = isPrintScopedPlotSettled({
      loading: !!plotsReadySource?.gpu_roofline?.loading,
      item: plotsReadySource?.gpu_roofline?.plotItem,
      embedReady: !!printEmbedReady.gpu_roofline,
    });
    const mpCpuSettled = isPrintScopedPlotSettled({
      loading:
        !printFrozenMp &&
        detailsLoading &&
        !mpCpuItem &&
        !mpCpuReason,
      item: mpCpuItem,
      embedReady: !!printEmbedReady.multiprecision_cpu,
    });
    const mpGpuSettled = isPrintScopedPlotSettled({
      loading:
        !printFrozenMp &&
        detailsLoading &&
        !mpGpuItem &&
        !mpGpuReason,
      item: mpGpuItem,
      embedReady: !!printEmbedReady.multiprecision_gpu,
    });

    const metricsCount = Array.isArray(detailView.metrics_list)
      ? detailView.metrics_list.length
      : 0;
    // Keep tables during post-print defer refetch; only block when blank + loading.
    const printMetricsReady = metricsCount > 0 || !detailsLoading;

    const ready = isJobDetailPrintReady({
      plotsLoading,
      plotsFetchFailed,
      summarySettled,
      rooflineSettled,
      gpuRooflineSettled,
      multiprecisionSettled: multiprecisionSettled && mpCpuSettled && mpGpuSettled,
      printMetricsOnly: !printIncludesPlots,
      plotsPayloadPresent: plots != null || printFrozenPlots != null,
      printMetricsReady,
    });

    const startedAt = printPrepStartedAtRef.current ?? Date.now();
    const timedOut = Date.now() - startedAt >= JOB_DETAIL_PRINT_READY_TIMEOUT_MS;

    if (ready || timedOut) {
      finishPrintPrep();
      return;
    }

    const remaining = JOB_DETAIL_PRINT_READY_TIMEOUT_MS - (Date.now() - startedAt);
    const timer = window.setTimeout(() => {
      setPrintPollTick((tick) => tick + 1);
    }, Math.min(250, Math.max(0, remaining)));
    return () => window.clearTimeout(timer);
  }, [
    printPreparing,
    printLayoutActive,
    printIncludesPlots,
    data,
    detailsLoading,
    plots,
    plotsForPanels,
    printFrozenPlots,
    printFrozenMp,
    plotsLoading,
    plotsFetchFailed,
    printEmbedReady,
    printPollTick,
    finishPrintPrep,
  ]);

  function setAnalysisTab(tab: JobAnalysisTab): void {
    setAnalysisTabState(tab);
    const current =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search)
        : new URLSearchParams(rawSearchParams.toString());
    replaceTabInHistory(
      pathname,
      current,
      "tab",
      tab === "metrics" ? null : tab,
    );
  }

  useDocumentTitle(buildJobDetailTitle({ error, loading: initialLoading, data, pk }));

  if (initialLoading) {
    return (
      <PageStateRoot state="loading" className="job-detail-skeleton" aria-busy="true">
        <span className="sr-only" role="status" aria-label="Loading job detail">
          Loading job detail
        </span>
        <Skeleton className="mb-3 h-10 w-1/2" />
        <div
          className="job-detail-skeleton-plot mb-4 rounded-lg border p-2"
          aria-hidden="true"
        >
          <Skeleton className="mb-2 h-4 w-2/3" />
          <Skeleton className="min-h-[320px] w-full rounded-md" />
        </div>
      </PageStateRoot>
    );
  }
  if (error) {
    return (
      <PageStateRoot state="error">
        <BannerErrorMessage message={error} />
      </PageStateRoot>
    );
  }
  if (!data) return <PageStateRoot state="empty" />;

  const detailData = data as JobDetailViewData;
  const job: JobSummaryRow = detailData.job_data ?? {};
  const {
    host_list = [],
    fsio = {},
    xalt_data = {},
    schema = {},
    client_url,
    server_url,
    gpu_active,
    gpu_utilization_max,
    gpu_utilization_mean,
    gpu_count,
    gpu_inventory = [],
    multiprecision_cpu_plot_item,
    multiprecision_cpu_unavailable_reason,
    multiprecision_gpu_plot_item,
    multiprecision_gpu_unavailable_reason,
    metrics_list = [],
    proc_list = [],
    staff_metrics_distinct_time_count: staffMetricsDistinctTimeCount,
    staff_artifact_contract: staffArtifactContract,
    is_shared_node: isSharedNode = false,
  } = detailData;

  const mpCpuItemForPanel =
    printMountsPlotPanels && printFrozenMp
      ? printFrozenMp.cpuItem
      : multiprecision_cpu_plot_item;
  const mpCpuReasonForPanel =
    printMountsPlotPanels && printFrozenMp
      ? printFrozenMp.cpuReason
      : multiprecision_cpu_unavailable_reason;
  const mpGpuItemForPanel =
    printMountsPlotPanels && printFrozenMp
      ? printFrozenMp.gpuItem
      : multiprecision_gpu_plot_item;
  const mpGpuReasonForPanel =
    printMountsPlotPanels && printFrozenMp
      ? printFrozenMp.gpuReason
      : multiprecision_gpu_unavailable_reason;

  const gpuStatsTableCellClass = {
    label: "border border-border",
    value: "border border-border text-right",
  };
  const gpuStatsRows = [
    {
      key: "gpu_count",
      label: "Total GPUs allocated:",
      value: formatDecimalStandard(gpu_count),
    },
    {
      key: "gpu_active",
      label: "Number of GPUs active:",
      value: formatDecimalStandard(gpu_active),
    },
    {
      key: "gpu_util_max",
      label: "Max GPU Utilization:",
      value:
        gpu_utilization_max != null && String(gpu_utilization_max) !== ""
          ? `${formatDecimalStandard(gpu_utilization_max)}%`
          : "",
    },
    {
      key: "gpu_util_mean",
      label: "Mean GPU Utilization:",
      value:
        gpu_utilization_mean != null && String(gpu_utilization_mean) !== ""
          ? `${formatDecimalStandard(gpu_utilization_mean)}%`
          : "",
    },
  ];
  const gpuUtilOutOf =
    gpu_count != null && Number(gpu_count) > 0
      ? Number(gpu_count) * 100
      : null;
  const gpuInventoryRows = Array.isArray(gpu_inventory) ? gpu_inventory : [];
  const gpuInventoryHasDeviceIds = gpuInventoryRows.some(
    (row) => row.dev != null && String(row.dev).trim() !== "",
  );
  const formatGpuDevCell = (dev: string | null | undefined): string => {
    if (dev == null || String(dev).trim() === "") {
      return "—";
    }
    return String(dev);
  };

  const hasDeviceData = Object.keys(schema).length > 0;
  const plotConfigByKey = JOB_PLOT_CONFIGS.reduce<Record<JobPlotConfigKey, JobPlotConfig>>((acc, config) => {
    acc[config.key] = config;
    return acc;
  }, {} as Record<JobPlotConfigKey, JobPlotConfig>);
  const plotPanels: PlotPanelInfo[] = JOB_PLOT_CONFIGS.map((config) => ({
    key: config.panelKey,
    item: plotsForPanels?.[config.key]?.plotItem ?? null,
    isLoading: !!plotsForPanels?.[config.key]?.loading,
    id: `${config.idPrefix}-${pk}`,
    plotName:
      config.key === "gpu_roofline"
        ? gpuRooflinePlotName(plotsForPanels?.[config.key]?.bwAxis)
        : config.plotName,
    unavailableReason: plotsForPanels?.[config.key]?.unavailableReason ?? null,
  }));

  const metricsListFull: JobMetricDisplayRow[] = buildMetricsDisplayList(
    (metrics_list || []) as JobMetricDisplayRow[],
  );
  const metricsSourceSections = groupJobMetricsBySourceSection(metricsListFull);
  const gpuCountForMetrics = resolveGpuCountForDisplay(gpu_count, metrics_list || []);
  const wattHoursHasGpu = jobHasGpuForWattHoursLabel(gpuCountForMetrics);
  const wattHoursMetric = (metrics_list || []).find(
    (m) => m.metric === "job_cpu_gpu_watt_hours" && m.value != null,
  );
  const procTable = buildProcTable(
    (proc_list || []) as ProcListEntry[],
    formatDecimalStandard,
  );

  function metricTableRows(list: JobMetricDisplayRow[]): ReactNode {
    return list.map((obj) => (
      <TableRow key={obj.metric}>
        <TableHead scope="row">
          <VariableInfoLabel
            variableName={
              obj.metric === EFFECTIVE_VECTOR_WIDTH_METRIC
                ? "avg_vector_width_64b"
                : obj.metric
            }
            labelText={
              obj.metric === EFFECTIVE_VECTOR_WIDTH_METRIC
                ? EFFECTIVE_VECTOR_WIDTH_LABEL
                : obj.metric === "job_cpu_gpu_watt_hours"
                  ? getJobWattHoursShortLabel(wattHoursHasGpu)
                  : getJobMetricShortLabel(obj.metric)
            }
            enableHelp
            isSharedNode={isSharedNode}
            suffixBeforeHelp={
              showMetricUnitsSuffix(obj) ? (
                <span className="font-normal whitespace-nowrap text-muted-foreground">
                  [{obj.units}]
                </span>
              ) : null
            }
          />
        </TableHead>
        <TableCell
          className={cn(
            JOB_DETAIL_METRICS_VALUE_CELL_CLASS,
            obj.value != null && obj.value !== "" ? "" : "text-muted-foreground",
          )}
        >
          {formatJobMetricCell(obj, job.ncores, gpuCountForMetrics)}
        </TableCell>
      </TableRow>
    ));
  }

  function renderMetricRowTables(
    sectionId: string,
    rows: JobMetricDisplayRow[],
    captionKind: "valued" | "not-computed",
  ): ReactNode {
    const left = rows.filter((_, index) => index % 2 === 0);
    const right = rows.filter((_, index) => index % 2 === 1);
    const kindLabel =
      captionKind === "not-computed" ? "not-computed " : "";
    if (right.length === 0) {
      return (
        <Table className={JOB_DETAIL_METRICS_TABLE_CLASS}>
          <TableCaption className="sr-only">
            Job-level {sectionId} {kindLabel}metrics for job {job.jid}
          </TableCaption>
          <TableBody>{metricTableRows(left)}</TableBody>
        </Table>
      );
    }
    return (
      <div className="job-detail-metrics-two-col grid gap-3 lg:grid-cols-2">
        <div>
          <Table className={JOB_DETAIL_METRICS_TABLE_CLASS}>
            <TableCaption className="sr-only">
              Job-level {sectionId} {kindLabel}metrics for job {job.jid} (column 1)
            </TableCaption>
            <TableBody>{metricTableRows(left)}</TableBody>
          </Table>
        </div>
        <div>
          <Table className={JOB_DETAIL_METRICS_TABLE_CLASS}>
            <TableCaption className="sr-only">
              Job-level {sectionId} {kindLabel}metrics for job {job.jid} (column 2)
            </TableCaption>
            <TableBody>{metricTableRows(right)}</TableBody>
          </Table>
        </div>
      </div>
    );
  }

  function renderMetricsSectionTables(
    sectionId: JobMetricSourceSectionId,
    rows: JobMetricDisplayRow[],
  ): ReactNode {
    if (rows.length === 0) {
      return <p className="text-muted-foreground mb-0">Data not available.</p>;
    }
    const { valued, notComputed } = partitionJobMetricRows(rows);
    const notComputedOpen =
      printLayoutActive || !!metricsNotComputedOpen[sectionId];
    return (
      <>
        {valued.length > 0
          ? renderMetricRowTables(sectionId, valued, "valued")
          : null}
        {notComputed.length > 0 ? (
          <Collapsible
            className={cn(
              "job-detail-metrics-not-computed rounded-lg border",
              valued.length > 0 ? "mt-3" : "",
            )}
            open={notComputedOpen}
            onOpenChange={(open) => {
              if (printLayoutActive) return;
              setMetricsNotComputedOpen((prev) => ({
                ...prev,
                [sectionId]: open,
              }));
            }}
          >
            <CollapsibleTrigger className="w-full cursor-pointer px-3 py-2 text-left text-sm font-medium">
              Metrics not computed ({formatDecimalStandard(notComputed.length)})
            </CollapsibleTrigger>
            <CollapsibleContent className="px-3 pb-2">
              {renderMetricRowTables(sectionId, notComputed, "not-computed")}
            </CollapsibleContent>
          </Collapsible>
        ) : null}
      </>
    );
  }

  function renderSinglePlotPanel(
    config: JobPlotConfig | undefined,
    isTabActive: boolean,
    printReadyKey: JobDetailPrintPlotKey,
  ): ReactNode {
    if (!config) return null;
    const panel = plotPanels.find((p) => p.key === config.panelKey);
    if (!panel) return null;

    // Print hides unavailable plots and shows snapshots as img, keeping the live embed when capture missed.
    if (printLayoutActive && printIncludesPlots) {
      if (panel.unavailableReason || !panel.item) {
        return null;
      }
      const snap = printPlotSnapshots[panel.id];
      if (printSnapshotsReady && snap) {
        return (
          <div key={config.key} className="mb-3 w-full min-w-0 box-border">
            <h3 className="text-base font-medium">{panel.plotName}</h3>
            <img
              src={snap}
              alt={panel.plotName}
              className="job-detail-print-plot-snapshot w-full h-auto max-w-full"
            />
          </div>
        );
      }
    }

    const mountPlot = isTabActive || printMountsPlotPanels;
    return (
      <div key={config.key} className="mb-3 w-full min-w-0 box-border">
        <h3 className="text-base font-medium">{config.plotName}</h3>
        {mountPlot ? (
          <PlotPanel
            item={panel.item}
            id={panel.id}
            plotName={panel.plotName}
            unavailableReason={panel.unavailableReason}
            isLoading={panel.isLoading}
            onPlotReadyChange={(ready) => markPrintEmbedReady(printReadyKey, ready)}
            deferEmbedUntilVisible={printMountsPlotPanels ? false : undefined}
            previewMode={printMountsPlotPanels || undefined}
            printCaptureLayout={printMountsPlotPanels || undefined}
            embedStaggerIndex={
              printMountsPlotPanels ? PRINT_EMBED_STAGGER[printReadyKey] : undefined
            }
          />
        ) : null}
      </div>
    );
  }

  return (
    <PageStateRoot
      state={contentPageState({ busy: detailBusy || detailsLoading, empty: false })}
      className="job-detail-page"
      data-job-detail-print={printLayoutActive ? "1" : undefined}
      data-job-detail-print-plots={
        printLayoutActive ? (printIncludesPlots ? "1" : "0") : undefined
      }
      data-job-detail-print-preparing={printPreparing ? "1" : undefined}
    >
      <Dialog open={printNoDataOpen} onOpenChange={setPrintNoDataOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Unable to print</DialogTitle>
            <DialogDescription>{JOB_DETAIL_PRINT_NO_DATA_MESSAGE}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <DialogClose render={<Button type="button" variant="outline" />}>
              OK
            </DialogClose>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <PageBreadcrumbs
          items={[
            { label: "Browse", to: "/machine/" },
            { label: `Job ${job.jid}` },
          ]}
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="job-detail-print-button shrink-0"
          onClick={startPrintPrep}
          disabled={printPreparing || printLayoutActive}
          aria-busy={printPreparing || undefined}
        >
          <Printer className="size-4" aria-hidden="true" />
          Print
        </Button>
      </div>
      {printPreparing ? (
        <p className="mb-2 text-sm text-muted-foreground" role="status" aria-live="polite">
          Preparing print…
        </p>
      ) : null}
      {detailBusy ? (
        <p className="mb-2 text-sm text-muted-foreground" role="status" aria-live="polite">
          Updating job detail…
        </p>
      ) : null}
      {detailFetchWarning ? (
        <Alert className="mb-3 border-amber-200 bg-amber-50 text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100" role="status">
          <AlertDescription className="text-sm">
            Some job details could not be loaded. Showing partial data from a quick load.
          </AlertDescription>
        </Alert>
      ) : null}

      <section id="job-detail-glance" className="mb-4" aria-labelledby="job-detail-glance-heading">
        <h2 id="job-detail-glance-heading" className="text-lg font-medium">
          Job overview
        </h2>
        <Card className="mb-0">
          <CardContent>
            <div className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
              <div>
                <div className="text-muted-foreground-foreground">Job ID</div>
                <div data-testid="job-detail-jid">{job.jid}</div>
              </div>
              <div>
                <div className="text-muted-foreground">Status</div>
                <div>{job.state}</div>
              </div>
              <div>
                <div className="text-muted-foreground">Run time (s)</div>
                <div>{formatDecimalStandard(job.runtime)}</div>
              </div>
              <div>
                <div className="text-muted-foreground">Queue</div>
                <div>
                  {renderJobEntityLink(
                    job.queue,
                    `/machine/queue/${encodeURIComponent(String(job.queue ?? ""))}/`,
                    ""
                  )}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">User</div>
                <div>
                  {renderJobEntityLink(
                    job.username,
                    `/machine/username/${encodeURIComponent(String(job.username ?? ""))}/`,
                    "Unknown"
                  )}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">Project</div>
                <div>
                  {renderJobEntityLink(
                    job.account,
                    `/machine/account/${encodeURIComponent(String(job.account ?? ""))}/`,
                    "None"
                  )}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">Cores / nodes</div>
                <div>
                  {formatDecimalStandard(job.ncores)} / {formatDecimalStandard(job.nhosts)}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">Start</div>
                <div>{formatDateTime(job.start_time)}</div>
              </div>
              <div>
                <div className="text-muted-foreground">End</div>
                <div>{formatDateTime(job.end_time)}</div>
              </div>
              <div className="col-span-full">
                <div className="text-muted-foreground">Job name</div>
                <div>{job.jobname}</div>
              </div>
              {isStaff ? (
                <div className="col-span-full space-y-2">
                  <div>
                    <div className="text-muted-foreground">
                      <VariableInfoLabel
                        variableName="metrics_distinct_time_count"
                        labelText="Sample Count"
                        enableHelp
                      />
                    </div>
                    <div>
                      {staffMetricsDistinctTimeCount != null &&
                      String(staffMetricsDistinctTimeCount) !== ""
                        ? formatDecimalStandard(staffMetricsDistinctTimeCount)
                        : "Not computed yet."}
                    </div>
                  </div>
                  {staffArtifactContract ? (
                    <div>
                      <div className="text-muted-foreground">
                        <VariableInfoLabel
                          variableName="staff_artifact_contract"
                          labelText="Artifact schema"
                          enableHelp
                        />
                      </div>
                      <div>
                        Runtime schema: plot {staffArtifactContract.current_plot}, detail{" "}
                        {staffArtifactContract.current_detail}
                      </div>
                      <div>
                        Stored schema column: plot{" "}
                        {formatArtifactSchemaList(staffArtifactContract.db_plot)}, detail{" "}
                        {formatArtifactSchemaList(staffArtifactContract.db_detail)}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </CardContent>
        </Card>
      </section>

      <section id="job-detail-resources" className="mb-4" aria-labelledby="job-detail-resources-heading">
        <h2 id="job-detail-resources-heading" className="text-lg font-medium">
          Resources
        </h2>
        <div className="job-detail-resources-cards flex max-w-4xl flex-col gap-3">
          {wattHoursMetric ? (
            <Card className="job-detail-resources-card mb-0" data-resources-block="watt-hours">
              <CardContent>
                <Table className="mb-0 border text-sm">
                  <TableCaption className="sr-only">
                    {wattHoursHasGpu
                      ? `CPU and GPU energy for job ${job.jid}`
                      : `CPU energy for job ${job.jid}`}
                  </TableCaption>
                  <TableBody>
                    <TableRow>
                      <TableCell className="border border-border">
                        <b>{getJobWattHoursResourcesTitle(wattHoursHasGpu)}</b>
                      </TableCell>
                      <TableCell className="border border-border text-right">
                        {formatDecimalStandard(wattHoursMetric.value)}
                        {wattHoursMetric.units ? ` ${wattHoursMetric.units}` : ""}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          ) : null}

          {(detailsLoading ||
            gpu_active != null ||
            gpu_count != null ||
            gpu_utilization_max != null ||
            gpu_utilization_mean != null ||
            gpuInventoryRows.length > 0) && (
            <Card className="job-detail-resources-card mb-0" data-resources-block="gpu">
              <CardContent className="space-y-3">
                <h3 className="text-base font-medium">GPU Information</h3>
                {detailsLoading &&
                gpu_active == null &&
                gpu_count == null &&
                gpuInventoryRows.length === 0 ? (
                  <p className="text-muted-foreground mb-0" role="status">
                    Loading GPU statistics…
                  </p>
                ) : (
                  <>
                    <Table className="mb-0 border text-sm">
                      <TableBody>
                        {gpuStatsRows.map((row) => (
                          <TableRow key={row.key}>
                            <TableCell className={gpuStatsTableCellClass.label}>
                              <b>{row.label}</b>
                            </TableCell>
                            <TableCell className={gpuStatsTableCellClass.value}>
                              {row.value}
                              {row.key === "gpu_util_max" &&
                              gpuUtilOutOf != null &&
                              row.value
                                ? ` (sum of per-GPU %; out of ${formatDecimalStandard(gpuUtilOutOf)})`
                                : null}
                              {row.key === "gpu_util_mean" &&
                              gpuUtilOutOf != null &&
                              row.value
                                ? ` (sum of per-GPU %; out of ${formatDecimalStandard(gpuUtilOutOf)})`
                                : null}
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                    {gpuInventoryRows.length > 0 ? (
                      <Collapsible
                        className="job-detail-gpu-inventory rounded-lg border px-3 py-2"
                        open={gpuInventoryOpen}
                        onOpenChange={setGpuInventoryOpen}
                      >
                        <CollapsibleTrigger className="cursor-pointer text-left text-sm font-medium">
                          GPU inventory ({formatDecimalStandard(gpuInventoryRows.length)} device
                          {gpuInventoryRows.length === 1 ? "" : "s"})
                          <span className="ms-2 text-sm font-normal text-muted-foreground">
                            — expand for per-host device rows
                          </span>
                        </CollapsibleTrigger>
                        <CollapsibleContent className="mt-2">
                          <p className="text-muted-foreground text-xs mb-2">
                            {gpuInventoryHasDeviceIds
                              ? "One row per host device. Utilization is percent of that GPU (0–100); job totals above sum across devices."
                              : "Node-aggregate GPU telemetry (per-device IDs were not stored for this job). Dev shows — until new ingest preserves device identity."}
                          </p>
                          <Table className="mb-0 border text-sm">
                            <TableHeader>
                              <TableRow>
                                <TableHead>Host</TableHead>
                                <TableHead>Dev</TableHead>
                                <TableHead className="text-right">Max util %</TableHead>
                                <TableHead className="text-right">Mean util %</TableHead>
                                <TableHead className="text-right">Peak power W</TableHead>
                              </TableRow>
                            </TableHeader>
                            <TableBody>
                              {gpuInventoryRows.map((row, idx) => (
                                <TableRow key={`${row.host ?? ""}-${row.dev ?? ""}-${idx}`}>
                                  <TableCell>{row.host ?? "—"}</TableCell>
                                  <TableCell>{formatGpuDevCell(row.dev)}</TableCell>
                                  <TableCell className="text-right">
                                    {row.util_max != null
                                      ? formatDecimalStandard(row.util_max)
                                      : "—"}
                                  </TableCell>
                                  <TableCell className="text-right">
                                    {row.util_mean != null
                                      ? formatDecimalStandard(row.util_mean)
                                      : "—"}
                                  </TableCell>
                                  <TableCell className="text-right">
                                    {row.power_max_w != null
                                      ? formatDecimalStandard(row.power_max_w)
                                      : "—"}
                                  </TableCell>
                                </TableRow>
                              ))}
                            </TableBody>
                          </Table>
                        </CollapsibleContent>
                      </Collapsible>
                    ) : null}
                  </>
                )}
              </CardContent>
            </Card>
          )}

          <Card className="job-detail-resources-card mb-0" data-resources-block="shared-fs">
            <CardContent className="space-y-3">
              <h3 className="text-base font-medium">Shared File Systems</h3>
              <Table className="mb-0 border text-sm">
                <TableCaption className="sr-only">
                  Shared file system I/O for job {job.jid}
                </TableCaption>
                <TableHeader>
                  <TableRow>
                    <TableHead scope="col">Shared File System</TableHead>
                    <TableHead scope="col">MB Read</TableHead>
                    <TableHead scope="col">MB Written</TableHead>
                    <TableHead scope="col">Peak MB/s</TableHead>
                    <TableHead scope="col">Peak IOPS</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {detailsLoading ? (
                    <TableRow>
                      <TableCell colSpan={5} className="text-muted-foreground">
                        Loading shared file system data…
                      </TableCell>
                    </TableRow>
                  ) : Object.keys(fsio).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={5} className="text-muted-foreground">
                        Data not available.
                      </TableCell>
                    </TableRow>
                  ) : (
                    Object.entries(fsio).map(([key, val]) => (
                      <TableRow key={key}>
                        <TableCell>
                          <b>{fsioResourceLabel(key)}</b>
                        </TableCell>
                        <TableCell>{formatDecimalStandard((val as Array<number | null>)[0])}</TableCell>
                        <TableCell>{formatDecimalStandard((val as Array<number | null>)[1])}</TableCell>
                        <TableCell>
                          {(val as Array<number | null>)[2] != null &&
                          !Number.isNaN((val as Array<number | null>)[2])
                            ? formatDecimalStandard((val as Array<number | null>)[2])
                            : "—"}
                        </TableCell>
                        <TableCell>
                          {(val as Array<number | null>)[3] != null &&
                          !Number.isNaN((val as Array<number | null>)[3])
                            ? formatDecimalStandard((val as Array<number | null>)[3])
                            : "—"}
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>

          {(isSafeHttpUrl(client_url) || isSafeHttpUrl(server_url)) && (
            <Card
              className="job-detail-resources-card job-detail-print-hide mb-0"
              data-resources-block="logs"
            >
              <CardContent>
                <h3 className="mb-3 text-base font-medium">Client / Server logs</h3>
                <div className="flex flex-wrap gap-2">
                  {isSafeHttpUrl(client_url) && (
                    <a
                      href={client_url!}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
                    >
                      Client Logs
                    </a>
                  )}
                  {isSafeHttpUrl(server_url) && (
                    <a
                      href={server_url!}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
                    >
                      Server Logs
                    </a>
                  )}
                </div>
              </CardContent>
            </Card>
          )}
        </div>
      </section>

      <section
        id="job-detail-analysis"
        className="mb-4"
        aria-labelledby="job-detail-analysis-heading"
      >
        <h2 id="job-detail-analysis-heading" className="text-lg font-medium">
          Job data
        </h2>
        <Tabs
          value={analysisTab}
          onValueChange={(value) => setAnalysisTab(value as JobAnalysisTab)}
        >
          <TabsList
            variant="line"
            className="job-detail-analysis-tablist sticky top-0 z-[var(--z-sticky-inpage)] mb-0 w-full justify-start overflow-x-auto border-b border-border bg-background pt-[0.35rem] [scrollbar-width:thin] flex-nowrap"
            aria-label="Job data views"
          >
            <TabsTrigger value="metrics">Metrics</TabsTrigger>
            <TabsTrigger value="summary">Summary plots</TabsTrigger>
            <TabsTrigger value="roofline">Roofline</TabsTrigger>
            <TabsTrigger value="multiprecisionMix">Multiprecision Mix</TabsTrigger>
            <TabsTrigger value="processes">Processes</TabsTrigger>
            <TabsTrigger value="execHosts">Execution and hosts</TabsTrigger>
            <TabsTrigger value="device">Device data</TabsTrigger>
          </TabsList>
        <div className="job-detail-analysis-panel rounded-b-lg border border-t-0 bg-background p-3">
          <TabsContent
            value="summary"
            keepMounted={printMountsPlotPanels}
            {...(printMountsPlotPanels
              ? ({ hidden: false, inert: false } as { hidden: boolean; inert: boolean })
              : {})}
            className="job-detail-single-plot-pane job-detail-print-scoped-panel job-detail-print-plots-rank0-only mt-0 [&_.job-detail-plots-intro]:mx-0 [&_.job-detail-plots-intro]:max-w-none [&_.job-detail-plots-intro]:text-start"
          >
            <h2 className="job-detail-print-only mb-2 text-lg font-medium">Summary plots</h2>
            {plotGateMessage ? (
              <TabStatusMessage role="status">{plotGateMessage}</TabStatusMessage>
            ) : (
              <>
                {plotsLoading ? (
                  <p className="mb-2 text-sm text-muted-foreground job-detail-print-hide" role="status">
                    Loading job plots…
                  </p>
                ) : null}
                {plotsFetchFailed ? (
                  <Alert className="mb-2 border-amber-200 bg-amber-50 py-2 text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100 job-detail-print-hide" role="alert">
                    <AlertDescription className="text-sm">
                      <p className="mb-2">Job plots could not be loaded. The table and metrics below are unchanged.</p>
                      <Button type="button" variant="outline" size="sm" onClick={retryJobPlots}>
                        Retry plots
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : null}
                <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted-foreground job-detail-print-hide">
                  <span>Metric help (also hover the blue ? on each subplot):</span>
                  <VariableInfoLabel
                    variableName="cpu"
                    labelText="CPU"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                  <VariableInfoLabel
                    variableName="mem"
                    labelText="Memory"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                  <VariableInfoLabel
                    variableName="nv_gpu_util"
                    labelText="GPU util"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                  <VariableInfoLabel
                    variableName="nv_gpu_link_gbs"
                    labelText="GPU link"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                  <VariableInfoLabel
                    variableName="node_power_est_w"
                    labelText="Node power"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                  <VariableInfoLabel
                    variableName="summary_hardware_error_rates"
                    labelText="Hardware errors"
                    enableHelp
                    isSharedNode={isSharedNode}
                  />
                </div>
                {renderSinglePlotPanel(
                  plotConfigByKey.summary_plot,
                  analysisTab === "summary",
                  "summary_plot",
                )}
              </>
            )}
          </TabsContent>
          <TabsContent
            value="roofline"
            keepMounted={printMountsPlotPanels}
            {...(printMountsPlotPanels
              ? ({ hidden: false, inert: false } as { hidden: boolean; inert: boolean })
              : {})}
            className="job-detail-single-plot-pane job-detail-print-scoped-panel job-detail-print-plots-rank0-only mt-0 [&_.job-detail-plots-intro]:mx-0 [&_.job-detail-plots-intro]:max-w-none [&_.job-detail-plots-intro]:text-start"
          >
            <h2 className="job-detail-print-only mb-2 text-lg font-medium">Roofline</h2>
            {plotGateMessage ? (
              <TabStatusMessage role="status">{plotGateMessage}</TabStatusMessage>
            ) : (
              <>
                {plotsLoading ? (
                  <p className="mb-2 text-sm text-muted-foreground job-detail-print-hide" role="status">
                    Loading job plots…
                  </p>
                ) : null}
                {plotsFetchFailed ? (
                  <Alert className="mb-2 border-amber-200 bg-amber-50 py-2 text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100 job-detail-print-hide" role="alert">
                    <AlertDescription className="text-sm">
                      <p className="mb-2">Job plots could not be loaded. The table and metrics below are unchanged.</p>
                      <Button type="button" variant="outline" size="sm" onClick={retryJobPlots}>
                        Retry plots
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : null}
                {sortByPlotReadiness(
                  [
                    {
                      config: plotConfigByKey.roofline,
                      printKey: "roofline" as const,
                    },
                    {
                      config: plotConfigByKey.gpu_roofline,
                      printKey: "gpu_roofline" as const,
                    },
                  ],
                  ({ config }) => {
                    const panel = plotPanels.find(
                      (p) => p.key === config?.panelKey,
                    );
                    return {
                      isLoading: !!panel?.isLoading,
                      item: panel?.item ?? null,
                      unavailableReason: panel?.unavailableReason ?? null,
                    };
                  },
                ).map(({ config, printKey }) =>
                  renderSinglePlotPanel(
                    config,
                    analysisTab === "roofline",
                    printKey,
                  ),
                )}
              </>
            )}
          </TabsContent>
          <TabsContent
            value="metrics"
            keepMounted={printLayoutActive}
            {...(printLayoutActive
              ? ({ hidden: false, inert: false } as { hidden: boolean; inert: boolean })
              : {})}
            className="job-detail-print-scoped-panel mt-0"
          >
            <h2 className="job-detail-print-only mb-2 text-lg font-medium">Metrics</h2>
            {metrics_list.length ? (
              <div className="job-detail-metrics-sections space-y-4">
                {detailsLoading || detailBusy ? (
                  <p className="mb-2 text-sm text-muted-foreground job-detail-print-hide" role="status">
                    Updating job-level metrics…
                  </p>
                ) : null}
                {metricsSourceSections.map((section) => (
                  <Card
                    key={section.id}
                    className="job-detail-metrics-section mb-0"
                    data-metrics-section={section.id}
                  >
                    <CardContent>
                      <h3 className="mb-2 text-base font-medium">{section.label}</h3>
                      {renderMetricsSectionTables(section.id, section.rows)}
                    </CardContent>
                  </Card>
                ))}
              </div>
            ) : detailsLoading ? (
              <TabStatusMessage role="status">Loading job-level metrics…</TabStatusMessage>
            ) : (
              <TabStatusMessage>Data not available.</TabStatusMessage>
            )}
          </TabsContent>
          <TabsContent
            value="multiprecisionMix"
            keepMounted={printMountsPlotPanels}
            {...(printMountsPlotPanels
              ? ({ hidden: false, inert: false } as { hidden: boolean; inert: boolean })
              : {})}
            className="job-detail-single-plot-pane job-detail-print-scoped-panel job-detail-print-plots-rank0-only mt-0 [&_.job-detail-plots-intro]:mx-0 [&_.job-detail-plots-intro]:max-w-none [&_.job-detail-plots-intro]:text-start"
          >
            {!(
              printLayoutActive &&
              printIncludesPlots &&
              (!mpCpuItemForPanel || !!mpCpuReasonForPanel) &&
              (!mpGpuItemForPanel || !!mpGpuReasonForPanel)
            ) ? (
              <h2 className="job-detail-print-only mb-2 text-lg font-medium">
                Multiprecision Mix
              </h2>
            ) : null}
            {plotGateMessage ? (
              <TabStatusMessage role="status">{plotGateMessage}</TabStatusMessage>
            ) : (
              <div className="grid gap-3 lg:grid-cols-2">
                {sortByPlotReadiness(
                  [
                    {
                      id: `job-multiprecision-cpu-${pk}`,
                      title: "CPU Multiprecision Mix",
                      item: mpCpuItemForPanel,
                      reason: mpCpuReasonForPanel,
                      isLoading:
                        detailsLoading &&
                        !mpCpuItemForPanel &&
                        !mpCpuReasonForPanel,
                      printReadyKey: "multiprecision_cpu" as const,
                      stagger: PRINT_EMBED_STAGGER.multiprecision_cpu,
                    },
                    {
                      id: `job-multiprecision-gpu-${pk}`,
                      title: "GPU Multiprecision Mix",
                      item: mpGpuItemForPanel,
                      reason: mpGpuReasonForPanel,
                      isLoading:
                        detailsLoading &&
                        !mpGpuItemForPanel &&
                        !mpGpuReasonForPanel,
                      printReadyKey: "multiprecision_gpu" as const,
                      stagger: PRINT_EMBED_STAGGER.multiprecision_gpu,
                    },
                  ],
                  (panel) => ({
                    isLoading: panel.isLoading,
                    item: panel.item,
                    unavailableReason: panel.reason,
                  }),
                ).map((panel) => {
                  const hidePrint =
                    printLayoutActive &&
                    printIncludesPlots &&
                    (!!panel.reason || !panel.item);
                  const snap = printPlotSnapshots[panel.id];
                  if (hidePrint) return null;
                  if (
                    printLayoutActive &&
                    printIncludesPlots &&
                    printSnapshotsReady &&
                    snap
                  ) {
                    return (
                      <div
                        key={panel.id}
                        className="mb-3 w-full min-w-0 box-border"
                      >
                        <h3 className="text-base font-medium">{panel.title}</h3>
                        <img
                          src={snap}
                          alt={panel.title}
                          className="job-detail-print-plot-snapshot w-full h-auto max-w-full"
                        />
                      </div>
                    );
                  }
                  return (
                    <div key={panel.id}>
                      <div className="mb-3 w-full min-w-0 box-border">
                        <h3 className="text-base font-medium">{panel.title}</h3>
                        {analysisTab === "multiprecisionMix" ||
                        printMountsPlotPanels ? (
                          <PlotPanel
                            item={panel.item}
                            id={panel.id}
                            plotName={panel.title}
                            unavailableReason={panel.reason}
                            isLoading={panel.isLoading}
                            maximizeInContainer={false}
                            onPlotReadyChange={(ready) =>
                              markPrintEmbedReady(panel.printReadyKey, ready)
                            }
                            deferEmbedUntilVisible={
                              printMountsPlotPanels ? false : undefined
                            }
                            previewMode={printMountsPlotPanels || undefined}
                            printCaptureLayout={
                              printMountsPlotPanels || undefined
                            }
                            embedStaggerIndex={
                              printMountsPlotPanels ? panel.stagger : undefined
                            }
                          />
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </TabsContent>
          <TabsContent
            value="processes"
            className="job-detail-print-out-of-scope mt-0"
          >
            {detailsLoading ? (
              <TabStatusMessage role="status">Loading processes…</TabStatusMessage>
            ) : !(proc_list || []).length ? (
              <TabStatusMessage>Data not available.</TabStatusMessage>
            ) : procTable.legacyOnly ? (
              <Table className="border text-sm">
                <TableCaption className="sr-only">
                  Processes recorded for job {job.jid}
                </TableCaption>
                <TableHeader>
                  <TableRow>
                    {procTable.columns.map((col) => (
                      <TableHead key={col.key} scope="col">
                        {col.label}
                      </TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {procTable.rows.map((row, i) => (
                    <TableRow key={`proc-${row.proc ?? ""}-${i}`}>
                      {procTable.columns.map((col) => (
                        <TableCell key={col.key}>{row[col.key] ?? ""}</TableCell>
                      ))}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            ) : (
              <div className="space-y-2">
                {procTable.groups.map((group) => (
                  <Collapsible
                    key={`proc-group-${group.proc}`}
                    className="rounded-lg border px-3 py-2"
                  >
                    <CollapsibleTrigger className="flex w-full cursor-pointer flex-wrap items-baseline gap-x-3 gap-y-1 text-left text-sm">
                      <span className="font-medium">{group.proc}</span>
                      <span className="text-muted-foreground">
                        {formatDecimalStandard(group.hostCount)} host
                        {group.hostCount === 1 ? "" : "s"}
                      </span>
                      {PROC_AVG_KEYS.map((key) =>
                        group.averages[key] ? (
                          <span key={key} className="text-muted-foreground">
                            avg{" "}
                            {key === "vm_peak"
                              ? "Peak VM"
                              : key === "vm_hwm"
                                ? "HWM"
                                : key === "vm_stk"
                                  ? "Stack"
                                  : key === "vm_exe"
                                    ? "Text"
                                    : key === "vm_lib"
                                      ? "Libs"
                                      : "Threads"}
                            : {group.averages[key]}
                            {key === "threads" ? "" : " MB"}
                          </span>
                        ) : null,
                      )}
                    </CollapsibleTrigger>
                    <CollapsibleContent>
                      <Table className="mt-2 border text-sm">
                        <TableCaption className="sr-only">
                          Hosts running {group.proc} for job {job.jid}
                        </TableCaption>
                        <TableHeader>
                          <TableRow>
                            {procTable.columns.map((col) => (
                              <TableHead key={col.key} scope="col">
                                {col.label}
                              </TableHead>
                            ))}
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {group.rows.map((row, i) => (
                            <TableRow key={`proc-${group.proc}-${row.host ?? ""}-${i}`}>
                              {procTable.columns.map((col) => (
                                <TableCell key={col.key}>{row[col.key] ?? ""}</TableCell>
                              ))}
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </CollapsibleContent>
                  </Collapsible>
                ))}
              </div>
            )}
          </TabsContent>
          <TabsContent
            value="execHosts"
            className="job-detail-print-out-of-scope mt-0"
          >
            <h3 className="text-base font-medium">Execution parameters</h3>
            {detailsLoading ? (
              <p className="text-muted-foreground">Loading execution parameters…</p>
            ) : (
              <>
                <Table className="border text-sm">
                  <TableCaption className="sr-only">
                    Execution parameters for job {job.jid}
                  </TableCaption>
                  <TableBody>
                    <TableRow>
                      <TableHead scope="row">Executable Path</TableHead>
                      <TableCell>
                        {(xalt_data.exec_path || []).length === 0 ? (
                          <span className="text-muted-foreground">Data not available.</span>
                        ) : (
                          (xalt_data.exec_path || []).map((item: string, i: number) => (
                            <span key={`exec-${i}`}>
                              {item}
                              <br />
                            </span>
                          ))
                        )}
                      </TableCell>
                    </TableRow>
                    <TableRow>
                      <TableHead scope="row">Working Directory</TableHead>
                      <TableCell>
                        {(xalt_data.cwd || []).length === 0 ? (
                          <span className="text-muted-foreground">Data not available.</span>
                        ) : (
                          (xalt_data.cwd || []).map((item: string, i: number) => (
                            <span key={`cwd-${i}`}>
                              {item}
                              <br />
                            </span>
                          ))
                        )}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
                <Table className="mt-2 border text-sm">
                  <TableCaption className="sr-only">
                    Modules and libraries for job {job.jid}
                  </TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Module</TableHead>
                      <TableHead scope="col">Library</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(xalt_data.libset || []).length === 0 ? (
                      <TableRow>
                        <TableCell colSpan={2} className="text-muted-foreground">
                          Data not available.
                        </TableCell>
                      </TableRow>
                    ) : (
                      (xalt_data.libset || []).map((item: XaltLibsetEntry, i: number) => (
                        <TableRow key={`libset-${String(item[0])}-${String(item[1])}-${i}`}>
                          <TableCell>{item[1] === "none" ? "system" : item[1]}</TableCell>
                          <TableCell>{item[0]}</TableCell>
                        </TableRow>
                      ))
                    )}
                  </TableBody>
                </Table>
              </>
            )}
            <h3 className="mt-3 text-base font-medium">Hosts</h3>
            {!host_list.length ? (
              <p className="text-muted-foreground mb-0" data-testid="job-detail-hosts-empty">
                Data not available.
              </p>
            ) : (
              <Table className="border text-sm">
                  <TableCaption className="sr-only">
                    Execution hosts for job {job.jid}
                  </TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Host</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {host_list.map((host, i) => (
                      <TableRow key={`host-${host}-${i}`} data-testid="job-detail-hosts-row">
                        <TableCell>{host}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
              </Table>
            )}
          </TabsContent>
          <TabsContent
            value="device"
            className="job-detail-print-out-of-scope mt-0"
          >
            <p className="mb-3 text-sm text-muted-foreground" role="note">
              Large jobs with many samples may take a long time to load. Please report any
              timeouts to support.
            </p>
            {detailsLoading ? (
              <TabStatusMessage role="status">Loading device data and plots…</TabStatusMessage>
            ) : !hasDeviceData ? (
              <TabStatusMessage role="status">Data not available.</TabStatusMessage>
            ) : (
              <div className="text-center">
                <Table className={JOB_DETAIL_COMPACT_TABLE_CLASS}>
                  <TableCaption className="sr-only">
                    Device types and events for job {job.jid}
                  </TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Type Name</TableHead>
                      <TableHead scope="col">Recorded Performance Events</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {Object.entries(schema).map(([type_name, event]) => (
                      <TableRow key={type_name}>
                        <TableCell>
                          <TextLink href={`/machine/job/${job.jid}/${type_name}/`}>{type_name}</TextLink>
                        </TableCell>
                        <TableCell className="text-left">
                          {Array.isArray(event)
                            ? event.map((ev, i) => (
                                <span key={`${type_name}-${String(ev)}-${i}`}>
                                  {i > 0 ? ", " : ""}
                                  <VariableInfoLabel
                                    variableName={ev}
                                    labelText={ev}
                                    enableHelp
                                    isSharedNode={isSharedNode}
                                  />
                                </span>
                              ))
                            : String(event)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </TabsContent>
        </div>
        </Tabs>
      </section>
    </PageStateRoot>
  );
}

import type { AdminMonitorArchiveSpace } from "@/api/generated/models/adminMonitorArchiveSpace";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { formatDateTime } from "@/utils/formatDateTime";

const numberFormat = new Intl.NumberFormat("en-US", {
  notation: "standard",
  maximumFractionDigits: 1,
});

function lossMessage(space: AdminMonitorArchiveSpace): string {
  const hours = numberFormat.format((space.loss_s ?? 0) / 3600);
  const spool = space.node_spool_reported
    ? "the spool time nodes report"
    : "an assumed node spool time";
  return `Samples will be lost in about ${hours} hours unless archive space is freed (from the current rate of free space and ${spool}).`;
}

function sealedMessage(space: AdminMonitorArchiveSpace): string {
  const days = numberFormat.format(space.sealed_full_days ?? 0);
  return `Sealed days will fill the archive filesystem in about ${days} days. Nothing deletes sealed days: move old ones off this filesystem or add space.`;
}

/** Staff Admin Monitor banner for `section=archive_space`; renders nothing without an alert. */
export default function AdminMonitorArchiveSpaceAlert({
  space,
}: {
  space: AdminMonitorArchiveSpace | null;
}) {
  if (!space || space.alerts.length === 0) return null;
  return (
    <Alert variant="destructive" className="mb-4" data-testid="admin-monitor-archive-space-alert">
      <AlertTitle>Archive space alert</AlertTitle>
      <AlertDescription className="text-destructive">
        {space.alerts.includes("archive_data_loss_near") && <p>{lossMessage(space)}</p>}
        {space.alerts.includes("sealed_archive_full") && <p>{sealedMessage(space)}</p>}
        <p>
          Free now: {numberFormat.format(space.free_bytes / 1e12)} TB, measured{" "}
          {formatDateTime(new Date(space.at * 1000).toISOString())}.
        </p>
      </AlertDescription>
    </Alert>
  );
}

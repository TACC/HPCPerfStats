"""Plot/detail artifact inputs may change only together with METRICS_CONTRACT_VERSION."""

import bokeh

from hpcperfstats.analysis.metrics.lib.metrics import METRICS_CONTRACT_VERSION
from hpcperfstats.site.lib.machine import (
  job_detail_artifacts,
  job_plot_artifacts,
)

# Jobs older than the fresh window are rebuilt only by the backfill lane, which
# relists a job when its metrics_version is below METRICS_CONTRACT_VERSION. A
# change to any code input of the artifact fingerprints below must bump the
# contract, then this pin is updated to the new values.
ARTIFACT_INPUTS_PINNED_TO_CONTRACT = {
  "metrics_contract_version": 19,
  "plot_artifact_schema_version": 29,
  "detail_artifact_schema_version": 19,
  "bokeh_version": "3.10.2",
  "job_plot_kinds": ("summary_plot", "roofline", "gpu_roofline"),
  "fsio_fingerprint_metric_names": (
    "detail_fsio_beegfs_peak_iops",
    "detail_fsio_beegfs_peak_mb_s",
    "detail_fsio_beegfs_read_mb",
    "detail_fsio_beegfs_write_mb",
    "detail_fsio_llite_peak_iops",
    "detail_fsio_llite_peak_mb_s",
    "detail_fsio_llite_read_mb",
    "detail_fsio_llite_write_mb",
    "detail_fsio_nfs_peak_iops",
    "detail_fsio_nfs_peak_mb_s",
    "detail_fsio_nfs_read_mb",
    "detail_fsio_nfs_write_mb",
  ),
}


def test_artifact_inputs_change_only_with_a_metrics_contract_bump():
  current = {
    "metrics_contract_version": METRICS_CONTRACT_VERSION,
    "plot_artifact_schema_version": (
      job_plot_artifacts.APP_PLOT_ARTIFACT_SCHEMA_VERSION
    ),
    "detail_artifact_schema_version": (
      job_detail_artifacts.APP_DETAIL_ARTIFACT_SCHEMA_VERSION
    ),
    "bokeh_version": bokeh.__version__,
    "job_plot_kinds": tuple(job_plot_artifacts.JOB_PLOT_KINDS),
    "fsio_fingerprint_metric_names": tuple(
      job_detail_artifacts._FSIO_FINGERPRINT_METRIC_NAMES
    ),
  }
  assert current == ARTIFACT_INPUTS_PINNED_TO_CONTRACT, (
    "a plot/detail artifact input changed: bump METRICS_CONTRACT_VERSION "
    "(the backfill lane then rebuilds jobs outside the fresh window) and "
    "update ARTIFACT_INPUTS_PINNED_TO_CONTRACT"
  )

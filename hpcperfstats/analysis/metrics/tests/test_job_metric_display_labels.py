"""Unit tests for job_metric_display_labels (short labels for job detail table).

Catalog parity with ``job_metrics_catalog_entries()`` is asserted in
``site/lib/machine/tests/test_metrics.py`` (Django test module).
"""

from hpcperfstats.analysis.metrics.lib import job_metric_display_labels


def test_job_metric_short_labels_non_empty_strings():
  for key, label in job_metric_display_labels.JOB_METRIC_SHORT_LABELS.items():
    assert isinstance(key, str) and key
    assert isinstance(label, str) and label.strip()


def test_cpu_fp_instruction_metrics_have_width_labels_matching_frontend():
  """New CPU precision metrics get short labels (same text as the TS map)."""
  labels = job_metric_display_labels.JOB_METRIC_SHORT_LABELS
  assert labels["avg_fp64_instr"] == "Average CPU FP64 instruction rate"
  assert labels["avg_fp32_instr"] == "Average CPU FP32 instruction rate"
  assert labels["avg_fp16_instr"] == "Average CPU FP16 instruction rate"

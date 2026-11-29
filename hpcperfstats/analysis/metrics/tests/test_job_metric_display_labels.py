"""Unit tests for the test copy of the Job detail short labels.

Catalog parity with ``job_metrics_catalog_entries()`` is asserted in
``site/lib/machine/tests/test_metrics.py`` (Django test module).
"""

from hpcperfstats.analysis.metrics.tests.job_metric_short_labels import (
  JOB_METRIC_SHORT_LABELS,
)


def test_job_metric_short_labels_non_empty_strings():
  for key, label in JOB_METRIC_SHORT_LABELS.items():
    assert isinstance(key, str) and key
    assert isinstance(label, str) and label.strip()


def test_cpu_fp_instruction_metrics_have_width_labels_matching_frontend():
  """New CPU precision metrics get short labels (same text as the TS map)."""
  labels = JOB_METRIC_SHORT_LABELS
  assert labels["avg_fp64_instr"] == "Average CPU FP64 instruction rate"
  assert labels["avg_fp32_instr"] == "Average CPU FP32 instruction rate"
  assert labels["avg_fp16_instr"] == "Average CPU FP16 instruction rate"

"""DISABLED (-12): ``cpu_counter_mode reduced`` keys the monitor never opened.

Code 12 is static and researcher-visible. A fold that sees it on any host
returns None (``disabled_hosts``) with no gap fill and no transient count;
the reason names only -12, with a staff note for the ``host_cpu_hw`` mode.
Ingest breaks the counter chain at -12 in both engines, and the
``$sentinels`` / ``$cpu_counter_mode`` banner lines are tolerated (archived
``fit`` banners read as ``reduced``).
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import sentinel_profile as sp
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  DISABLED_REASON,
  DISABLED_STAFF_NOTE,
  no_data_reason,
  researcher_reason,
  researcher_visible,
)
from hpcperfstats.lib import monitor_identity, monitor_sentinel
from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
  _SENTINEL_HDR,
  _X86PERF_31_SLUG,
  _assert_rows_match,
  _codon_sentinel_rows,
  _cpython_sentinel_rows,
  _load_feed_collapse,
)

_MIN_US = 60_000_000


def test_catalog_code_12_disabled_is_static_and_researcher_visible():
  """DISABLED is in every catalog from version 2; it never bridges."""
  entry = monitor_sentinel.lookup(-12)
  assert monitor_sentinel.CATALOG_VERSION >= 2
  assert (entry.slug, entry.description) == (
    "DISABLED",
    "disabled by configuration",
  )
  assert (entry.kind, entry.bridge) == ("static", False)
  assert -12 in monitor_sentinel.RESEARCHER_VISIBLE_CODES
  assert -2 in monitor_sentinel.RESEARCHER_VISIBLE_CODES


def _fold(hosts, codes, host_aggregate="mean"):
  """Fold one-per-minute samples; code 0 is valid (value 1.0)."""
  hosts = np.asarray(hosts, dtype=np.int64)
  codes = np.asarray(codes, dtype=np.int64)
  n = hosts.shape[0]
  t = np.zeros(n, dtype=np.int64)
  for h in np.unique(hosts):
    idx = np.flatnonzero(hosts == h)
    t[idx] = np.arange(idx.size) * _MIN_US
  status = np.where(codes == 0, sp.SAMPLE_VALID, sp.SAMPLE_GAP)
  values = np.where(codes == 0, 1.0, np.nan)
  return sp.sentinel_fold(
    hosts,
    t,
    values,
    status,
    codes,
    1.0,
    typename="host_cpu_hw",
    host_names=["c1", "c2"],
    host_aggregate=host_aggregate,
  )


@pytest.mark.parametrize("host_aggregate", ["mean", "sum"])
def test_mixed_fit_and_full_hosts_fold_to_none(host_aggregate):
  """A disabled host is not dropped from a mean: the fold is None."""
  value, q = _fold([0] * 20 + [1] * 20, [0] * 20 + [-12] * 20, host_aggregate)

  assert value is None
  assert q.none_reason == "disabled_hosts"
  assert q.disabled == {"c2": 20}
  assert q.excluded == {}
  assert q.transient_codes == {}


def test_mode_switch_is_never_filled_or_transient():
  """full -> fit mid-job: the -12 tail is neither interpolated nor transient."""
  value, q = _fold([0] * 20, [0] * 10 + [-12] * 10)

  assert value is None
  assert (q.filled, q.transient_codes, q.disabled) == (0, {}, {"c1": 10})


def test_other_static_codes_keep_todays_fold():
  """Backward compat: a NOT_PRESENT host is still excluded from the mean."""
  value, q = _fold([0] * 20 + [1] * 20, [0] * 20 + [-2] * 20)

  assert value == pytest.approx(1.0)
  assert q.excluded == {"c2": -2}
  assert q.disabled == {}


def _reason(histogram, types=("host_cpu_hw",), n_hosts=2):
  return no_data_reason(
    schema=None,
    runs=[],
    types=list(types),
    events=None,
    n_hosts=n_hosts,
    legacy_reason="legacy",
    check_schema=False,
    frame_histogram=histogram,
  )


def test_disabled_is_the_only_reason_when_present():
  """-12 beside -2 hosts: the -12 text alone, codes -12 only."""
  reason, codes = _reason({-12: {"c1"}, -2: {"c2"}})

  assert reason == (
    f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}: 1/2 hosts not collected"
  )
  assert codes == {"codes": {"-12": 1}}
  assert researcher_visible(codes)
  assert researcher_reason(reason) == (
    f"{DISABLED_REASON}: 1/2 hosts not collected"
  )


def test_disabled_reason_without_host_cpu_hw_has_no_mode_note():
  """The cpu_counter_mode note names the only type the mode disables."""
  reason, _codes = _reason({-12: {"c1"}}, types=("host_ib",), n_hosts=1)

  assert reason == f"{DISABLED_REASON}: 1/1 hosts not collected"


def test_reasons_without_disabled_keep_todays_text():
  """Backward compat: -2 histograms read as before."""
  reason, codes = _reason({-2: {"c1", "c2"}})

  assert reason == "host_cpu_hw: counter not present (2/2 hosts)"
  assert codes == {"codes": {"-2": 2}}
  assert researcher_reason(reason) == reason


_FIT_BANNER = [
  "$sentinels 2",
  "$cpu_counter_mode fit auto",
  f"$build {_X86PERF_31_SLUG.replace('sent1', 'sent2')}",
]


def _hw_samples(points):
  out = []
  for t, v in points:
    out += [f"{t} J1 hostA", f"host_cpu_hw 0 {v}"]
  return out


def _disabled_corpora():
  hw = "!host_cpu_hw fp_ops_retired,E,W=64"
  return {
    "disabled_breaks_chain": [
      [
        hw,
        *_SENTINEL_HDR,
        *_FIT_BANNER,
        *_hw_samples([(100, 1000), (110, -12), (120, 1300), (130, 1400)]),
      ]
    ],
    "old_banner_sent1": [
      [
        hw,
        *_SENTINEL_HDR,
        f"$build {_X86PERF_31_SLUG}",
        *_hw_samples([(100, 1000), (110, 1100), (120, 1300)]),
      ]
    ],
    "no_sentinels_banner": [
      [hw, *_SENTINEL_HDR, *_hw_samples([(100, 1000), (110, 1100)])]
    ],
  }


@pytest.mark.parametrize("name", sorted(_disabled_corpora()))
def test_disabled_corpora_codon_matches_cpython(name):
  """-12 chain break and the new banner lines agree in both engines."""
  flushes = _disabled_corpora()[name]
  want = _cpython_sentinel_rows(flushes)
  assert want
  _assert_rows_match(_codon_sentinel_rows(_load_feed_collapse(), flushes), want)


def test_disabled_sample_breaks_the_counter_chain():
  """The sample after -12 starts a new chain (delta NaN), never bridged."""
  rows = _cpython_sentinel_rows(_disabled_corpora()["disabled_breaks_chain"])
  by_time = {k[4]: v for k, v in rows.items()}

  assert by_time[110.0][0] == -12.0
  assert np.isnan(by_time[120.0][1])
  assert by_time[130.0][1] == pytest.approx(100.0)


_IDENTITY_BODY = (
  "$\n1 node1.example.com\n"
  "$hpcperfstats 3.1\n"
  "$sentinels 3\n"
  "$cpu_counter_mode reduced auto\n"
  "!host_cpu_hw fp_ops_retired,E,W=64\n"
)


def test_monitor_identity_stores_effective_and_requested_mode():
  """``$cpu_counter_mode <effective> <requested>`` is kept and persisted."""
  ident = monitor_identity.parse_monitor_identity_from_dollar_message(
    _IDENTITY_BODY, updated_at=1
  )
  assert ident["cpu_counter_mode_effective"] == "reduced"
  assert ident["cpu_counter_mode_requested"] == "auto"

  class _Valkey:
    def set(self, name, value, ex=None):
      self.value = value

  store = _Valkey()
  monitor_identity.set_monitor_identity(store, ident, ttl_seconds=60)
  assert '"cpu_counter_mode_effective":"reduced"' in store.value
  assert '"cpu_counter_mode_requested":"auto"' in store.value


@pytest.mark.parametrize(
  ("banner", "effective", "requested"),
  [
    ("$cpu_counter_mode fit auto", "reduced", "auto"),
    ("$cpu_counter_mode fit fit", "reduced", "reduced"),
    ("$cpu_counter_mode full full", "full", "full"),
    ("$cpu_counter_mode n/a auto", "n/a", "auto"),
  ],
)
def test_monitor_identity_reads_archived_fit_and_grace_modes(
  banner, effective, requested
):
  """Archived ``fit`` reads ``reduced``; Grace modes and old ``n/a`` pass."""
  body = "$\n1 node1.example.com\n$hpcperfstats 3.1\n" + banner + "\n"
  ident = monitor_identity.parse_monitor_identity_from_dollar_message(
    body, updated_at=1
  )
  assert ident["cpu_counter_mode_effective"] == effective
  assert ident["cpu_counter_mode_requested"] == requested


def test_stored_identity_with_fit_loads_as_reduced():
  """A Valkey document written before the rename shows ``reduced``."""
  doc = (
    '{"fqdn":"n1.example.com","cpu_counter_mode_effective":"fit",'
    '"cpu_counter_mode_requested":"auto"}'
  )

  class _Valkey:
    def get(self, name):
      return doc.encode()

  (ident,) = monitor_identity.load_monitor_identities_for_hosts(
    _Valkey(), ["n1.example.com"]
  )
  assert ident["cpu_counter_mode_effective"] == "reduced"
  assert ident["cpu_counter_mode_requested"] == "auto"


def test_monitor_identity_without_mode_line_has_no_mode():
  """Older monitors (and Grace ``n/a``) carry no usable mode."""
  ident = monitor_identity.parse_monitor_identity_from_dollar_message(
    "$\n1 node1.example.com\n$hpcperfstats 3.1\n", updated_at=1
  )
  assert ident["cpu_counter_mode_effective"] is None
  assert ident["cpu_counter_mode_requested"] is None


def test_admin_telemetry_is_quiet_on_fit_hosts():
  """-12 on host_cpu_hw raises no telemetry health finding."""
  from hpcperfstats.site.lib.machine import admin_monitor_telemetry_health as th

  shares = [
    {
      "fqdn": "c1.example.com",
      "type": "host_cpu_hw",
      "event": ev,
      "code": -12,
      "share": 1.0,
    }
    for ev in ("amd_fp_dp_ops", "fp_arith_inst_retired_scalar_double")
  ]
  assert th.sentinel_run_findings(shares, not_updated_frac=0.5) == []
  payload = th.build_telemetry_health_payload(
    [
      {
        "type": "host_cpu_hw",
        "event": "amd_fp_dp_ops",
        "row_count": 10,
        "has_nonzero": False,
        "sentinel_codes": {-12: 10},
      }
    ],
    computed_at=datetime(2026, 12, 5, tzinfo=UTC),
    sentinel_run_shares=shares,
  )
  assert [
    f for f in payload["findings"] if f.get("type") == "host_cpu_hw"
  ] == []


def test_admin_telemetry_is_quiet_on_contended_flop_keys():
  """-13 on the FLOP keys (another program holds the PMU) is no finding."""
  from hpcperfstats.site.lib.machine import admin_monitor_telemetry_health as th

  shares = [
    {
      "fqdn": "c1.example.com",
      "type": "host_cpu_hw",
      "event": ev,
      "code": -13,
      "share": 1.0,
    }
    for ev in ("fp_ops_retired", "arm_est_flops")
  ]
  assert th.sentinel_run_findings(shares, not_updated_frac=0.5) == []

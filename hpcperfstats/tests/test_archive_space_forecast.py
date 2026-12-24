"""Forecast of data loss and sealed-archive growth on the archive filesystem."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from hpcperfstats.dbload.lib import (
  archive_space_budget as asb,
  archive_space_forecast as asf,
)

TB = 10**12
GB = 10**9
H = 3600.0
TIERS = asb.compute_tiers(110 * TB, 5, 2 * TB, 10)


@pytest.fixture
def site(tmp_path, monkeypatch):
  asf.reset_for_tests()
  s = SimpleNamespace(free=20 * TB, tiers=TIERS, lines=[], root=tmp_path)
  s.daily, s.archive = tmp_path / "daily", tmp_path / "archive"
  s.daily.mkdir()
  s.archive.mkdir()
  monkeypatch.setattr(asb, "tiers", lambda _p: s.tiers)
  monkeypatch.setattr(asb, "free_bytes", lambda _p: s.free)
  s.run = lambda t: asf.forecast_token(
    str(s.daily),
    str(s.archive),
    now=1e9 + t,
    mono=t,
    log_fn=lambda msg, **_k: s.lines.append(msg),
  )
  yield s
  asf.reset_for_tests()


def _fields(tok):
  return dict(f.split("=") for f in tok.split())


def _spool(site, left, t):
  asf.write_sidecar(
    str(site.archive),
    asf.LISTEND_SPOOL_SIDECAR,
    {"at": 1e9 + t, "left_min_s": left, "host": "h1"},
  )


def test_no_rate_and_no_alert_right_after_boot(site):
  f = _fields(site.run(0.0))
  assert (f["loss_eta_h"], f["reclaim_per_h"]) == ("-", "-")
  assert f["node_spool_h"] == "48.0"
  assert not site.lines


def test_loss_is_time_to_the_broker_limit_plus_the_spool(site):
  site.run(0.0)
  site.free -= 1 * TB
  f = _fields(site.run(H))
  hours = (site.free - TIERS.broker_limit) / TB + 48
  assert float(f["loss_eta_h"]) == pytest.approx(hours, abs=0.1)
  assert not site.lines


def test_rising_or_flat_free_space_has_no_loss_estimate(site):
  site.run(0.0)
  site.free += TB
  f = _fields(site.run(H))
  assert f["loss_eta_h"] == "-"
  assert f["reclaim_per_h"] == asb.format_bytes(round(2 * TB / 24 + TB))


def test_reported_spool_time_replaces_the_default_and_alerts(site):
  site.run(0.0)
  site.free = TIERS.broker_limit + 100 * GB
  _spool(site, 10 * H, H)
  f = _fields(site.run(H))
  assert f["node_spool_h"] == "10.0"
  assert float(f["loss_eta_h"]) < 24
  (line,) = site.lines
  assert line.startswith("ERROR: ACTION_REQUIRED kind=archive_data_loss_near ")


def test_stale_listend_report_is_ignored(site):
  _spool(site, 10 * H, 0.0)
  t = asf.SPOOL_REPORT_FRESH_S + 1
  assert _fields(site.run(t))["node_spool_h"] == "48.0"


def test_blocked_nodes_count_the_default_spool_down(site):
  """Without a report the 48 h start when the broker limit is crossed."""
  site.free = TIERS.broker_limit - GB
  assert _fields(site.run(0.0))["loss_eta_h"] == "48.0"
  asf.reset_for_tests()  # a restart keeps the clock through the sidecar
  assert _fields(site.run(30 * H))["loss_eta_h"] == "18.0"
  assert len(site.lines) == 1


def test_a_fast_enough_reclaim_clears_a_blocked_estimate(site):
  site.free = TIERS.broker_limit - 100 * GB
  site.run(0.0)
  site.free += 50 * GB
  assert _fields(site.run(H))["loss_eta_h"] == "-"
  site.free = TIERS.broker_limit + GB
  site.run(2 * H)
  doc = asf.read_alert(str(site.archive), now=1e9 + 2 * H)
  assert doc["blocked_since"] is None


def _seal(site, n, nbytes):
  for i in range(n):
    with (site.daily / f"2026-09-{i + 1:02d}.tar.zst").open("wb") as fh:
      fh.truncate(nbytes)


def test_sealed_forecast_uses_the_newest_days(site):
  site.tiers = asb.compute_tiers(1000 * GB, 5, None, 10)
  _seal(site, 20, GB)
  room = 1000 * GB - site.tiers.pressure_line - 20 * GB
  assert _fields(site.run(0.0))["sealed_full_days"] == str(int(room / GB))
  assert not site.lines


def test_sealed_forecast_under_30_days_alerts(site):
  site.tiers = asb.compute_tiers(1000 * GB, 5, None, 10)
  _seal(site, 20, 40 * GB)
  assert int(_fields(site.run(0.0))["sealed_full_days"]) < 30
  assert "kind=sealed_archive_full " in site.lines[0]


def test_too_few_sealed_days_have_no_forecast(site):
  _seal(site, asf.SEALED_MIN_DAYS - 1, GB)
  assert _fields(site.run(0.0))["sealed_full_days"] == "-"


def test_each_alert_logs_once_an_hour(site):
  site.tiers = asb.compute_tiers(1000 * GB, 5, None, 10)
  _seal(site, 20, 40 * GB)
  for minute in range(0, 121, 10):
    site.run(minute * 60.0)
  assert len(site.lines) == 3


def test_reader_gets_the_forecast_until_it_is_stale(site):
  site.run(0.0)
  doc = asf.read_alert(str(site.archive), now=1e9 + 60)
  assert doc["alerts"] == [] and doc["free_bytes"] == 20 * TB
  assert (
    asf.read_alert(str(site.archive), now=1e9 + asf.ALERT_STALE_S + 1) is None
  )
  (site.archive / asf.SPACE_ALERT_SIDECAR).write_text(json.dumps([1]))
  assert asf.read_alert(str(site.archive)) is None


def test_unmeasurable_filesystem_publishes_nothing(site):
  site.free = None
  assert site.run(0.0) == ""
  assert not list(site.archive.iterdir())


def test_the_ledger_line_carries_the_forecast(site, monkeypatch):
  asb.reset_for_tests()
  monkeypatch.setattr(asb.cfg, "get_data_dir_path", lambda: str(site.root))
  (site.daily / "2026-09-01.tar.zst").write_bytes(b"z")
  tok = asb.ledger_token(str(site.daily), str(site.archive), force=True)
  assert " loss_eta_h=" in tok and " sealed_full_days=" in tok
  asb.reset_for_tests()

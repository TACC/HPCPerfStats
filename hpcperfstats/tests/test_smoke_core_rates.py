"""smoke_core.rates: per-tier rates and the previous-deploy comparison.

Synthetic deploy dirs hold ``<part>_t<N>/summary.json`` files with the
``rates`` block the shared driver writes; the comparison must pick the
newest older deploy on the same suite root, warn on a 40 % slowdown at a
comparable backlog, stay info on a 5 % change or when the backlog shows
less work, be n/a without a previous deploy, label a live DB ingest switch
and print the ``Data dropped`` line while live ingest is on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import HARNESS_PARENT

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from smoke_core import rates as RT
from smoke_core.logparse import parse_lines
from metrics_smoke.profile import PROFILE
from sync_smoke import tiers as ST
from metrics_smoke import analyze as MA
from hpcperfstats.tests.test_sync_smoke_tiers import census, line, make_ctx
# isort: on

PREV_ID = "20261210T080000Z-aaaaaaaaaaaa"
NOW_ID = "20261217T080000Z-bbbbbbbbbbbb"


def summary(per_h: dict, gauges: dict | None = None, **extra) -> dict:
  rates = {"per_h": per_h, "gauges": gauges or {}, "counts": {}, "totals": {}}
  rates.update(extra.pop("rates", {}))
  return {"schema_version": 1, RT.RATES_KEY: rates, **extra}


def write(deploy: Path, part: str, tier: str, doc: dict) -> None:
  d = deploy / f"{part}_{tier}"
  d.mkdir(parents=True, exist_ok=True)
  (d / RT.SUMMARY_JSON).write_text(json.dumps(doc))


def sync_pair(root: Path, now_rate: float, now_queued: float = 500) -> Path:
  """Previous and current deploy with one sync t1 summary each."""
  write(
    root / PREV_ID,
    "sync",
    "t1",
    summary({"total_completed": 1000.0}, {"ingest_queued": 500}),
  )
  write(
    root / NOW_ID,
    "sync",
    "t1",
    summary({"total_completed": now_rate}, {"ingest_queued": now_queued}),
  )
  return root / NOW_ID


def finding_line(lines: list[str], fid: str) -> str:
  return next(x for x in lines if fid in x)


def test_tier_rates_diffs_counters_against_the_previous_tier() -> None:
  r = RT.tier_rates(
    {"total_completed": 300, "restarts": 0, "db_drop_total": 5},
    {"total_completed": 100, "db_drop_total": 5},
    1800.0,
    3600.0,
    {"counts": {"ingest_files": 60}, "gauges": {"ingest_queued": 7}},
  )
  assert r["per_h"] == {
    "total_completed": 400.0,
    "db_drop_total": 0.0,
    "ingest_files": 60.0,
  }
  assert r["totals"] == {"total_completed": 300.0, "db_drop_total": 5.0}
  assert r["gauges"] == {"ingest_queued": 7}


def test_tier_rates_counts_from_zero_without_a_baseline() -> None:
  r = RT.tier_rates({"total_completed": 50}, None, 3600.0, 3600.0, {})
  assert r["per_h"] == {"total_completed": 50.0}


def test_tier_rates_drops_a_reset_counter_and_a_short_window() -> None:
  reset = RT.tier_rates({"total_x": 5}, {"total_x": 9}, 3600.0, 3600.0, {})
  assert reset["per_h"] == {}
  short = RT.tier_rates(
    {"total_x": 5},
    None,
    RT.RATE_MIN_WINDOW_S - 1,
    RT.RATE_MIN_WINDOW_S - 1,
    {"counts": {"n": 3}},
  )
  assert short["per_h"] == {} and short["counts"] == {"n": 3}


def test_forty_percent_sync_slowdown_warns(tmp_path: Path) -> None:
  lines, code = RT.compare_section(sync_pair(tmp_path, 600.0))
  row = finding_line(lines, "SYNC-RATE-VS-PREVIOUS")
  assert row.startswith("- warn ") and "SLOWER" in row
  assert "1000 -> 600.0 (-40%)" in row and "backlog 500.0 -> 500.0" in row
  assert code == 1
  assert f"## Compared with previous deploy {PREV_ID}" in lines


def test_five_percent_change_is_info(tmp_path: Path) -> None:
  lines, code = RT.compare_section(sync_pair(tmp_path, 950.0))
  row = finding_line(lines, "SYNC-RATE-VS-PREVIOUS")
  assert row.startswith("- info ") and "-5%" in row
  assert code == 0


def test_slowdown_with_an_emptied_backlog_is_not_comparable(
  tmp_path: Path,
) -> None:
  lines, code = RT.compare_section(sync_pair(tmp_path, 600.0, now_queued=0))
  row = finding_line(lines, "SYNC-RATE-VS-PREVIOUS")
  assert row.startswith("- info ") and "not comparable (less work)" in row
  assert code == 0


def test_longer_mean_file_seconds_warns_regardless_of_backlog(
  tmp_path: Path,
) -> None:
  write(
    tmp_path / PREV_ID,
    "sync",
    "t0",
    summary({}, {"file_elapsed_mean_s": 2.0, "ingest_queued": 9}),
  )
  write(
    tmp_path / NOW_ID,
    "sync",
    "t0",
    summary({}, {"file_elapsed_mean_s": 3.0, "ingest_queued": 0}),
  )
  lines, code = RT.compare_section(tmp_path / NOW_ID)
  row = finding_line(lines, "SYNC-RATE-VS-PREVIOUS")
  assert row.startswith("- warn ") and "+50%" in row and code == 1


def test_no_previous_deploy_is_n_a(tmp_path: Path) -> None:
  write(tmp_path / NOW_ID, "sync", "t0", summary({"total_completed": 1.0}))
  write(tmp_path / "20261220T080000Z-cccccccccccc", "sync", "t0", summary({}))
  lines, code = RT.compare_section(tmp_path / NOW_ID)
  assert "No older deploy with part summaries on this host." in lines
  for spec in RT.RATE_GRADES.values():
    assert f"- n/a {spec.finding_id}: no previous deploy" in lines
  assert code == 0


def test_previous_tier_missing_is_n_a(tmp_path: Path) -> None:
  write(tmp_path / PREV_ID, "sync", "t0", summary({"total_completed": 9.0}))
  write(tmp_path / NOW_ID, "sync", "t1", summary({"total_completed": 1.0}))
  lines, _ = RT.compare_section(tmp_path / NOW_ID)
  row = finding_line(lines, "SYNC-RATE-VS-PREVIOUS")
  assert row == (
    "- n/a SYNC-RATE-VS-PREVIOUS: no key rate measured at the same tier in both deploys"
  )


def test_previous_deploy_skips_dirs_without_summaries(tmp_path: Path) -> None:
  older = "20261201T080000Z-dddddddddddd"
  write(tmp_path / older, "sync", "t0", summary({}))
  (tmp_path / PREV_ID).mkdir()
  (tmp_path / NOW_ID).mkdir()
  assert RT.previous_deploy(tmp_path / NOW_ID) == tmp_path / older


def test_live_ingest_switch_is_labelled_and_drops_render(
  tmp_path: Path,
) -> None:
  write(
    tmp_path / PREV_ID,
    "listend",
    "t0",
    summary({"consumed_total": 100.0}, boot={"db_ingest": "off"}),
  )
  write(
    tmp_path / NOW_ID,
    "listend",
    "t0",
    summary(
      {"consumed_total": 98.0},
      boot={"db_ingest": "on"},
      rates={"totals": {"db_drop_total": 12.0}},
    ),
  )
  counts = {
    "ingest_files": 40,
    "ingest_files_wrote": 10,
    "db_skip_full_scan": 30,
    "stats_rows": 5000,
  }
  write(tmp_path / NOW_ID, "sync", "t0", summary({}, rates={"counts": counts}))
  lines, _ = RT.compare_section(tmp_path / NOW_ID)
  assert "- live DB ingest off -> on" in lines
  assert (
    "- Data dropped: listend db_drop_total 12.0; sync ingest files 40,"
    " wrote rows 10 (25%), db_skip=full_scan 30 (75%), host_data rows"
    " written 5000"
  ) in lines
  assert finding_line(lines, "LISTEND-RATE-VS-PREVIOUS").startswith("- info")


def test_same_live_ingest_has_no_drop_line(tmp_path: Path) -> None:
  for deploy in (PREV_ID, NOW_ID):
    write(
      tmp_path / deploy,
      "listend",
      "t0",
      summary({"consumed_total": 1.0}, boot={"db_ingest": "off"}),
    )
  lines, _ = RT.compare_section(tmp_path / NOW_ID)
  assert "- live DB ingest off in both" in lines
  assert not [x for x in lines if x.startswith("- Data dropped")]


def test_site_freshness_and_tables_render(tmp_path: Path) -> None:
  sync_pair(tmp_path, 950.0)
  for deploy, minutes in ((PREV_ID, 30.0), (NOW_ID, 2.5)):
    d = tmp_path / deploy / "site_t1"
    d.mkdir(parents=True)
    doc = {"findings": [{"id": "Q1", "severity": "info", "actual": minutes}]}
    (d / "report.json").write_text(json.dumps(doc))
  lines, _ = RT.compare_section(tmp_path / NOW_ID)
  assert "- host_data_freshness_min (site Q1): t1 30.0 -> 2.5 (-92%)" in lines
  assert "### sync" in lines
  assert "| total_completed/h | 1000 -> 950.0 (-5%) |" in lines
  assert "| ingest_queued | 500.0 -> 500.0 (+0%) |" in lines


@pytest.mark.parametrize(
  ("value", "text"), [(None, "-"), (12345.6, "12346"), (0.25, "0.2")]
)
def test_fmt_never_uses_scientific_notation(value, text) -> None:
  assert RT.fmt(value) == text


def ingest_line(t: float, db_skip: str, rows: int | None, el: float) -> str:
  msg = (
    f"ingest file path=/a/h/{int(t)} outcome=x elapsed_s={el}"
    f" timeout_s=0.0 ingest_ok=yes archive=yes db_skip={db_skip}"
    " size_bytes=9 parse_elapsed_s=0.5 postgres_s=0.25"
  )
  if rows is not None:
    msg += f" stats_rows={rows}"
  return line(t, "ingest-coordinator", msg)


def test_sync_rate_extra_counts_ingest_outcomes() -> None:
  lines = [ingest_line(10 + i, "full_scan", None, 1.0) for i in range(15)]
  lines += [ingest_line(40 + i, "no", 100, 3.0) for i in range(5)]
  lines += [ingest_line(60, "weird", 0, 1.0), census(70, ingest="4/321")]
  extra = ST.rate_extra(make_ctx(lines))
  counts = extra["counts"]
  assert counts["ingest_files"] == 21
  assert counts["db_skip_full_scan"] == 15 and counts["db_skip_no"] == 5
  assert counts["db_skip_other"] == 1
  assert counts["ingest_files_wrote"] == 5 and counts["stats_rows"] == 500
  assert counts["elapsed_s"] == 31.0
  assert extra["gauges"] == {
    "ingest_queued": 321,
    "file_elapsed_mean_s": round(31 / 21, 3),
    "file_parse_elapsed_mean_s": 0.5,
    "file_postgres_mean_s": 0.25,
  }


def test_sync_rate_extra_needs_enough_files_for_means() -> None:
  extra = ST.rate_extra(make_ctx([ingest_line(10, "no", 1, 2.0)]))
  assert extra["gauges"] == {"ingest_queued": None}


def test_metrics_rate_extra_sums_not_ready() -> None:
  rec = parse_lines(
    [
      "2026-12-17T08:00:00Z [update_metrics:thread:census] metrics census"
      " uptime_s=60 readiness=proxy_nr:3,strict_nr:4,strict_ok:9"
    ],
    PROFILE.line_signatures,
  )
  ctx = MA.K.TierContext("t0", rec, None, 0.0, 1.0)
  assert MA.rate_extra(ctx)["gauges"]["readiness_not_ready"] == 7.0
  empty = MA.rate_extra(MA.K.TierContext("t0", [], None, 0.0, 1.0))
  assert empty["gauges"]["readiness_not_ready"] is None


def test_doc_anchor_names_an_existing_heading() -> None:
  doc, _, anchor = RT.DOC_ANCHOR.partition("#")
  text = (HARNESS_PARENT.parent / doc).read_text(encoding="utf-8")
  headings = {
    line.lstrip("#").strip().lower().replace(" ", "-")
    for line in text.splitlines()
    if line.startswith("## ")
  }
  assert anchor in headings
  for name in ("RATE_SLOWDOWN_WARN_FRAC", "BACKLOG_SHRINK_FRAC"):
    assert f"`{name}`" in text


def test_summary_without_rates_derives_them_from_the_report_trend(
  tmp_path: Path,
) -> None:
  old = tmp_path / PREV_ID
  for tier, ts, total in (("t0", 3600.0, 1000), ("t1", 7200.0, 3000)):
    d = old / f"sync_{tier}"
    d.mkdir(parents=True)
    summary_doc = {
      "started_at": 0.0,
      "main_start_unix": None,
      "restarted": None,
      "last_census": {"ts": ts, "tokens": {}},
    }
    (d / RT.SUMMARY_JSON).write_text(json.dumps(summary_doc))
    trend = {"total_completed": total, "fail": 0, "backfill_remaining": 4}
    (d / "report.json").write_text(json.dumps({"summary": {"trend": trend}}))
  parts = RT.load_parts(old)
  t0, t1 = parts["sync"]["t0"][RT.RATES_KEY], parts["sync"]["t1"][RT.RATES_KEY]
  assert t0["per_h"] == {"total_completed": 1000.0} and t0["derived"]
  assert t1["per_h"] == {"total_completed": 2000.0}
  assert t1["gauges"] == {"backfill_remaining": 4}
  write(tmp_path / NOW_ID, "sync", "t1", summary({"total_completed": 1100.0}))
  lines, code = RT.compare_section(tmp_path / NOW_ID)
  assert finding_line(lines, "SYNC-RATE-VS-PREVIOUS").startswith("- warn ")
  assert code == 1

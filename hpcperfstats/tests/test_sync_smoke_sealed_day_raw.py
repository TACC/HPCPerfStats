"""sync_smoke SEALED-DAY-RAW, kept resume partials and resumed restores.

Facts come from the real collector (``python3 -I -``) over temp trees built
by the collector test's helpers; ``SEALED_DAY`` is sealed (``.tar.zst``, no
``.tar``) with a sealed member map by ``sealed_day_tree``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from hpcperfstats.dbload.lib import zstd_cli
from hpcperfstats.tests.test_sync_smoke_collect_facts import (
  NOW,
  OLD,
  collect_tree,
  healthy_tree,
  main_proc,
  restore_proc,
  touch,
  write_json,
)
from hpcperfstats.tests.test_sync_smoke_invariants import (
  SEALED_DAY,
  SEALED_EPOCH,
  late_hold_sidecar,
  sealed_day_tree,
)
from hpcperfstats.tests.test_sync_smoke_tiers import census, make_ctx, run

# isort: off
from sync_smoke import collect_facts as cf
from sync_smoke import invariants as inv
from sync_smoke.signatures import SIGNATURES
# isort: on

OTHER_DAY = "2026-01-06"
HELD = "APPEND-HELD"

NAME = "SEALED-DAY-RAW"
HOST = "h3.cluster"
KEY = f"{HOST}/{SEALED_EPOCH}"


def _grade(
  root: Path,
  name: str = NAME,
  prev: dict | None = None,
  procs=None,
  late_held: int | None = None,
):
  facts = collect_tree(root, procs)
  ctx = inv.InvariantContext(
    prev_facts=prev,
    busy_kinds=frozenset({"append"}),
    queues_changing=False,
    late_held=late_held,
  )
  hits = [
    f for f in inv.check_invariants(facts, ctx) if f.id == inv.ID_PREFIX + name
  ]
  assert len(hits) == 1
  return facts, hits[0]


def _raw(root: Path, mtime: float = OLD, data: bytes = b"x") -> Path:
  return touch(root / "archive" / HOST / str(SEALED_EPOCH), mtime, data)


def _same(facts: dict) -> dict:
  return json.loads(json.dumps(facts))


def test_uncovered_raw_past_the_late_hold_fails_across_tiers(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path)
  facts, first = _grade(tmp_path)
  assert first.severity == "n/a", first.message
  sec = facts["sealed_day_raw"]
  assert [r["path"] for r in sec["uncovered"]] == [
    str(tmp_path / "archive" / KEY)
  ]
  assert sec["days"][0]["map"] == "ok" and sec["days"][0]["uncovered"] == 1
  _facts, again = _grade(tmp_path, prev=_same(facts))
  assert again.severity == "fail", again.message
  assert SEALED_DAY in again.message


def test_raw_within_the_late_hold_is_info(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path, mtime=NOW - 3600)
  facts, _first = _grade(tmp_path)
  _facts, again = _grade(tmp_path, prev=_same(facts))
  assert again.severity == "info", again.message


def test_raw_the_sealed_map_covers_is_not_listed(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path, {KEY: 1})
  _raw(tmp_path)
  facts, finding = _grade(tmp_path)
  assert facts["sealed_day_raw"]["uncovered"] == []
  assert finding.severity == "info"


def test_preserved_copy_at_the_raw_size_covers_it(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path, {KEY: 9, f"{KEY}.v2": 3})
  _raw(tmp_path, data=b"abc")
  facts, _finding = _grade(tmp_path)
  assert facts["sealed_day_raw"]["uncovered"] == []


def test_smaller_archived_copy_does_not_cover(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path, {KEY: 2})
  _raw(tmp_path, data=b"abc")
  facts, _finding = _grade(tmp_path)
  assert len(facts["sealed_day_raw"]["uncovered"]) == 1


def test_live_current_segment_is_skipped(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  raw = _raw(tmp_path)
  os.link(raw, raw.parent / "current")
  facts, finding = _grade(tmp_path)
  assert facts["sealed_day_raw"]["uncovered"] == []
  assert finding.severity == "info"


def test_day_being_restored_is_not_failed(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path)
  procs = [main_proc(), restore_proc(5000, tmp_path / "daily", SEALED_DAY)]
  facts, _first = _grade(tmp_path, procs=procs)
  _facts, again = _grade(tmp_path, prev=_same(facts), procs=procs)
  assert again.severity == "info", again.message


def test_day_without_a_usable_map_is_counted_not_judged(tmp_path):
  healthy_tree(tmp_path)
  touch(tmp_path / "daily" / f"{SEALED_DAY}.tar.zst")
  _raw(tmp_path)
  facts, _first = _grade(tmp_path)
  _facts, again = _grade(tmp_path, prev=_same(facts))
  day = facts["sealed_day_raw"]["days"][0]
  assert (day["map"], day["raw"], day["uncovered"]) == ("missing", 1, 0)
  assert again.severity == "info" and "not judged" in again.message


def test_stale_map_identity_is_not_judged(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  touch(tmp_path / "daily" / f"{SEALED_DAY}.tar.zst", data=b"resealed")
  _raw(tmp_path)
  facts, _finding = _grade(tmp_path)
  assert facts["sealed_day_raw"]["days"][0]["map"] == "stale"
  assert facts["sealed_day_raw"]["uncovered"] == []


def test_open_day_raw_is_not_listed(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  touch(tmp_path / "daily" / f"{SEALED_DAY}.tar")
  _raw(tmp_path)
  facts, _finding = _grade(tmp_path)
  assert facts["sealed_day_raw"]["days"] == []


def test_new_uncovered_raw_since_previous_tier_is_info(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  before, _first = _grade(tmp_path)
  _raw(tmp_path)
  _facts, now = _grade(tmp_path, prev=_same(before))
  assert now.severity == "info", now.message


def test_day_bounds_follow_the_configured_timezone():
  ((start, end, day),) = cf._day_bounds(["2026-12-15"], "America/Chicago")
  assert (start, end - start, day) == (1797314400.0, 86400.0, "2026-12-15")
  ((start, end, _day),) = cf._day_bounds(["2026-03-08"], "America/Chicago")
  assert end - start == 23 * 3600.0


def _kept_partial(root: Path, mtime: float) -> Path:
  """A restore temp plus a valid zstd_cli resume sidecar for SEALED_DAY."""
  zst = touch(root / "daily" / f"{SEALED_DAY}.tar.zst", data=b"z" * 64)
  tmp = touch(root / "daily" / f"{SEALED_DAY}.tar.decomp.tmp", data=b"t" * 32)
  write_json(
    Path(zstd_cli.resume_sidecar_path(str(tmp))),
    {
      "version": zstd_cli.RESUME_SIDECAR_VERSION,
      "zst": zstd_cli._file_identity(str(zst)),
      "partial_ino": tmp.stat().st_ino,
      "durable_offset": 16,
    },
  )
  os.utime(tmp, (mtime, mtime))
  return tmp


def test_kept_resume_partial_is_info_until_the_idle_sweep_age(tmp_path):
  healthy_tree(tmp_path)
  _kept_partial(tmp_path, NOW - 3600)
  facts, finding = _grade(tmp_path, name="DECOMP-TMP-STALE")
  (row,) = facts["daily_archive"]["decomp_tmp"]
  assert row["resume_offset"] == 16
  assert facts["daily_archive"]["scratch_max_idle_h"] == 24.0
  assert finding.severity == "info" and "kept resume" in finding.message


def test_kept_resume_partial_past_the_idle_sweep_age_warns(tmp_path):
  healthy_tree(tmp_path)
  _kept_partial(tmp_path, NOW - 25 * 3600)
  _facts, finding = _grade(tmp_path, name="DECOMP-TMP-STALE")
  assert finding.severity == "warn", finding.message


def test_partial_with_a_mismatched_sidecar_is_stale(tmp_path):
  healthy_tree(tmp_path)
  tmp = _kept_partial(tmp_path, NOW - 3600)
  sidecar = Path(zstd_cli.resume_sidecar_path(str(tmp)))
  doc = json.loads(sidecar.read_text())
  doc["partial_ino"] += 1
  sidecar.write_text(json.dumps(doc))
  facts, finding = _grade(tmp_path, name="DECOMP-TMP-STALE")
  assert facts["daily_archive"]["decomp_tmp"][0]["resume_offset"] == 0
  assert finding.severity == "warn"


def _resume_argv(daily: Path) -> list[str]:
  return [
    "bash",
    "-c",
    zstd_cli._RESUME_PIPELINE,
    cf.RESUME_PIPELINE_LABEL,
    "/opt/zstd/bin/zstd",
    "-T4",
    str(daily / f"{SEALED_DAY}.tar.zst"),
    "1048576",
    str(daily / f"{SEALED_DAY}.tar.decomp.tmp"),
  ]


def test_resumed_restore_pipeline_is_a_restore_row(tmp_path):
  row = cf._zstd_row(7, 1, _resume_argv(tmp_path))
  assert row is not None
  assert (row["restore"], row["day"], row["mode"]) == (
    True,
    SEALED_DAY,
    "decompress",
  )
  assert row["output"].endswith(".tar.decomp.tmp")


def test_resumed_restore_keeps_its_partial_live(tmp_path):
  healthy_tree(tmp_path)
  touch(tmp_path / "daily" / f"{SEALED_DAY}.tar.decomp.tmp", mtime=NOW - 3600)
  procs = [main_proc(), (5000, _resume_argv(tmp_path / "daily"), NOW - 60)]
  facts, finding = _grade(tmp_path, name="DECOMP-TMP-STALE", procs=procs)
  assert facts["zstd_restores"]["restores_by_day"] == {SEALED_DAY: 1}
  assert finding.severity == "info", finding.message


def test_hold_constants_mirror_the_product():
  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as helpers,
    sync_timedb_late_append_hold as lah,
  )

  assert inv.LIVE_IDLE_FLOOR_S == helpers.LIVE_SEGMENT_IDLE_FLOOR_S
  assert inv.LATE_HOLD_FACTOR == lah.LATE_HOLD_MAX_FACTOR


def test_sidecar_registry_mirrors_the_product():
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    PERSISTENCE_ARTIFACT_REGISTRY,
  )

  for kind, basename in PERSISTENCE_ARTIFACT_REGISTRY.items():
    assert cf.REGISTRY_SIDECARS.get(kind) == basename, kind


def test_resume_pipeline_label_matches_the_product():
  source = Path(zstd_cli.__file__).read_text()
  assert f'"{cf.RESUME_PIPELINE_LABEL}",' in source


def test_recent_first_pending_keeps_old_raw_inside_the_hold(tmp_path):
  """The late-hold sidecar's first pending time, not the last write, starts
  the hold of a day that has an entry."""
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: NOW - 3600})
  facts, _first = _grade(tmp_path)
  assert facts["late_hold"]["entries"] == {SEALED_DAY: NOW - 3600}
  _facts, again = _grade(tmp_path, prev=_same(facts))
  assert again.severity == "info", again.message


def test_old_first_pending_fails_fresh_raw(tmp_path):
  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path, mtime=NOW - 3600)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  facts, _first = _grade(tmp_path)
  _facts, again = _grade(tmp_path, prev=_same(facts))
  assert again.severity == "fail", again.message


def test_append_held_info_while_the_held_days_fit_inside_the_cap(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD, OTHER_DAY: NOW - 3600})
  facts, _first = _grade(tmp_path, name=HELD, late_held=1)
  _facts, again = _grade(tmp_path, HELD, prev=_same(facts), late_held=1)
  assert again.severity == "info", again.message


def test_append_held_fails_when_more_days_are_held_than_fit(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD, OTHER_DAY: NOW - 3600})
  facts, first = _grade(tmp_path, name=HELD, late_held=2)
  assert first.severity == "n/a", first.message
  _facts, again = _grade(tmp_path, HELD, prev=_same(facts), late_held=2)
  assert again.severity == "fail", again.message
  assert SEALED_DAY in again.message


def test_append_held_info_when_nothing_is_held(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  facts, _first = _grade(tmp_path, name=HELD, late_held=0)
  _facts, again = _grade(tmp_path, HELD, prev=_same(facts), late_held=0)
  assert again.severity == "info"


def test_append_held_skipped_without_census_token(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  _facts, finding = _grade(tmp_path, name=HELD)
  assert finding.severity == "skipped"


def test_append_held_ignores_a_day_being_restored(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  procs = [main_proc(), restore_proc(5000, tmp_path / "daily", SEALED_DAY)]
  facts, _first = _grade(tmp_path, HELD, procs=procs, late_held=1)
  _facts, again = _grade(
    tmp_path, HELD, prev=_same(facts), procs=procs, late_held=1
  )
  assert again.severity == "info", again.message


def test_append_held_new_since_previous_tier_is_info(tmp_path):
  healthy_tree(tmp_path)
  before, _first = _grade(tmp_path, name=HELD, late_held=1)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  _facts, now = _grade(tmp_path, HELD, prev=_same(before), late_held=1)
  assert now.severity == "info", now.message


def test_tier_check_reads_late_held_from_the_newest_census(tmp_path):
  healthy_tree(tmp_path)
  late_hold_sidecar(tmp_path, {SEALED_DAY: OLD})
  facts = collect_tree(tmp_path)
  ctx = make_ctx(
    [census(10, late_held=0), census(70, late_held=1)],
    tier="t1",
    facts=facts,
    prev_facts=_same(facts),
  )
  (hit,) = [
    f for f in run("SYNC-INVARIANT", ctx) if f.id == inv.ID_PREFIX + HELD
  ]
  assert hit.severity == "fail", hit.message


def test_forbidden_dual_restore_signature_matches_the_resume_pipeline(
  tmp_path,
):
  sig = next(s for s in SIGNATURES if s.id == "FORBIDDEN-DUAL-ZSTD-RESTORE")
  cmd = " ".join(_resume_argv(tmp_path / "d"))
  assert sig.pattern.search(cmd)["day"] == SEALED_DAY


def test_fresh_and_resumed_restore_of_one_day_fail_the_forbidden_check(
  tmp_path,
):
  healthy_tree(tmp_path)
  daily = tmp_path / "daily"
  procs = [
    main_proc(),
    restore_proc(5000, daily, SEALED_DAY),
    (5001, _resume_argv(daily), NOW - 60),
  ]
  facts = collect_tree(tmp_path, procs)
  findings = run("SYNC-FORBIDDEN-DUAL-ZSTD-RESTORE", make_ctx(facts=facts))
  assert {f.severity for f in findings} == {"fail"}


def test_raw_outside_host_name_ext_is_not_listed(tmp_path):
  """hpcperfstats02 2026-12-17: raw under localhost.localdomain/ (a 2022
  node with no FQDN) failed SEALED-DAY-RAW at T1 and T2, but discover and
  day close list only host dirs ending in [DEFAULT] host_name_ext, so the
  pipeline never owns those files. The collector applies the same filter."""
  from hpcperfstats.tests.test_sync_smoke_collect_facts import (
    fake_proc,
    run_collector,
    write_ini,
  )

  healthy_tree(tmp_path)
  sealed_day_tree(tmp_path)
  _raw(tmp_path)
  stray = touch(
    tmp_path / "archive" / "localhost.localdomain" / str(SEALED_EPOCH)
  )
  ini = write_ini(tmp_path, tmp_path / "archive", tmp_path / "daily")
  ini.write_text("[DEFAULT]\nhost_name_ext = .cluster\n" + ini.read_text())
  facts = run_collector(
    tmp_path, ini=ini, proc=fake_proc(tmp_path, [main_proc()])
  )
  paths = [r["path"] for r in facts["sealed_day_raw"]["uncovered"]]
  assert paths == [str(tmp_path / "archive" / KEY)]
  assert str(stray) not in paths

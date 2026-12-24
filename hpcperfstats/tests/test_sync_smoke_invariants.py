"""sync_smoke invariants: each fires on a crafted tree, quiet on a healthy one.

Facts come from the real collector (``python3 -I -``) over temp trees built
by the collector test's helpers, with a fake ``/proc`` for the process
census; log-derived inputs go through ``InvariantContext``.
"""

from __future__ import annotations

import json
import os

import pytest

from hpcperfstats.tests.test_sync_smoke_collect_facts import (
  BTIME,
  NOW,
  OLD,
  collect_tree,
  healthy_tree,
  main_proc,
  restore_proc,
  touch,
  write_json,
)

# isort: off
# sync_smoke and site_smoke resolve only after sync_smoke_import (imported
# by the collector test module) put tests/ on sys.path.
from site_smoke.finding import ID_PATTERN
from sync_smoke import collect_facts as cf
from sync_smoke import invariants as inv
# isort: on

PREFIX = "SYNC-INVARIANT-"


def _by_name(findings) -> dict:
  out: dict = {}
  for f in findings:
    out.setdefault(f.id.removeprefix(PREFIX), []).append(f)
  return out


def _severity(findings, name: str) -> str:
  hits = _by_name(findings)[name]
  assert len(hits) == 1
  return hits[0].severity


@pytest.fixture
def healthy(tmp_path):
  healthy_tree(tmp_path)
  return tmp_path


def test_every_invariant_has_a_valid_id_and_finding_shape(healthy):
  facts = collect_tree(healthy)
  findings = inv.check_invariants(facts)
  names = [n for n, _fn in inv.INVARIANTS]
  assert sorted(_by_name(findings)) == sorted(names)
  assert len(set(names)) == len(names)
  for f in findings:
    assert ID_PATTERN.fullmatch(f.id)
    assert f.id in inv.INVARIANT_IDS
    assert (f.layer, f.why_live) == ("data", "real-data")
    assert f.message
    f.to_dict()


def test_healthy_tree_raises_no_warn_or_fail(healthy):
  facts = collect_tree(healthy)
  prev = json.loads(json.dumps(facts))
  ctx = inv.InvariantContext(
    prev_facts=prev, busy_kinds=frozenset({"append"}), queues_changing=True
  )
  findings = inv.check_invariants(facts, ctx)
  bad = [(f.id, f.severity, f.message) for f in findings]
  assert all(f.severity in ("info", "n/a") for f in findings), bad
  passes = {f.id for f in findings if f.severity == "info"}
  assert all(inv.PASS_TAG in f.tags for f in findings if f.severity == "info")
  # The healthy tree exercises every invariant's pass path except the ones
  # whose subject does not exist there.
  assert PREFIX + "MANIFEST-DONE-RAW" in passes
  assert PREFIX + "PERSISTENCE-RESET" in passes


def test_skipped_sections_give_skipped_findings():
  facts = {
    key: {"skipped": "error: OSError"}
    for key in (
      "manifests",
      "daily_archive",
      "job_store",
      "dead_letters",
      "members_shards",
      "zstd_restores",
      "persistence",
      "processes",
      "sealed_day_raw",
      "late_hold",
      "stuck_days",
    )
  }
  findings = inv.check_invariants(facts)
  assert {f.severity for f in findings} == {"skipped"}
  assert all("skipped" in f.message for f in findings)


def _fire_manifest_done_raw(root):
  """A done day with raw on disk and no sealed-only archive (a sealed-only
  day's raw is SEALED-DAY-RAW's)."""
  raw = touch(root / "archive" / "h1.cluster" / "1767225600")
  write_json(
    root / "archive" / ".sync_timedb_day_raw_removal" / "2026-02-01.json",
    {
      "phase": "done",
      "entries": {str(raw): {"path": str(raw), "status": "verified"}},
    },
  )
  return {}, "fail"


def _fire_verified_raw_stuck(root):
  """hpcperfstats02 2026-10-19: verified raw kept across tiers."""
  raw = touch(root / "archive" / "h1.cluster" / "1767225601")
  write_json(
    root / "archive" / ".sync_timedb_day_raw_removal" / "2026-01-01.json",
    {
      "phase": "verification_complete",
      "entries": {str(raw): {"path": str(raw), "status": "verified"}},
    },
  )
  return {"prev": "same"}, "fail"


def _recent_day(age_days):
  import time

  return time.strftime(
    "%Y-%m-%d", time.localtime(NOW - (age_days + 1) * 86400.0)
  )


def _fire_tar_zst_dual(root):
  day = _recent_day(2)
  touch(root / "daily" / f"{day}.tar")
  touch(root / "daily" / f"{day}.tar.zst")
  return {"prev": "same"}, "warn"


def _fire_open_tar_age(root):
  touch(root / "daily" / f"{_recent_day(8)}.tar")
  return {}, "fail"


def _fire_append_pending_age(root):
  write_json(
    root / "archive" / ".sync_timedb_queue_dead_letter.json",
    {
      "contract_version": 9,
      "schema_version": 1,
      "entries": [
        {
          "kind": "append",
          "identity": f"/raw/h1/{int(NOW - 5 * 86400)}",
          "reason": "env:EIO",
          "recorded_at": NOW - 60,
          "first_recorded_at": NOW - 50 * 3600,
          "cycle": 1,
          "terminal": False,
          "space": False,
        }
      ],
    },
  )
  return {}, "fail"


def _fire_reverify_near_cap(root):
  write_json(
    root / "archive" / ".sync_timedb_day_raw_removal" / "2026-11-20.json",
    {"version": 1, "phase": "verifying", "reverify_cycles": 45},
  )
  return {}, "warn"


def _fire_append_journal_stale(root):
  touch(root / "daily" / "2026-11-29.tar.append_journal")
  return {"prev": "same"}, "warn"


def _salvage(root, day: str, status: str | None) -> None:
  folder = root / "daily" / ".sync_timedb_tar_salvage"
  touch(folder / f"{day}.512.tail")
  if status is not None:
    write_json(folder / f"{day}.512.json", {"status": status, "cut": 512})


def _fire_salvage_stale(root):
  _salvage(root, "2026-01-06", "restore_failed")
  return {}, "warn"


def _fire_pending_not_busy(_root):
  return {"busy_kinds": frozenset()}, "warn"


def _fire_dead_letter_terminal(root):
  path = root / "archive" / ".sync_timedb_queue_dead_letter.json"
  doc = json.loads(path.read_text())
  doc["entries"].append(
    {"kind": "append", "identity": "/t/b", "reason": "x", "terminal": True}
  )
  write_json(path, doc)
  return {}, "fail"


def _fire_members_shard_flagged(root):
  write_json(
    root / "archive" / ".sync_timedb_archive_members" / "2026-01-02.json",
    {
      "day_token": "2026-01-02",
      "identities": {},
      "day_skip": {"kind": "read_error", "detail": "eof"},
      "degraded": True,
    },
  )
  return {}, "warn"


def _fire_job_store_stale(root):
  path = root / "archive" / ".sync_timedb_job_store.json"
  os.utime(path, (NOW - 600, NOW - 600))
  return {"queues_changing": True}, "fail"


def _fire_decomp_tmp_stale(root):
  touch(root / "daily" / "2026-01-05.tar.decomp.tmp", mtime=NOW - 3600)
  return {}, "warn"


SEALED_DAY = "2026-01-05"
SEALED_EPOCH = 1767636000  # 2026-01-05 18:00Z, the same day in UTC and CST


def sealed_day_tree(root, members: dict | None = None):
  """Seal SEALED_DAY (zst, no tar) with a member map naming ``members``."""
  zst = touch(root / "daily" / f"{SEALED_DAY}.tar.zst")
  st = zst.stat()
  write_json(
    root / "daily" / ".sync_timedb_sealed_members" / f"{SEALED_DAY}.json",
    {
      "zst_identity": {
        "ino": st.st_ino,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
      },
      "entries": members or {},
    },
  )


def _fire_sealed_day_raw(root):
  """hpcperfstats02 2026-12-15: raw named for sealed days never appended."""
  sealed_day_tree(root)
  touch(root / "archive" / "h3.cluster" / str(SEALED_EPOCH))
  return {"prev": "same"}, "fail"


def late_hold_sidecar(root, entries: dict) -> None:
  """Write the late-segment hold sidecar with ``{day: first_pending}``."""
  write_json(
    root / "archive" / ".sync_timedb_late_append_hold.json",
    {"contract_version": 9, "schema_version": 1, "entries": entries},
  )


def _fire_append_held(root):
  """A late hold still counted by the census past its cap, across tiers."""
  late_hold_sidecar(root, {SEALED_DAY: OLD})
  return {"prev": "same", "late_held": 1}, "fail"


def _fire_pre_restore_stale(root):
  touch(root / "daily" / "2026-01-05.tar.pre-restore.1767600000")
  return {}, "warn"


def _fire_two_restores(root):
  return {
    "procs": [
      main_proc(),
      restore_proc(5000, root / "daily", "2026-01-05"),
      restore_proc(5001, root / "daily", "2026-01-05"),
    ]
  }, "fail"


def _fire_persistence_reset(root):
  write_json(
    root / "archive" / ".sync_timedb_persistence.json",
    {"contract_version": 9, "written_at": BTIME + 130},
  )
  return {}, "warn"


FIRE = {
  "MANIFEST-DONE-RAW": _fire_manifest_done_raw,
  "VERIFIED-RAW-STUCK": _fire_verified_raw_stuck,
  "TAR-ZST-DUAL": _fire_tar_zst_dual,
  "OPEN-TAR-AGE": _fire_open_tar_age,
  "APPEND-PENDING-AGE": _fire_append_pending_age,
  "REVERIFY-NEAR-CAP": _fire_reverify_near_cap,
  "APPEND-JOURNAL-STALE": _fire_append_journal_stale,
  "SALVAGE-STALE": _fire_salvage_stale,
  "PENDING-NOT-BUSY": _fire_pending_not_busy,
  "DEAD-LETTER-TERMINAL": _fire_dead_letter_terminal,
  "MEMBERS-SHARD-FLAGGED": _fire_members_shard_flagged,
  "JOB-STORE-STALE": _fire_job_store_stale,
  "DECOMP-TMP-STALE": _fire_decomp_tmp_stale,
  "SEALED-DAY-RAW": _fire_sealed_day_raw,
  "APPEND-HELD": _fire_append_held,
  "PRE-RESTORE-STALE": _fire_pre_restore_stale,
  "TWO-RESTORES": _fire_two_restores,
  "PERSISTENCE-RESET": _fire_persistence_reset,
}


def test_every_invariant_has_a_firing_case():
  assert sorted(FIRE) == sorted(n for n, _fn in inv.INVARIANTS)


@pytest.mark.parametrize("name", sorted(FIRE))
def test_invariant_fires_on_crafted_tree(healthy, name):
  opts, expected = FIRE[name](healthy)
  facts = collect_tree(healthy, opts.get("procs"))
  prev = json.loads(json.dumps(facts)) if opts.get("prev") else None
  ctx = inv.InvariantContext(
    prev_facts=prev,
    busy_kinds=opts.get("busy_kinds", frozenset({"append"})),
    queues_changing=opts.get("queues_changing", False),
    late_held=opts.get("late_held"),
  )
  findings = inv.check_invariants(facts, ctx)
  assert _severity(findings, name) == expected, [
    (f.id, f.severity, f.message) for f in findings
  ]
  others = [
    (f.id, f.severity)
    for f in findings
    if f.id != PREFIX + name and f.severity in ("warn", "fail")
  ]
  assert others == []


def _verified_manifest(root, n, on_disk=True):
  raw = [root / "archive" / "h1.cluster" / f"176722570{i}" for i in range(n)]
  for path in raw:
    if on_disk:
      touch(path)
    elif path.exists():
      path.unlink()
  entries = {str(p): {"path": str(p), "status": "verified"} for p in raw}
  write_json(
    root / "archive" / ".sync_timedb_day_raw_removal" / "2026-01-01.json",
    {"phase": "verification_complete", "entries": entries},
  )


def test_verified_raw_stuck_passes_when_the_count_falls(healthy):
  _verified_manifest(healthy, 3)
  prev = collect_tree(healthy)
  _verified_manifest(healthy, 1)
  facts = collect_tree(healthy)
  ctx = inv.InvariantContext(prev_facts=prev)
  assert _severity(inv.check_invariants(facts, ctx), "VERIFIED-RAW-STUCK") == (
    "info"
  )
  assert _severity(inv.check_invariants(facts), "VERIFIED-RAW-STUCK") == "n/a"


def test_verified_raw_stuck_skips_the_day_a_running_stage_holds(healthy):
  """hpcperfstats02 2026-12-18: 2026-11-25 kept 560 verified raw while its
  multi-TB seal ran for 5 h; the raw can only go after that seal."""
  _verified_manifest(healthy, 3)
  prev = collect_tree(healthy)
  facts = collect_tree(healthy)
  held = inv.InvariantContext(prev_facts=prev, running_day="2026-01-01")
  got = next(
    f
    for f in inv.check_invariants(facts, held)
    if f.id == PREFIX + "VERIFIED-RAW-STUCK"
  )
  assert got.severity == "info" and "running day-close stage" in got.message
  stuck = inv.InvariantContext(prev_facts=prev, running_day="2026-01-02")
  assert _severity(
    inv.check_invariants(facts, stuck), "VERIFIED-RAW-STUCK"
  ) == ("fail")


def test_verified_raw_stuck_warns_behind_an_older_days_advancing_seal(healthy):
  """hpcperfstats02 2026-12-22: 2026-11-21's seal held the slot for hours
  (``dc_stage=2026-11-21:seal:9779:28``) while 2026-11-27, -28 and 12-05
  yielded ``seal_slot_busy`` with their verified raw: ordered waiting."""
  _verified_manifest(healthy, 3)
  prev = collect_tree(healthy)
  facts = collect_tree(healthy)
  sealing = inv.InvariantContext(
    prev_facts=prev, running_day="2025-12-31", running_seal_age=9779.0
  )
  got = next(
    f
    for f in inv.check_invariants(facts, sealing)
    if f.id == PREFIX + "VERIFIED-RAW-STUCK"
  )
  assert got.severity == "warn"
  assert "2025-12-31" in got.message and "9779" in got.message
  other_stage = inv.InvariantContext(prev_facts=prev, running_day="2025-12-31")
  assert _severity(
    inv.check_invariants(facts, other_stage), "VERIFIED-RAW-STUCK"
  ) == ("fail")


def test_verified_raw_stuck_warns_when_only_a_newer_day_waits(healthy):
  _verified_manifest(healthy, 3)
  newer = healthy / "archive" / ".sync_timedb_day_raw_removal"
  raw = str(touch(healthy / "archive" / "h1.cluster" / "1767312000"))
  write_json(
    newer / "2026-01-02.json",
    {
      "phase": "verification_complete",
      "entries": {raw: {"path": raw, "status": "verified"}},
    },
  )
  prev = collect_tree(healthy)
  _verified_manifest(healthy, 1)
  ctx = inv.InvariantContext(prev_facts=prev)
  findings = inv.check_invariants(collect_tree(healthy), ctx)
  assert _severity(findings, "VERIFIED-RAW-STUCK") == "warn"


def test_verified_raw_stuck_reports_stale_entries_with_raw_gone_as_info(
  healthy,
):
  """Verified entries whose raw is gone are stale bookkeeping, not stuck.

  Production 2026-12-06: manifests on hpcperfstats01/02/04 kept thousands
  of verified, not deleted entries whose raw files were all gone.
  """
  _verified_manifest(healthy, 3, on_disk=False)
  prev = collect_tree(healthy)
  facts = collect_tree(healthy)
  ctx = inv.InvariantContext(prev_facts=prev)
  hits = _by_name(inv.check_invariants(facts, ctx))["VERIFIED-RAW-STUCK"]
  assert [f.severity for f in hits] == ["info"]
  assert "3 stale" in hits[0].message
  assert hits[0].actual == {"stale_entries": 3}


def test_verified_raw_stuck_falls_back_to_pending_past_the_budget(healthy):
  """No on-disk count (stat budget ran out): grade the manifest count."""
  _verified_manifest(healthy, 3, on_disk=False)
  facts = collect_tree(healthy)
  for row in facts["manifests"]["not_done"]:
    row["verified_on_disk"] = None
  prev = json.loads(json.dumps(facts))
  ctx = inv.InvariantContext(prev_facts=prev)
  findings = inv.check_invariants(facts, ctx)
  assert _severity(findings, "VERIFIED-RAW-STUCK") == "fail"


def _done_manifest_with_gone_raw(root, n):
  entries = {
    str(root / "archive" / "h1.cluster" / f"17672256{i:02d}"): {
      "status": "verified"
    }
    for i in range(n)
  }
  write_json(
    root / "archive" / ".sync_timedb_day_raw_removal" / "2026-01-01.json",
    {"phase": "done", "entries": entries},
  )


def test_manifest_done_raw_reports_stale_entries_with_raw_gone_as_info(
  healthy,
):
  """Done days whose verified raw is all gone are stale bookkeeping.

  Production 2026-12-06: days closed before the already_absent marking
  kept verified, not deleted entries with no raw on disk.
  """
  _done_manifest_with_gone_raw(healthy, 3)
  hits = _by_name(inv.check_invariants(collect_tree(healthy)))[
    "MANIFEST-DONE-RAW"
  ]
  assert [f.severity for f in hits] == ["info"]
  assert "3 stale" in hits[0].message
  assert hits[0].actual == {"stale_entries": 3}


def test_manifest_done_raw_fails_when_entries_were_not_stat_checked(
  healthy, monkeypatch
):
  """Entries past the stat budget may still be on disk: keep failing."""
  _done_manifest_with_gone_raw(healthy, 3)
  facts = collect_tree(healthy)
  monkeypatch.setattr(cf, "MANIFEST_STAT_BUDGET", 1)
  facts["manifests"] = cf.collect_manifests(str(healthy / "archive"))
  assert facts["manifests"]["done_raw_on_disk"][0]["raw_unchecked"] == 2
  assert _severity(inv.check_invariants(facts), "MANIFEST-DONE-RAW") == "fail"


def test_manifest_done_raw_fails_on_facts_without_unchecked_count(healthy):
  """Older facts have no raw_unchecked: treat pending entries as unproven."""
  _done_manifest_with_gone_raw(healthy, 3)
  facts = collect_tree(healthy)
  for row in facts["manifests"]["done_raw_on_disk"]:
    del row["raw_unchecked"]
  assert _severity(inv.check_invariants(facts), "MANIFEST-DONE-RAW") == "fail"


def test_manifest_done_raw_leaves_a_sealed_only_day_to_sealed_day_raw(
  healthy,
):
  """hpcperfstats04 2026-12-18: a late segment for sealed-only 2026-12-15
  failed here at once while its late hold ran; SEALED-DAY-RAW owns it."""
  _fire_manifest_done_raw(healthy)
  touch(healthy / "daily" / "2026-02-01.tar.zst")
  hits = _by_name(inv.check_invariants(collect_tree(healthy)))[
    "MANIFEST-DONE-RAW"
  ]
  assert [f.severity for f in hits] == ["info"]
  assert "left to SEALED-DAY-RAW" in hits[0].message
  touch(healthy / "daily" / "2026-02-01.tar")
  facts = collect_tree(healthy)
  assert _severity(inv.check_invariants(facts), "MANIFEST-DONE-RAW") == "fail"


def test_sealed_day_raw_warns_while_space_pressure_refuses_restores(healthy):
  """hpcperfstats02 2026-12-18: 33 late raw files stayed out because space
  pressure refused the sealed-day restore their append needs."""
  _fire_sealed_day_raw(healthy)
  facts = collect_tree(healthy)
  prev = json.loads(json.dumps(facts))
  under = inv.InvariantContext(prev_facts=prev, space_pressure=True)
  hits = _by_name(inv.check_invariants(facts, under))["SEALED-DAY-RAW"]
  assert [f.severity for f in hits] == ["warn"]
  assert "held by space pressure" in hits[0].message
  free = inv.InvariantContext(prev_facts=prev, space_pressure=False)
  assert _severity(inv.check_invariants(facts, free), "SEALED-DAY-RAW") == (
    "fail"
  )


def test_tar_zst_dual_not_applicable_when_tars_are_kept(healthy):
  touch(healthy / "daily" / "2026-01-01.tar")
  facts = collect_tree(healthy, archive_keep_uncompressed_tar="yes")
  assert facts["config"]["keep_uncompressed_tar"] is True
  assert _severity(inv.check_invariants(facts), "TAR-ZST-DUAL") == "n/a"


def test_tar_zst_dual_quiet_for_young_or_open_day(healthy):
  touch(healthy / "daily" / "2026-11-29.tar.zst")
  facts = collect_tree(healthy)
  assert facts["daily_archive"]["dual_days"] == ["2026-11-29"]
  assert _severity(inv.check_invariants(facts), "TAR-ZST-DUAL") == "info"


# hpcperfstats02 T0 after a full redeploy: done days that kept their .tar
# while the re-enqueued day_close waited behind seal_slot_busy.
DUAL_02 = [
  "2026-08-29",
  "2026-11-12",
  "2026-11-16",
  "2026-11-17",
  "2026-11-19",
  "2026-11-22",
  "2026-11-24",
  "2026-12-01",
]


def _dual_facts(dual: list[str]) -> dict:
  return {
    "collected_at": NOW + 3 * 86400,
    "seal_wait": {"quiet_h": 24.0, "checked": len(dual), "waiting": {}},
    "daily_archive": {"dual_days": dual, "dual_tar_zst": len(dual)},
    "manifests": {"present": True, "done_days": DUAL_02, "not_done": []},
  }


def test_tar_zst_dual_not_applicable_without_previous_tier():
  """Regression: T0 warned on dual days the re-enqueued tar_drop removes.

  The startup scan re-enqueues day_close for every dual done day; at T0
  they wait behind ``seal_slot_busy``, so one reading is not a stuck day.
  """
  out = inv.check_tar_zst_dual(_dual_facts(DUAL_02), inv.InvariantContext())
  assert [f.severity for f in out] == ["n/a"]
  assert out[0].message == "8 dual day(s); no previous tier"


def test_tar_zst_dual_warns_only_when_dual_persists_across_tiers():
  facts = _dual_facts(DUAL_02[:3])
  dropped = inv.InvariantContext(prev_facts=_dual_facts(DUAL_02[3:]))
  assert inv.check_tar_zst_dual(facts, dropped)[0].severity == "info"
  kept = inv.InvariantContext(prev_facts=_dual_facts(DUAL_02))
  out = inv.check_tar_zst_dual(facts, kept)
  assert out[0].severity == "warn"
  assert out[0].actual == DUAL_02[:3]


def test_surviving_scratch_needs_previous_tier_and_same_mtime(healthy):
  journal = touch(healthy / "daily" / "2026-11-29.tar.append_journal")
  facts = collect_tree(healthy)
  name = "APPEND-JOURNAL-STALE"
  assert _severity(inv.check_invariants(facts), name) == "n/a"
  prev = json.loads(json.dumps(facts))
  os.utime(journal, (OLD + 60, OLD + 60))
  later = collect_tree(healthy)
  ctx = inv.InvariantContext(prev_facts=prev)
  assert _severity(inv.check_invariants(later, ctx), name) == "info"


def test_pending_not_busy_without_census_is_skipped(healthy):
  facts = collect_tree(healthy)
  assert _severity(inv.check_invariants(facts), "PENDING-NOT-BUSY") == (
    "skipped"
  )


def test_job_store_stale_quiet_when_queues_unchanged(healthy):
  path = healthy / "archive" / ".sync_timedb_job_store.json"
  os.utime(path, (NOW - 600, NOW - 600))
  facts = collect_tree(healthy)
  quiet = inv.InvariantContext(queues_changing=False)
  unknown = inv.InvariantContext()
  name = "JOB-STORE-STALE"
  assert _severity(inv.check_invariants(facts, quiet), name) == "info"
  assert _severity(inv.check_invariants(facts, unknown), name) == "skipped"


def test_decomp_tmp_quiet_while_its_restore_runs(healthy):
  touch(healthy / "daily" / "2026-01-05.tar.decomp.tmp", mtime=NOW - 3600)
  procs = [main_proc(), restore_proc(5000, healthy / "daily", "2026-01-05")]
  facts = collect_tree(healthy, procs)
  assert _severity(inv.check_invariants(facts), "DECOMP-TMP-STALE") == "info"


def test_persistence_reset_not_applicable_without_main(healthy):
  facts = collect_tree(healthy, procs=[])
  assert _severity(inv.check_invariants(facts), "PERSISTENCE-RESET") == "n/a"


def _salvage_finding(root):
  facts = collect_tree(root)
  hits = _by_name(inv.check_invariants(facts))["SALVAGE-STALE"]
  assert len(hits) == 1
  return hits[0]


def test_salvage_stale_restore_failed_warns_with_operator_action(healthy):
  _salvage(healthy, "2026-01-06", "restore_failed")
  f = _salvage_finding(healthy)
  assert f.severity == "warn"
  assert "restore_failed" in f.message and "operator" in f.message


def test_salvage_stale_leftover_on_done_day_warns_as_leak(healthy):
  _salvage(healthy, "2026-01-01", "salvaged")
  f = _salvage_finding(healthy)
  assert f.severity == "warn" and "leak" in f.message


def test_salvage_stale_orphan_tail_on_done_day_warns_as_leak(healthy):
  _salvage(healthy, "2026-01-01", None)
  f = _salvage_finding(healthy)
  assert f.severity == "warn" and "leak" in f.message


def _restore_failed_rows(covered):
  return {
    "daily_archive": {
      "salvage": [
        {
          "name": "2026-10-27.512.json",
          "day": "2026-10-27",
          "status": "restore_failed",
          "covered": covered,
        },
        {
          "name": "2026-10-27.512.tail",
          "day": "2026-10-27",
          "status": "restore_failed",
        },
      ]
    },
    "manifests": {"done_days": ["2026-10-27"]},
  }


def test_salvage_stale_covered_restore_failed_is_info():
  """hpcperfstats04 2026-12-07: the zst holds the dropped member at full
  size, the tar is gone and the day is done, so the pair is a redundant
  fragment the idle pass removes; the operator advice cannot apply."""
  (f,) = inv.check_salvage_stale(
    _restore_failed_rows(True), inv.InvariantContext()
  )
  assert f.severity == "info"
  assert "1 restore_failed pair(s) covered" in f.message
  assert f.message.startswith("0 tar salvage file(s) in progress")


@pytest.mark.parametrize("covered", [False, None])
def test_salvage_stale_uncovered_restore_failed_still_warns(covered):
  (f,) = inv.check_salvage_stale(
    _restore_failed_rows(covered), inv.InvariantContext()
  )
  assert f.severity == "warn" and "operator" in f.message


def test_salvage_stale_in_progress_salvage_is_info(healthy):
  _salvage(healthy, "2026-01-06", "backed_up")
  _salvage(healthy, "2026-01-07", "salvaged")
  assert _salvage_finding(healthy).severity == "info"


def test_pending_not_busy_ignores_queued_discover():
  """A queued discover is timer-claimed (SYNC-STALL-DISCOVER covers it)."""
  store = {"present": True, "pending": {"discover": 1}, "ingest_queued": 0}
  ctx = inv.InvariantContext(busy_kinds=frozenset())
  out = inv.check_pending_not_busy({"job_store": store}, ctx)
  assert out[0].severity == "info"
  store["pending"]["append"] = 2
  out = inv.check_pending_not_busy({"job_store": store}, ctx)
  assert out[0].severity == "warn" and "discover" not in out[0].message


def test_tar_zst_dual_quiet_when_the_day_was_seal_waiting_last_tier():
  """hpcperfstats04 2026-12-17: 12-04 and 12-12 warned at T2 though they
  were in their seal quiet wait at T1 and became seal-quiet minutes before
  T2; day close resealed and dropped both tars 4 min after T2. A day is
  stuck only when it was dual, done and seal-quiet at both tiers."""
  facts = _dual_facts(DUAL_02[:3])
  prev = _dual_facts(DUAL_02[:3])
  prev["seal_wait"]["waiting"] = dict.fromkeys(DUAL_02[:2], "quiet_wait")
  out = inv.check_tar_zst_dual(facts, inv.InvariantContext(prev_facts=prev))
  assert out[0].severity == "warn"
  assert out[0].actual == DUAL_02[2:3]
  prev["seal_wait"]["waiting"][DUAL_02[2]] = "append_pending"
  out = inv.check_tar_zst_dual(facts, inv.InvariantContext(prev_facts=prev))
  assert out[0].severity == "info"

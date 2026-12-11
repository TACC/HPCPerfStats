"""A complete day must not leave its day-removal manifest open.

The daily-dir scan (DE-24) enqueues a sealed-only day while its manifest
phase is not ``done``; the day_close worker returns ``complete`` for a day
that is already filesystem-complete. Unless the worker closes the manifest,
the two predicates disagree and the day is claimed and vacated forever.
"""

import json

from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore


def _zst_only_day_with_open_manifest(tmp_path, day, phase):
  daily = tmp_path / "daily"
  daily.mkdir(exist_ok=True)
  manifests = tmp_path / ".sync_timedb_day_raw_removal"
  manifests.mkdir(exist_ok=True)
  (daily / f"{day}.tar.zst").write_bytes(b"zst")
  manifest = manifests / f"{day}.json"
  manifest.write_text(
    json.dumps(
      {
        "phase": phase,
        "entries": {},
        "tar_path": str(daily / f"{day}.tar"),
      }
    )
  )
  return daily, manifest


def _phase(manifest_path):
  with open(manifest_path, encoding="utf-8") as fh:
    return json.load(fh).get("phase")


def _run(daily, tmp_path, day, lines=None):
  sink = lines if lines is not None else []
  return qo._run_day_close_job(
    str(daily / f"{day}.tar"),
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **k: sink.append(str(msg)),
  )


def _scan(client, daily, tmp_path):
  return qo._enqueue_day_closes_for_daily_dir(
    client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
  )


def test_complete_day_close_closes_open_manifest_and_stops_requeue(
  tmp_path, monkeypatch
):
  """Already-complete day: worker closes the manifest; the scan stops."""
  day = "2020-02-01"
  daily, manifest = _zst_only_day_with_open_manifest(
    tmp_path, day, "verification_complete"
  )
  client = SyncTimedbJobStore("")
  assert _scan(client, daily, tmp_path) == 1
  lines = []
  with monkeypatch.context() as m:
    m.setattr(qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False)
    m.setattr(qo.jr, "day_close_is_complete", lambda *a, **k: True)
    assert _run(daily, tmp_path, day, lines) == "complete"
  assert _phase(manifest) == "done"
  assert any("manifest closed" in ln and f"day={day}" in ln for ln in lines)
  claim = jq.claim_list_job(
    client,
    kind=jq.JOB_KIND_DAY_CLOSE,
    owner_token=jq.make_lease_owner_token(),
  )
  jq.ack_job(
    client,
    kind=jq.JOB_KIND_DAY_CLOSE,
    identity=claim.identity,
    owner_token=claim.owner_token,
  )
  assert _scan(client, daily, tmp_path) == 0


def test_complete_day_close_leaves_done_manifest_untouched(
  tmp_path, monkeypatch
):
  """A manifest already at done is not rewritten."""
  day = "2020-02-02"
  daily, manifest = _zst_only_day_with_open_manifest(tmp_path, day, "done")
  before = manifest.stat().st_mtime_ns
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.jr, "day_close_is_complete", lambda *a, **k: True)
  lines = []
  assert _run(daily, tmp_path, day, lines) == "complete"
  assert manifest.stat().st_mtime_ns == before
  assert not any("manifest closed" in ln for ln in lines)


def test_incomplete_day_close_leaves_manifest_open(tmp_path, monkeypatch):
  """Not complete (seal quiet gate): the manifest must stay open."""
  day = "2020-02-03"
  daily, manifest = _zst_only_day_with_open_manifest(
    tmp_path, day, "verification_complete"
  )
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(
    qo.jr, "day_seal_wait_reason", lambda *a, **k: "quiet_wait"
  )
  assert _run(daily, tmp_path, day) == "deferred_quiet"
  assert _phase(manifest) == "verification_complete"


class _Lister:
  def __init__(self, paths):
    self.paths = paths

  def closed_raw_paths_on_disk(self, _tar):
    return list(self.paths)


def test_sentinel_with_no_raw_left_does_not_defer_the_seal(tmp_path):
  """H19 sentinel, raw all deleted: nothing remains, so the seal may run.

  hpcperfstats04 2026-10-29: 09-18 manifest ``done`` with 0 raw on disk, tar
  10541 members vs zst 10526; the seal was deferred every claim and
  ``post_seal_verify`` failed forever.
  """
  import tarfile

  tar = tmp_path / "2020-01-10.tar"
  with tarfile.open(tar, "w"):
    pass
  assert qo._remaining_raw_all_in_open_tar(
    _Lister([]), str(tar), {str(tar): ["skip_merge_remaining_raw"]}, True
  )


def test_sentinel_without_lister_still_defers_the_seal(tmp_path):
  """No way to list remaining raw: unknown is not none, keep deferring."""
  import tarfile

  tar = tmp_path / "2020-01-11.tar"
  with tarfile.open(tar, "w"):
    pass
  assert not qo._remaining_raw_all_in_open_tar(
    object(), str(tar), {str(tar): ["skip_merge_remaining_raw"]}, True
  )


def test_sentinel_with_raw_not_in_tar_still_defers_the_seal(tmp_path):
  """A remaining raw file not yet appended keeps the DE-26 no-seal rule."""
  import tarfile

  tar = tmp_path / "2020-01-12.tar"
  raw = tmp_path / "h" / "1578830400"
  raw.parent.mkdir()
  raw.write_text("late")
  with tarfile.open(tar, "w"):
    pass
  assert not qo._remaining_raw_all_in_open_tar(
    _Lister([str(raw)]),
    str(tar),
    {str(tar): ["skip_merge_remaining_raw"]},
    True,
  )


def test_job_entry_completeness_check_logs_stage_enter_first(
  tmp_path, monkeypatch
):
  """The zst-only completeness check walks the raw tree: log it first.

  hpcperfstats01 2026-11-02: 05-01, 06-20, 06-22 and 06-26 held day_close
  slots for ~10 hours inside this check with nothing after their claim line.
  """
  day = "2020-02-03"
  daily, _manifest = _zst_only_day_with_open_manifest(
    tmp_path, day, "verification_complete"
  )
  lines = []

  def _check(*_a, **_k):
    assert any(
      f"stage_enter day={day} stage=complete_check" in ln for ln in lines
    )
    return True

  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.jr, "day_close_is_complete", _check)
  assert _run(daily, tmp_path, day, lines) == "complete"


def _close_complete_day(tmp_path, monkeypatch, day, entries):
  daily, manifest = _zst_only_day_with_open_manifest(
    tmp_path, day, "verification_complete"
  )
  doc = json.loads(manifest.read_text())
  doc["entries"] = entries
  manifest.write_text(json.dumps(doc))
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.jr, "day_close_is_complete", lambda *a, **k: True)
  assert _run(daily, tmp_path, day) == "complete"
  assert _phase(manifest) == "done"
  return json.loads(manifest.read_text())["entries"]


def _unproven(*paths):
  return {
    str(p): {"status": "verified", "delete_deferred": "sealed_copy_unproven"}
    for p in paths
  }


def _verified_pending(entries):
  return sum(
    1
    for e in entries.values()
    if e.get("status") == "verified" and not e.get("deleted")
  )


def test_complete_day_close_marks_absent_verified_raw_deleted(
  tmp_path, monkeypatch
):
  """DE-24 close: verified entries whose raw is gone become deleted.

  Production 2026-12-06: done zst-only days on hpcperfstats01/02/04 held
  thousands of verified, not deleted entries tagged sealed_copy_unproven
  whose raw files were all gone from disk.
  """
  gone = [tmp_path / "h" / f"158054{i}00" for i in range(3)]
  after = _close_complete_day(
    tmp_path, monkeypatch, "2020-02-04", _unproven(*gone)
  )
  assert _verified_pending(after) == 0
  for path in gone:
    assert after[str(path)]["deleted"] is True
    assert after[str(path)]["delete_reason"] == "already_absent"


def test_complete_day_close_leaves_verified_raw_on_disk_untouched(
  tmp_path, monkeypatch
):
  """Bookkeeping only: an entry whose raw still exists stays verified."""
  kept = tmp_path / "h" / "1580860800"
  kept.parent.mkdir()
  kept.write_text("raw")
  gone = tmp_path / "h" / "1580864400"
  after = _close_complete_day(
    tmp_path, monkeypatch, "2020-02-05", _unproven(kept, gone)
  )
  assert kept.is_file()
  assert "deleted" not in after[str(kept)]
  assert after[str(kept)]["status"] == "verified"
  assert after[str(gone)]["delete_reason"] == "already_absent"
  assert _verified_pending(after) == 1

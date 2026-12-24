"""Unit tests for sync_timedb_negative_states (environment class, G2 table)."""

from __future__ import annotations

import errno

from hpcperfstats.dbload.lib import sync_timedb_negative_states as ns


def test_environment_error_follows_chained_cause():
  try:
    try:
      raise BlockingIOError(errno.EAGAIN, "again")
    except BlockingIOError as inner:
      raise RuntimeError("wrapper") from inner
  except RuntimeError as exc:
    assert ns.is_environment_error(exc)
  assert not ns.is_environment_error(None)
  assert not ns.is_environment_error(RuntimeError("plain"))


def test_stderr_markers_and_tags():
  assert ns.stderr_reports_environment_error("No space left on device")
  assert not ns.stderr_reports_environment_error("Unexpected EOF in archive")
  assert ns.environment_error_tag(PermissionError(13, "x")) == "env:EACCES"
  assert ns.environment_error_tag(RuntimeError("x")) == "env:RuntimeError"


def test_negative_state_exit_default_and_known():
  assert ns.negative_state_exit("day_close_outcome", "error") == (
    ns.DEFAULT_NEGATIVE_EXIT
  )
  assert ns.negative_state_exit("day_removal_status", "skipped_quarantine") == (
    "terminal_quarantine"
  )


def test_write_failed_outcome_is_environment_requeue():
  """DE-22: a failed DB chunk write retries without burning file attempts."""
  import inspect

  from hpcperfstats.dbload import sync_timedb as st

  assert ns.negative_state_exit("ingest_outcome", "write_failed") == (
    "env_requeue"
  )
  src = inspect.getsource(st)
  assert src.count('outcome="ingested" if ingest_ok else "write_failed"') == 2


def test_delete_deferred_values_have_exit_entries():
  """Every ``delete_deferred`` tag the DL-3 delete gate writes has an exit,
  including the R2-5 ``dl3_prefix_pending`` (worker fills the prefix cache).
  """
  import inspect

  from hpcperfstats.dbload.lib import (
    sync_timedb_day_raw_removal as drr,
    sync_timedb_sealed_member_map as smm,
  )

  table = ns.SYNC_TIMEDB_NEGATIVE_STATE_EXITS["delete_deferred"]
  assert ns.negative_state_exit("delete_deferred", smm.DL3_PREFIX_PENDING) == (
    "prefix_worker_retry"
  )
  src = inspect.getsource(drr._DayRawRemovalState._apply_batch_delete_body)
  for tag in (
    "active_ingest",
    "sealed_copy_unproven",
    "write_lock_contended",
    "reseal_pending",
  ):
    assert f'"{tag}"' in src and tag in table
  assert "DL3_PREFIX_PENDING" in src


def test_negative_state_exits_cover_new_values():
  """INV-NEG: every raw gate yield reason the day close emits has an exit."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  table = ns.SYNC_TIMEDB_NEGATIVE_STATE_EXITS["day_close_raw_gate"]
  assert set(table) == {
    "unarchived_raw",
    "unarchived_raw_gate",
    "unarchived_raw_check_failed",
  }
  assert ns.negative_state_exit(
    "day_close_raw_gate", "unarchived_raw_gate"
  ) == ("idle_or_max_hold_release")
  src = inspect.getsource(qo._run_day_close_job)
  for reason in table:
    assert reason in src
  assert ns.negative_state_exit(
    "day_close_outcome", "raw_gate_check_failed"
  ) == ("env_requeue")
  assert '"raw_gate_check_failed"' in inspect.getsource(
    qo._drain_day_close_ready
  )


def test_late_hold_has_an_exit_and_is_reached_by_append_dispatch():
  """INV-NEG: the append dispatch late hold has an exit row."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  assert set(ns.SYNC_TIMEDB_NEGATIVE_STATE_EXITS["append_restore_hold"]) == {
    "late_hold",
    "restored_tar_cap",
  }
  assert ns.negative_state_exit("append_restore_hold", "late_hold") == (
    "fraction_or_restore_or_max_hold_release"
  )
  src = inspect.getsource(qo._try_submit_pending_append_days)
  assert "lah.late_hold(" in src and "lah.clear_late_hold(" in src


def test_restored_tar_cap_has_an_exit_and_is_reached_by_append_dispatch():
  """INV-NEG: the restored-tar cap hold names its clear (reseal + drop)."""
  import inspect

  from hpcperfstats.dbload.lib import (
    sync_timedb_queue_orchestrator as qo,
    sync_timedb_space_pressure as sp,
  )

  assert ns.negative_state_exit("append_restore_hold", "restored_tar_cap") == (
    "restored_day_reseal_and_tar_drop"
  )
  src = inspect.getsource(qo._try_submit_pending_append_days)
  assert "space.restored_tar_cap_reached(" in src
  assert "restored_tar_cap_reached(" in inspect.getsource(sp.admit_restore)

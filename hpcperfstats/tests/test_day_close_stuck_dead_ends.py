"""Dead-ended days come back: weekly terminal retry, resettable re-verify budget.

A terminal day_close dead letter blocked its day forever, and a day whose
re-verify budget ran out failed every claim before the parity check that alone
could reset the budget.
"""

from __future__ import annotations

import os

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  negative_state_exit,
)
from hpcperfstats.tests.test_sync_timedb_queue_orchestrator import (
  _drain_one,
  _guard_day,
  _job,
)

WEEK = 7 * 86400.0
T0 = 1_785_000_000.0


@pytest.fixture(autouse=True)
def _apply_mode(monkeypatch):
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "apply")
  monkeypatch.setattr(jq, "_running_build", lambda: "build-1")
  monkeypatch.setattr(qo, "_TERMINAL_HELD_LOG_STATE", {})


def _terminal_day(tmp_path):
  tar = tmp_path / "2026-07-20.tar"
  tar.write_bytes(b"tar")
  (tmp_path / "2026-07-20.tar.zst").write_bytes(b"zst")
  entry = None
  while not (entry and entry["terminal"]):
    entry = jq.upsert_queue_dead_letter(
      str(tmp_path),
      kind=jq.JOB_KIND_DAY_CLOSE,
      identity=str(tar),
      attempt=5,
      reason="error",
      now=T0,
    )
  return tar


def _readmit(tmp_path, now):
  client = SyncTimedbJobStore("")
  lines = []
  qo._readmit_due_dead_letters(
    client, str(tmp_path), log_fn=lambda m, **_k: lines.append(str(m)), now=now
  )
  claim = jq.claim_list_job(
    client,
    kind=jq.JOB_KIND_DAY_CLOSE,
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )
  return claim, lines


def _blocked(tmp_path, tar):
  return jq.dead_letter_blocked(
    str(tmp_path), kind=jq.JOB_KIND_DAY_CLOSE, identity=str(tar)
  )


@pytest.mark.parametrize("changed", ["tar", "zst", "build"])
def test_changed_terminal_day_is_retried_after_a_week(
  tmp_path, monkeypatch, changed
):
  tar = _terminal_day(tmp_path)
  if changed == "build":
    monkeypatch.setattr(jq, "_running_build", lambda: "build-2")
  else:
    path = str(tar) + (".zst" if changed == "zst" else "")
    os.utime(path, ns=(1, 1))
  claim, _lines = _readmit(tmp_path, T0 + WEEK - 60)
  assert claim is None and _blocked(tmp_path, tar), "at most weekly"
  claim, lines = _readmit(tmp_path, T0 + WEEK)
  assert claim is not None and claim.identity == str(tar)
  assert not _blocked(tmp_path, tar)
  errors = [ln for ln in lines if ln.startswith("ERROR: ")]
  assert len(errors) == 1
  assert "dead_letter terminal_retry kind=day_close" in errors[0]
  assert f"identity={tar} reason=error changed={changed}" in errors[0]


def test_retried_day_gets_the_full_attempt_chain(tmp_path, monkeypatch):
  tar = _terminal_day(tmp_path)
  monkeypatch.setattr(jq, "_running_build", lambda: "build-2")
  _readmit(tmp_path, T0 + WEEK)
  entry = jq.upsert_queue_dead_letter(
    str(tmp_path),
    kind=jq.JOB_KIND_DAY_CLOSE,
    identity=str(tar),
    attempt=5,
    reason="error",
    now=T0 + WEEK,
  )
  assert entry["cycle"] == 1 and not entry["terminal"]


def test_unchanged_terminal_day_stays_held_and_is_logged_once(tmp_path):
  tar = _terminal_day(tmp_path)
  logged = []
  for hour in range(5):
    claim, lines = _readmit(tmp_path, T0 + WEEK + hour * 3600)
    assert claim is None and _blocked(tmp_path, tar)
    logged += [ln for ln in lines if "dead_letter terminal_held" in ln]
  assert len(logged) == 1
  assert logged[0].startswith("ERROR: ") and f"identity={tar}" in logged[0]


def test_terminal_entry_without_evidence_is_retried(tmp_path):
  """An entry written before the evidence existed gets one retry."""
  tar = _terminal_day(tmp_path)
  entries = jq._load_dead_letter_entries(str(tmp_path))
  for entry in entries:
    entry.pop("evidence")
  jq._save_dead_letter_entries(str(tmp_path), entries)
  claim, _lines = _readmit(tmp_path, T0 + WEEK)
  assert claim is not None and claim.identity == str(tar)


def test_terminal_ingest_is_not_retried(tmp_path, monkeypatch):
  raw = tmp_path / "1784549600"
  raw.write_text("x")
  entry = None
  while not (entry and entry["terminal"]):
    entry = jq.upsert_queue_dead_letter(
      str(tmp_path),
      kind=jq.JOB_KIND_INGEST,
      identity=str(raw),
      attempt=5,
      reason="error",
      now=T0,
    )
  assert "evidence" not in entry
  monkeypatch.setattr(jq, "_running_build", lambda: "build-2")
  _readmit(tmp_path, T0 + 10 * WEEK)
  assert jq.dead_letter_blocked(
    str(tmp_path), kind=jq.JOB_KIND_INGEST, identity=str(raw)
  )


def test_report_mode_retries_nothing(tmp_path, monkeypatch):
  tar = _terminal_day(tmp_path)
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "report")
  monkeypatch.setattr(jq, "_running_build", lambda: "build-2")
  claim, _lines = _readmit(tmp_path, T0 + WEEK)
  assert claim is None and _blocked(tmp_path, tar)


def _spent_day(tmp_path, monkeypatch, *, parity):
  """A day whose re-verify budget is spent; returns the state and outcome."""
  from datetime import datetime

  from hpcperfstats.dbload.lib import (
    conf_parser as cfg,
    sync_timedb_day_raw_removal as drr,
    sync_timedb_job_reconstruct as jr,
  )
  from hpcperfstats.tests.test_sync_timedb_day_raw_removal import (
    _append_member,
    _make_coordinator,
    _seal_day,
    _two_segments,
  )

  monkeypatch.setattr(cfg, "get_sync_noprogress_escalate_after", lambda: 2)
  day = datetime(2026, 8, 31)
  seg_a, seg_b = _two_segments(tmp_path, day)
  tar_path, _zst = _seal_day(tmp_path, seg_a, day)
  if not parity:
    _append_member(tar_path, seg_b)
  coord = _make_coordinator(tmp_path)
  state = coord._get_or_create_day(tar_path)
  with state._lock:
    state._manifest["reverify_cycles"] = 3
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *_a, **_k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *_a, **_k: "")
  monkeypatch.setattr(drr, "DayRawRemovalCoordinator", lambda **_k: coord)
  lines = []
  outcome = qo._run_day_close_job(
    "2026-08-31",
    tgz_archive_dir=str(tmp_path / "daily"),
    archive_data_dir=str(tmp_path),
    log_fn=lambda m, **_k: lines.append(str(m)),
  )
  return state, outcome, lines


def test_spent_reverify_budget_with_parity_runs_the_day(tmp_path, monkeypatch):
  """tar == zst proves the repairs worked, so the claim goes on."""
  state, outcome, lines = _spent_day(tmp_path, monkeypatch, parity=True)
  assert outcome not in ("verify_failed", "reverify_exhausted"), lines
  assert not state.reverify_exhausted()
  assert not any("reverify_cycles exhausted" in ln for ln in lines)


def test_spent_reverify_budget_cools_down_with_a_fresh_budget(
  tmp_path, monkeypatch
):
  state, outcome, lines = _spent_day(tmp_path, monkeypatch, parity=False)
  assert outcome == "reverify_exhausted", lines
  assert sum("reverify_cycles exhausted" in ln for ln in lines) == 1
  assert not state.reverify_exhausted(), "the readmitted claim must run"


def test_reverify_exhausted_goes_to_the_cooldown_at_once(tmp_path, monkeypatch):
  seen, _tracker, _ident = _drain_one(
    tmp_path, monkeypatch, "reverify_exhausted"
  )
  assert seen == [("dead_letter", "reverify_exhausted")]
  assert (
    negative_state_exit("day_close_outcome", "reverify_exhausted")
    == "dead_letter_now"
  )


def test_corrupt_open_tar_on_the_skip_merge_path_is_repaired(
  tmp_path, monkeypatch
):
  """With no sealed copy nothing else sends a truncated tar to the repair."""
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, tar, calls = _guard_day(tmp_path, monkeypatch)
  (daily / (tar.name + ".zst")).unlink()
  with open(tar, "r+b") as fh:
    fh.truncate(1024 + 512 + 10)  # inside the second member's data
  lines = []
  _job(daily, tmp_path, lines)
  assert calls["reconcile"] == 1, lines
  assert not any("skip_merge day=" in ln for ln in lines), lines
  assert not any("day_close error" in ln for ln in lines), lines

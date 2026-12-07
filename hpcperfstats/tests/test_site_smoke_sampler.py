"""site_smoke sampler: seed determinism, ranges, API page picks, empty data."""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta

import pytest

from hpcperfstats.tests.site_smoke_import import FakeAdapter, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import sampler
from site_smoke.config import Secrets
from site_smoke.truth_db import TruthDB, TruthError
# isort: on

DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(0, 60, 3)]


class FakeTruth:
  """DB truth stand-in answering the sampler's queries from a fixture."""

  tz = "America/Chicago"

  def __init__(self, day_counts=None, fail=False) -> None:
    self._counts = (
      day_counts
      if day_counts is not None
      else [(d, (i * 7) % 11 + 1) for i, d in enumerate(DAYS)]
    )
    self.fail = fail
    self.count_calls: list[tuple] = []

  def day_counts(self, record=None):
    self.count_calls.append(("all",))
    if self.fail:
      raise TruthError("S_DAY_COUNTS", "canceled", timeout=True)
    return list(self._counts)

  def recent_day_counts(self, days, record=None):
    self.count_calls.append(("recent", days))
    if self.fail:
      raise TruthError("S_RECENT_DAY_COUNTS", "canceled", timeout=True)
    return list(self._counts)

  def day_page_jids(self, day, limit, record=None):
    return [f"{day:%m%d}-{n}" for n in range(5)]

  def day_special_jobs(self, day, gpu_types, record=None):
    return {
      "multi-node": f"{day:%m%d}-mn",
      "gpu": None,
      "failed": f"{day:%m%d}-1",
    }

  typed_calls: list | None = None

  def day_typed_job(self, day, record=None):
    self.typed_calls = [*(self.typed_calls or []), day]
    return None

  def job_rows(self, jids, record=None):
    return {
      jid: {
        "username": f"u{len(jid) % 3}",
        "account": "acct",
        "queue": "normal",
        "host_list": ["c1", "c2"],
        "schema_types": ["cpu", "mem"],
      }
      for jid in jids
    }


@pytest.fixture(autouse=True)
def _offline_names(monkeypatch) -> None:
  """Keep host and GPU names independent of the local INI."""
  monkeypatch.setattr(sampler, "host_fqdn", lambda h: f"{h}.site")
  monkeypatch.setattr(sampler, "_gpu_types", lambda: frozenset({"nvidia_gpu"}))


def _db_ctx(tmp_path, seed=7, truth=None, **overrides):
  """Context without an operator key (DB page order), with FakeTruth."""
  sizes = {"max_days": 6, "max_jobs_per_day": 5, **overrides}
  ctx = make_ctx(tmp_path, seed=seed, **sizes)
  ctx.truth = truth or FakeTruth()
  return ctx


def test_same_seed_gives_same_samples(tmp_path) -> None:
  """Replaying a seed on the same data reproduces the sample exactly."""
  first, second = _db_ctx(tmp_path / "a"), _db_ctx(tmp_path / "b")
  sampler.build_samples(first)
  sampler.build_samples(second)
  assert first.samples == second.samples
  assert first.samples.seed == 7


def test_different_seed_changes_random_picks(tmp_path) -> None:
  """Another seed picks other random days (newest/busiest/oldest stay)."""
  samples = []
  for seed in (1, 2, 3, 4):
    ctx = _db_ctx(tmp_path / str(seed), seed=seed)
    sampler.build_samples(ctx)
    samples.append(ctx.samples)
  assert len({tuple(s.days) for s in samples}) > 1
  assert {s.days[0] for s in samples} == {DAYS[-1].isoformat()}


def test_days_cover_newest_busiest_oldest_then_random(tmp_path) -> None:
  """Days start with newest, busiest, oldest and all have jobs."""
  ctx = _db_ctx(tmp_path)
  sampler.build_samples(ctx)
  counts = dict(FakeTruth()._counts)
  busiest = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
  days = ctx.samples.days
  assert days[:3] == [d.isoformat() for d in (DAYS[-1], busiest, DAYS[0])]
  assert len(days) == 6 == len(set(days))
  assert all(date.fromisoformat(d) in counts for d in days)


def test_random_calendar_days_stay_in_range(tmp_path) -> None:
  """Random calendar days lie between the oldest day and today (site TZ)."""
  for seed in range(20):
    ctx = _db_ctx(tmp_path / str(seed), seed=seed)
    sampler.build_samples(ctx)
    today = datetime.now(sampler.ZoneInfo(FakeTruth.tz)).date()
    for day in ctx.samples.random_days:
      assert DAYS[0] <= date.fromisoformat(day) <= today


def test_month_and_year_come_from_days_with_jobs(tmp_path) -> None:
  """The random month and year have jobs."""
  ctx = _db_ctx(tmp_path)
  sampler.build_samples(ctx)
  assert ctx.samples.month in {d.strftime("%Y-%m") for d in DAYS}
  assert ctx.samples.year == "2026"


def test_jobs_per_day_capped_and_kinds_ordered(tmp_path) -> None:
  """Each day yields at most max_jobs_per_day jobs in kind priority order."""
  ctx = _db_ctx(tmp_path, max_days=1, max_jobs_per_day=3)
  sampler.build_samples(ctx)
  jobs = ctx.samples.jobs
  assert [j.kind for j in jobs] == ["first", "last", "multi-node"]
  assert jobs[0].hosts == ["c1.site", "c2.site"]
  assert jobs[0].schema_types == ["cpu", "mem"]
  assert ctx.samples.queues == ["normal"]


def test_smoke_tier_samples_one_day_and_one_job(tmp_path) -> None:
  """Smoke sizes (1 day, 1 job) give the newest day's first job."""
  ctx = _db_ctx(tmp_path, max_days=1, max_jobs_per_day=1)
  sampler.build_samples(ctx)
  assert ctx.samples.days == [DAYS[-1].isoformat()]
  assert [j.kind for j in ctx.samples.jobs] == ["first"]


def test_api_page_one_used_when_operator_key_present(tmp_path) -> None:
  """With a staff key the first/last jobs come from API page 1."""
  page = {"job_list": [{"jid": "A"}, {"jid": "B"}, {"jid": "C"}]}
  adapter = FakeAdapter([(200, {}, json.dumps(page))])
  ctx = _db_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: adapter,
  )
  ctx.config.max_days = 1
  sampler.build_samples(ctx)
  assert [(j.kind, j.jid) for j in ctx.samples.jobs][:2] == [
    ("first", "A"),
    ("last", "C"),
  ]
  sent = adapter.sent[0]
  assert "end_time__date=" in sent.url
  assert sent.headers["X-API-Key"] == "k" * 64


def test_empty_data_gives_skipped_finding(tmp_path) -> None:
  """No jobs: empty samples and one SAMPLER-EMPTY skipped finding."""
  ctx = _db_ctx(tmp_path, truth=FakeTruth(day_counts=[]))
  sampler.build_samples(ctx)
  assert ctx.samples.days == [] and ctx.samples.jobs == []
  assert [(f.id, f.severity) for f in ctx.findings] == [
    ("SAMPLER-EMPTY", "skipped")
  ]


def test_truth_timeout_gives_skipped_finding(tmp_path) -> None:
  """A DB timeout while sampling skips instead of crashing the run."""
  ctx = _db_ctx(tmp_path, truth=FakeTruth(fail=True))
  sampler.build_samples(ctx)
  assert ctx.findings[0].severity == "skipped"
  assert "day counts query failed" in ctx.findings[0].message
  assert ctx.samples.jobs == []


def test_missing_truth_is_a_harness_error(tmp_path) -> None:
  """The sampler refuses to run before DB truth is open."""
  ctx = make_ctx(tmp_path)
  with pytest.raises(sampler.HarnessError):
    sampler.build_samples(ctx)


def test_pick_helpers_are_pure() -> None:
  """Page picks and merge order are deterministic for a seed."""
  rng = random.Random(3)  # noqa: S311 - seeded test data
  picks = sampler.pick_page_jobs(["a", "b", "c", "d"], rng)
  assert picks["first"] == "a" and picks["last"] == "d"
  assert picks["random"] in {"b", "c"}
  merged = sampler.merge_job_picks({**picks, "gpu": "a", "failed": "x"}, 10)
  assert [k for k, _ in merged][:3] == ["first", "last", "failed"]
  span = sampler.pick_calendar_days(date(2026, 1, 1), date(2026, 1, 3), rng, 9)
  assert span == ["2026-01-01", "2026-01-02", "2026-01-03"]


def test_one_job_run_keeps_a_job_with_metrics(tmp_path) -> None:
  """A 1-job day sampled only page 1's first job, which had no schema, so
  BROWSER-PAGES skipped typeDetail on three sites."""
  merged = sampler.merge_job_picks({"first": "a", "with-metrics": "b"}, 1)
  assert merged == [("with-metrics", "b")]
  assert sampler.merge_job_picks({"first": "a", "with-metrics": "a"}, 1) == [
    ("with-metrics", "a")
  ]
  truth = FakeTruth()
  special = truth.day_special_jobs
  truth.day_special_jobs = lambda day, gpu, record=None: {
    **special(day, gpu, record),
    "with-metrics": f"{day:%m%d}-wm",
  }
  ctx = _db_ctx(tmp_path, truth=truth, max_days=1, max_jobs_per_day=1)
  sampler.build_samples(ctx)
  assert [j.kind for j in ctx.samples.jobs] == ["with-metrics"]


class _UntypedPicksTruth(FakeTruth):
  """Day whose capped picks have no schema while other jobs have one."""

  def day_typed_job(self, day, record=None):
    super().day_typed_job(day, record)
    return f"{day:%m%d}-typed"

  def job_rows(self, jids, record=None):
    rows = super().job_rows(jids, record)
    for jid, row in rows.items():
      row["schema_types"] = ["cpu"] if jid.endswith("-typed") else None
    return rows


def test_capped_pick_without_schema_adds_the_days_typed_job(tmp_path) -> None:
  """hpcperfstats01/03 T1 2026-12-07: the one smoke job (jid 3798669 /
  1197688) had no host_data schema while about half of the day's jobs had
  one, so BROWSER-PAGES skipped typeDetail; the 638bf336 API derive found
  none either (the API serves a schema only from a fingerprint-current
  detail artifact)."""
  truth = _UntypedPicksTruth()
  ctx = _db_ctx(tmp_path, truth=truth, max_days=1, max_jobs_per_day=1)
  sampler.build_samples(ctx)
  day = DAYS[-1]
  assert truth.typed_calls == [day]
  assert [(j.jid, j.kind, j.schema_types) for j in ctx.samples.jobs] == [
    (f"{day:%m%d}-0", "first", []),
    (f"{day:%m%d}-typed", "with-schema", ["cpu"]),
  ]


def test_capped_pick_with_schema_asks_no_typed_job(tmp_path) -> None:
  """The typed-job query runs only for a day whose capped picks lack one."""
  truth = FakeTruth()
  ctx = _db_ctx(tmp_path, truth=truth, max_days=1, max_jobs_per_day=1)
  sampler.build_samples(ctx)
  assert truth.typed_calls is None
  assert [j.kind for j in ctx.samples.jobs] == ["first"]


def test_smoke_tier_reads_only_the_bounded_recent_window(tmp_path) -> None:
  """The smoke tier never asks for the whole-table day GROUP BY."""
  truth = FakeTruth()
  sampler.build_samples(_db_ctx(tmp_path, truth=truth))
  assert truth.count_calls == [("recent", sampler.SMOKE_DAY_WINDOW)]


def test_deep_tier_reads_every_day(tmp_path) -> None:
  """Only the deep tier needs the all-time busiest day."""
  truth = FakeTruth()
  ctx = _db_ctx(tmp_path, truth=truth)
  ctx.config.tier = "deep"
  sampler.build_samples(ctx)
  assert truth.count_calls == [("all",)]


class _QueryStub(TruthDB):
  """TruthDB whose ``query`` answers from canned rows per template."""

  def __init__(self, rows: dict[str, list[dict]]) -> None:
    super().__init__(None, "UTC")
    self.rows = rows
    self.asked: list[tuple[str, dict]] = []

  def query(self, name, params, record=None):
    self.asked.append((name, params))
    return self.rows[name]


def test_recent_day_counts_prepends_an_older_oldest_day() -> None:
  """The oldest day joins with count 0, so it never wins busiest."""
  stub = _QueryStub(
    {
      "S_RECENT_DAY_COUNTS": [{"day": date(2026, 11, 1), "n": 4}],
      "S_OLDEST_DAY": [{"day": date(2024, 3, 1)}],
    }
  )
  assert stub.recent_day_counts(35) == [
    (date(2024, 3, 1), 0),
    (date(2026, 11, 1), 4),
  ]
  assert stub.asked[0] == ("S_RECENT_DAY_COUNTS", {"tz": "UTC", "days": 35})
  rng = random.Random(1)  # noqa: S311 - seeded test data
  days = sampler.pick_days(stub.recent_day_counts(35), rng, 2)
  assert days == ["2026-11-01", "2024-03-01"]


def test_recent_day_counts_no_duplicate_when_oldest_is_in_window() -> None:
  """An oldest day already inside the window is not added twice."""
  stub = _QueryStub(
    {
      "S_RECENT_DAY_COUNTS": [{"day": date(2026, 11, 1), "n": 4}],
      "S_OLDEST_DAY": [{"day": date(2026, 11, 1)}],
    }
  )
  assert stub.recent_day_counts(35) == [(date(2026, 11, 1), 4)]

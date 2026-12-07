"""Seeded data sampler: the days, jobs and facets every data check walks.

``build_samples(ctx)`` reads job counts per end day in the site time zone
from DB truth (deep tier: every day; smoke tier, which repeated runs use:
the last ``SMOKE_DAY_WINDOW`` days plus the oldest day, both bounded by the
``end_time`` index), then picks (with ``random.Random(config.seed)``, so
``--seed`` replays a run on the same data):

- days with jobs: newest, busiest, oldest, then random ones, up to
  ``config.max_days``;
- random calendar days between the oldest day and today;
- one random month and one random year with jobs;
- per day up to ``config.max_jobs_per_day`` jobs: one with host_data
  schema types first (so a 1-job run can render typeDetail), then first and
  last of API page 1 (DB page order when no staff session exists),
  multi-node, GPU and failed jobs where present, and one random page-1 job;
  when none of a day's picks has schema types (the with-metrics job's
  schema can be cleared by later ingest), one more job of that day that has
  some (``TruthDB.day_typed_job``, kind ``with-schema``), so typeDetail
  renders while jobDetail keeps the first pick;
- per job its schema types, host FQDNs, user, account and queue.

Attributes:
  PAGE_SIZE (int): ``api/jobs/`` page size (``min(100, nj)`` in api.py).
  JOB_KIND_ORDER (tuple[str, ...]): Pick priority of job kinds per day.
  SMOKE_DAY_WINDOW (int): Days of per-day counts the smoke tier reads.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from site_smoke.finding import Finding, HarnessError
from site_smoke.samples import JobSample, Samples
from site_smoke.truth_db import TruthError

if TYPE_CHECKING:
  from site_smoke.client import SmokeResponse
  from site_smoke.config import RunContext

PAGE_SIZE = 100
SMOKE_DAY_WINDOW = 35
JOB_KIND_ORDER = (
  "with-metrics",
  "first",
  "last",
  "multi-node",
  "gpu",
  "failed",
  "random",
)


def role_get(
  ctx: RunContext,
  role: str,
  path: str,
  params: Mapping[str, Any] | None = None,
  *,
  expensive: bool = False,
) -> SmokeResponse:
  """GET ``path`` with a role's jar, sending the role key if no session yet.

  ``auth.bootstrap`` leaves an authenticated ``sessionid`` in the operator
  jar; when it is missing the operator key goes on this request instead.

  Args:
    ctx (RunContext): Run context.
    role (str): ``operator`` or ``anon``.
    path (str): Site path.
    params (Mapping[str, Any] | None): Query parameters.
    expensive (bool): Take an expensive-read token.

  Returns:
    SmokeResponse: The response.

  Examples:
    >>> role_get(ctx, "operator", "/api/home/")  # doctest: +SKIP
  """
  client = ctx.client_for(role)
  key = None
  if role == "operator" and not any(
    c.name == "sessionid" for c in client.session.cookies
  ):
    key = ctx.secrets.operator_key
  return client.get(path, params=params, expensive=expensive, api_key=key)


def json_or_none(resp: SmokeResponse) -> Any:
  """Return the decoded JSON body of a 200 response, else None.

  Args:
    resp (SmokeResponse): Response.

  Returns:
    Any: Parsed JSON, or None for a non-200 status or a non-JSON body.

  Examples:
    >>> from site_smoke.client import SmokeResponse
    >>> json_or_none(
    ...   SmokeResponse(200, {}, '{"a": 1}', "/", 1, None, False, None)
    ... )
    {'a': 1}
    >>> json_or_none(SmokeResponse(500, {}, "{}", "/", 1, None, False, None))
  """
  if resp.status != 200:
    return None
  try:
    return resp.json()
  except ValueError:
    return None


def pick_days(
  day_counts: list[tuple[date, int]], rng: random.Random, max_days: int
) -> list[str]:
  """Pick newest, busiest, oldest and random days with jobs.

  Args:
    day_counts (list[tuple[date, int]]): ``(day, jobs)`` sorted by day.
    rng (random.Random): Seeded generator.
    max_days (int): Days to return at most.

  Returns:
    list[str]: Distinct ``YYYY-MM-DD`` days in pick order.

  Examples:
    >>> rows = [(date(2026, 1, d), d % 3 + 1) for d in range(1, 9)]
    >>> pick_days(rows, random.Random(1), 3)
    ['2026-01-08', '2026-01-01', '2026-01-03']
  """
  if not day_counts or max_days <= 0:
    return []
  days = [day for day, _ in day_counts]
  busiest = max(day_counts, key=lambda row: (row[1], row[0]))[0]
  picked: list[date] = []
  for day in (days[-1], busiest, days[0]):
    if day not in picked:
      picked.append(day)
  rest = [day for day in days if day not in picked]
  picked.extend(
    rng.sample(rest, min(len(rest), max(0, max_days - len(picked))))
  )
  return [day.isoformat() for day in picked[:max_days]]


def pick_calendar_days(
  oldest: date, today: date, rng: random.Random, count: int
) -> list[str]:
  """Pick distinct random calendar days in ``[oldest, today]``.

  Args:
    oldest (date): First day with jobs.
    today (date): Current site-local day.
    rng (random.Random): Seeded generator.
    count (int): Days wanted.

  Returns:
    list[str]: Sorted ``YYYY-MM-DD`` days (fewer when the range is short).

  Examples:
    >>> pick_calendar_days(
    ...   date(2026, 1, 1), date(2026, 1, 1), random.Random(1), 2
    ... )
    ['2026-01-01']
  """
  span = max(0, (today - oldest).days)
  offsets = rng.sample(range(span + 1), min(count, span + 1))
  return sorted((oldest + timedelta(days=o)).isoformat() for o in offsets)


def pick_page_jobs(page_jids: list[str], rng: random.Random) -> dict[str, str]:
  """Pick the first, last and one random jid of page 1.

  Args:
    page_jids (list[str]): Jids in page order.
    rng (random.Random): Seeded generator.

  Returns:
    dict[str, str]: Kind (``first``, ``last``, ``random``) to jid; kinds
    the page is too short for are absent.

  Examples:
    >>> pick_page_jobs(["a", "b", "c"], random.Random(1))
    {'first': 'a', 'last': 'c', 'random': 'b'}
  """
  picks: dict[str, str] = {}
  if page_jids:
    picks["first"] = page_jids[0]
  if len(page_jids) > 1:
    picks["last"] = page_jids[-1]
  if len(page_jids) > 2:
    picks["random"] = rng.choice(page_jids[1:-1])
  return picks


def merge_job_picks(
  picks: Mapping[str, str | None], limit: int
) -> list[tuple[str, str]]:
  """Order picks by ``JOB_KIND_ORDER``, drop duplicates, keep ``limit``.

  Args:
    picks (Mapping[str, str | None]): Kind to jid (None when absent).
    limit (int): Jobs per day at most.

  Returns:
    list[tuple[str, str]]: ``(kind, jid)`` pairs.

  Examples:
    >>> merge_job_picks({"last": "b", "first": "a", "gpu": "a"}, 5)
    [('first', 'a'), ('last', 'b')]
  """
  out: list[tuple[str, str]] = []
  seen: set[str] = set()
  for kind in JOB_KIND_ORDER:
    jid = picks.get(kind)
    if jid and jid not in seen:
      seen.add(jid)
      out.append((kind, jid))
  return out[: max(0, limit)]


def _ordered_unique(values: Iterable[str | None]) -> list[str]:
  """Return the non-empty values in first-seen order without repeats.

  Args:
    values (Iterable[str | None]): Values.

  Returns:
    list[str]: Distinct non-empty values.

  Examples:
    >>> _ordered_unique(["b", None, "a", "b", ""])
    ['b', 'a']
  """
  return list(dict.fromkeys(v for v in values if v))


def host_fqdn(host: str) -> str:
  """Return the ``host_data`` FQDN form of an accounting host name.

  Args:
    host (str): ``job_data.host_list`` entry.

  Returns:
    str: Host with the site suffix (``as_host_data_fqdn``).

  Examples:
    >>> host_fqdn("c101-001")  # doctest: +SKIP
    'c101-001.cluster.example'
  """
  from hpcperfstats.dbload.lib.sync_timedb_jid_scope import as_host_data_fqdn

  return as_host_data_fqdn(host)


def _gpu_types() -> frozenset[str]:
  """Return the canonical GPU ``host_data`` type names.

  Returns:
    frozenset[str]: ``GPU_STATS_TYPES``.

  Examples:
    >>> "nvidia_gpu" in _gpu_types()  # doctest: +SKIP
    True
  """
  from hpcperfstats.dbload.lib.monitor_naming.canonical import GPU_STATS_TYPES

  return GPU_STATS_TYPES


def _page_jids(ctx: RunContext, day: str, use_api: bool) -> list[str]:
  """Return page-1 jids of ``day`` from the API, or DB page order.

  Args:
    ctx (RunContext): Run context (``truth``).
    day (str): ``YYYY-MM-DD``.
    use_api (bool): A staff API session is available.

  Returns:
    list[str]: Jids in page order (empty when the API fails).

  Examples:
    >>> _page_jids(ctx, "2026-01-02", True)  # doctest: +SKIP
    ['1002', '1001']
  """
  if not use_api:
    return ctx.truth.day_page_jids(date.fromisoformat(day), PAGE_SIZE)
  data = json_or_none(
    role_get(
      ctx,
      "operator",
      "/api/jobs/",
      {"end_time__date": day, "include_filter_options": "0"},
    )
  )
  rows = data.get("job_list") if isinstance(data, dict) else None
  return [str(row["jid"]) for row in rows or [] if row.get("jid")]


def _empty(seed: int) -> Samples:
  """Return a sample with nothing in it.

  Args:
    seed (int): Run seed.

  Returns:
    Samples: Empty sample.

  Examples:
    >>> _empty(3).days
    []
  """
  return Samples(seed, [], [], None, None, [], [], [], [])


def _skip(ctx: RunContext, message: str, queries: list[dict]) -> None:
  """Record an empty sample and one ``SAMPLER-EMPTY`` skipped finding.

  Args:
    ctx (RunContext): Run context.
    message (str): Why nothing was sampled.
    queries (list[dict]): Queries that ran.

  Returns:
    None

  Examples:
    >>> _skip(ctx, "no jobs", [])  # doctest: +SKIP
  """
  ctx.samples = _empty(ctx.config.seed)
  ctx.emit(
    Finding(
      id="SAMPLER-EMPTY",
      severity="skipped",
      layer="data",
      why_live="real-data",
      message=message,
      db_queries=queries,
    )
  )


def build_samples(ctx: RunContext) -> None:
  """Fill ``ctx.samples`` from DB truth and API page 1 with the run seed.

  Args:
    ctx (RunContext): Run context with ``truth`` open.

  Returns:
    None

  Raises:
    HarnessError: ``SAMPLER-NO-TRUTH`` when DB truth was not opened.

  Examples:
    >>> build_samples(ctx)  # doctest: +SKIP
  """
  truth = ctx.truth
  if truth is None:
    raise HarnessError("SAMPLER-NO-TRUTH", "DB truth is not open")
  cfg = ctx.config
  rng = random.Random(cfg.seed)  # noqa: S311 - seeded replay, not crypto
  queries: list[dict] = []
  try:
    day_counts = (
      truth.day_counts(queries)
      if cfg.tier == "deep"
      else truth.recent_day_counts(SMOKE_DAY_WINDOW, queries)
    )
  except TruthError as exc:
    _skip(ctx, f"day counts query failed: {exc}", queries)
    return
  if not day_counts:
    _skip(ctx, "job_data has no jobs; data checks have nothing to walk", [])
    return
  days = pick_days(day_counts, rng, cfg.max_days)
  today = datetime.now(ZoneInfo(truth.tz)).date()
  random_days = pick_calendar_days(
    day_counts[0][0], today, rng, max(1, cfg.max_days // 3)
  )
  months = sorted({day.strftime("%Y-%m") for day, _ in day_counts})
  years = sorted({str(day.year) for day, _ in day_counts})
  month, year = rng.choice(months), rng.choice(years)
  use_api = cfg.profile == "full" and bool(ctx.secrets.operator_key)
  picks_by_day: list[tuple[str, list[tuple[str, str]]]] = []
  try:
    for day in days:
      picks: dict[str, str | None] = dict(
        pick_page_jobs(_page_jids(ctx, day, use_api), rng)
      )
      picks.update(
        truth.day_special_jobs(date.fromisoformat(day), _gpu_types(), queries)
      )
      picks_by_day.append((day, merge_job_picks(picks, cfg.max_jobs_per_day)))
    rows = truth.job_rows(
      [jid for _, pairs in picks_by_day for _, jid in pairs], queries
    )
    for day, pairs in picks_by_day:
      if not any((rows.get(jid) or {}).get("schema_types") for _, jid in pairs):
        typed = truth.day_typed_job(date.fromisoformat(day), queries)
        if typed:
          pairs.append(("with-schema", typed))
          rows.update(truth.job_rows([typed], queries))
  except TruthError as exc:
    _skip(ctx, f"job sampling query failed: {exc}", queries)
    return
  jobs = [
    JobSample(
      jid=jid,
      day=day,
      kind=kind,
      user=rows[jid]["username"] or "",
      account=rows[jid]["account"] or "",
      queue=rows[jid]["queue"] or "",
      hosts=[host_fqdn(h) for h in rows[jid]["host_list"] or []],
      schema_types=list(rows[jid]["schema_types"] or []),
    )
    for day, pairs in picks_by_day
    for kind, jid in pairs
    if jid in rows
  ]
  ctx.samples = Samples(
    seed=cfg.seed,
    days=days,
    random_days=random_days,
    month=month,
    year=year,
    jobs=jobs,
    users=_ordered_unique(j.user for j in jobs),
    accounts=_ordered_unique(j.account for j in jobs),
    queues=_ordered_unique(j.queue for j in jobs),
  )
  ctx.log(
    f"sampled {len(days)} days, {len(random_days)} calendar days, "
    f"{len(jobs)} jobs (seed {cfg.seed})"
  )

"""Sample data classes filled by the sampler (``site_smoke.sampler``)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class JobSample:
  """One sampled job and the facets the checks fan out to.

  Attributes:
    jid (str): Job id.
    day (str): ``YYYY-MM-DD`` end day in the site time zone.
    kind (str): Why it was picked (``first``, ``last``, ``random``,
      ``multi-node``, ``gpu``, ``failed``).
    user (str): Job user.
    account (str): Job account.
    queue (str): Job queue.
    hosts (list[str]): Host FQDNs of the job.
    schema_types (list[str]): Schema types available for the job.
  """

  jid: str
  day: str
  kind: str
  user: str
  account: str
  queue: str
  hosts: list[str]
  schema_types: list[str]


@dataclass
class Samples:
  """Seeded sample of the data the run walks.

  Attributes:
    seed (int): Seed that produced the sample.
    days (list[str]): Days with jobs (newest, oldest, busiest, random).
    random_days (list[str]): Random calendar days.
    month (str | None): ``YYYY-MM`` sampled month.
    year (str | None): ``YYYY`` sampled year.
    jobs (list[JobSample]): Sampled jobs.
    users (list[str]): Users to visit.
    accounts (list[str]): Accounts to visit.
    queues (list[str]): Queues to visit.
  """

  seed: int
  days: list[str]
  random_days: list[str]
  month: str | None
  year: str | None
  jobs: list[JobSample]
  users: list[str]
  accounts: list[str]
  queues: list[str]

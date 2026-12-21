"""Unit tests for conf_parser with a temporary INI file."""

import pytest

from hpcperfstats.conftest import conf_parser_state_restored


@pytest.fixture(autouse=True)
def _conf_parser_restored():
  """Put conf_parser back on the session INI after tests that reload it
  onto their own ``tmp_path`` INI without ``temp_ini``.
  """
  with conf_parser_state_restored():
    yield


def test_config_path_from_env(temp_ini, monkeypatch):
  """Config is read from HPCPERFSTATS_INI when set."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  # Re-import so conf_parser reads the new env
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_debug() is False
  assert cfg.get_total_cores() == "4"
  assert cfg.get_db_name() == "test"
  assert cfg.get_host_name_ext() == "local"


def test_get_debug_true(temp_ini, monkeypatch):
  """get_debug returns True for yes/true/1."""
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace("debug = no", "debug = yes")
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_debug() is True


def test_seal_quiet_hours_defaults_to_24(temp_ini, monkeypatch):
  """Without the INI key a day must be quiet for 24 h before it seals."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  with open(temp_ini) as f:
    assert "sync_seal_quiet_hours" not in f.read()
  assert cfg.INI_OPTION_DEFAULTS["sync_seal_quiet_hours"] == "24"
  assert cfg.get_sync_seal_quiet_hours() == 24.0


def test_min_age_key_removed_and_leftover_line_ignored(temp_ini, monkeypatch):
  """``sync_day_close_min_age_hours`` is gone: no registry entry, no getter,
  no reconstruct default; a site INI that still sets it loads and the line
  has no effect on the seal quiet rule.
  """
  with open(temp_ini) as f:
    content = f.read()
  if "[PIPELINE]" not in content:
    content += "\n[PIPELINE]\n"
  content = content.replace(
    "[PIPELINE]\n", "[PIPELINE]\nsync_day_close_min_age_hours = 1\n", 1
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  importlib.reload(cfg)
  assert "sync_day_close_min_age_hours" not in cfg.INI_OPTION_DEFAULTS
  assert ("PIPELINE", "sync_day_close_min_age_hours") not in (
    cfg._INI_OPTION_REGISTRY_KEYS
  )
  assert not hasattr(cfg, "get_sync_day_close_min_age_hours")
  assert not hasattr(jr, "DAY_CLOSE_MIN_AGE_HOURS_DEFAULT")
  assert not hasattr(jr, "day_close_min_age_elapsed")
  assert cfg.get_sync_seal_quiet_hours() == 24.0


def test_absolute_concurrency_defaults(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.INI_OPTION_DEFAULTS["sync_ingest_pool_processes"] == "64"
  assert cfg.INI_OPTION_DEFAULTS["metrics_pool_processes"] == "32"
  assert cfg.get_sync_ingest_pool_processes() == 64
  assert cfg.get_metrics_pool_processes() == 32
  assert cfg.get_sync_ingest_hot_days() == 3
  assert cfg.get_gunicorn_workers() == 32
  assert cfg.get_listend_db_ingest_pool_processes() == 32
  assert cfg.get_listend_db_ingest_backpressure() == "drop"
  assert cfg.get_listend_db_ingest_flush_max_rows() == 2000
  assert cfg.get_listend_db_ingest_flush_hold_s() == 5.0
  assert cfg.get_listend_amqp_consumer_count() == 16
  assert cfg.get_metrics_plot_prewarm_mode() == "pipeline_required"
  assert cfg.get_sync_process_tree_rss_limit_cgroup_pct() == 40
  assert cfg.get_sync_process_tree_rss_exit_cgroup_pct() == 0
  assert cfg.get_sync_timedb_mem_telemetry() is False
  assert cfg.get_sync_cgroup_admit_headroom_mib() == 4096
  assert cfg.get_sync_cgroup_admit_max_file_cache_cgroup_pct() == 60
  assert cfg.get_sync_ingest_stuck_inflight_recycle_s() == 3600
  for dead in (
    "get_sync_write_lock_shards",
    "get_max_gunicorn_workers",
    "get_sync_pool_process_cap",
    "get_metrics_pool_process_cap",
    "get_metrics_pool_process_count",
    "get_metrics_pool_maxtasksperchild",
    "get_metrics_run_per_job_timeout_s",
    "get_pipeline_overlap_mode",
    "get_metrics_ingest_priority_scale",
    "get_metrics_min_processes",
    "derive_pipeline_cpuset_priority_budget",
    "pipeline_cpu_process_buckets",
    "get_metrics_prewarm_workers",
    "get_metrics_prewarm_backlog_cap",
    "get_metrics_prewarm_backpressure_wait_s",
    "get_metrics_prewarm_retry_attempts",
    "get_metrics_prewarm_drain_batch_budget_s",
    "get_metrics_prewarm_drain_batch_budget_max_s",
    "get_metrics_prewarm_drain_per_job_s",
    "get_metrics_prewarm_processing_updates_log_s",
    "_apply_sync_pool_cap",
  ):
    assert not hasattr(cfg, dead)


def test_sync_ingest_hot_days_floors_at_one(temp_ini, monkeypatch):
  """INI sync_ingest_hot_days=0 must floor to 1; explicit 1 is honored."""
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\nsync_ingest_hot_days = 0\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_hot_days() == 1

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "sync_ingest_hot_days = 0",
    "sync_ingest_hot_days = 1",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_ingest_hot_days() == 1


def test_absolute_concurrency_ini_overrides(temp_ini, monkeypatch):
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\n"
    "sync_ingest_pool_processes = 3\n"
    "metrics_pool_processes = 5\n"
    "listend_db_ingest_pool_processes = 11\n"
    "listend_db_ingest_backpressure = pause\n"
    "metrics_plot_prewarm_mode = inline\n",
  )
  content += "\n[PORTAL]\ngunicorn_workers = 9\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_pool_processes() == 3
  assert cfg.get_metrics_pool_processes() == 5
  assert cfg.get_gunicorn_workers() == 9
  assert cfg.get_listend_db_ingest_pool_processes() == 11
  assert cfg.get_listend_db_ingest_backpressure() == "pause"
  assert cfg.get_metrics_plot_prewarm_mode() == "inline"


def test_parse_queue_max_defaults_to_twice_parse_pool(temp_ini, monkeypatch):
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\nsync_ingest_pool_processes = 3\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_parse_queue_max() == 6

  with open(temp_ini) as f:
    content = f.read()
  with open(temp_ini, "w") as f:
    f.write(
      content.replace(
        "sync_ingest_pool_processes = 3\n",
        "sync_ingest_pool_processes = 3\nsync_ingest_parse_queue_max = 5\n",
      )
    )
  importlib.reload(cfg)
  assert cfg.get_sync_ingest_parse_queue_max() == 5


def test_listend_db_ingest_backpressure_unknown_falls_back_to_drop(
  temp_ini, monkeypatch
):
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\nlistend_db_ingest_backpressure = no_such_mode\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_listend_db_ingest_backpressure() == "drop"


def test_listend_db_ingest_queue_max_gb_raw_reads_ini_unclamped(
  temp_ini, monkeypatch
):
  """The raw reader returns INI 12; the 8 GiB cap is the budget helper's."""
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "[PIPELINE]\n",
    "[PIPELINE]\nlistend_db_ingest_queue_max_gb = 12\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg._listend_db_ingest_queue_max_gb_raw() == 12.0


def test_get_listend_amqp_consumer_count_default_8(temp_ini, monkeypatch):
  """Registry default 16; floor 1; no upper clamp (24 and 99 stay)."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.INI_OPTION_DEFAULTS["listend_amqp_consumer_count"] == "16"
  assert cfg.get_listend_amqp_consumer_count() == 16
  assert cfg.INI_OPTION_DEFAULTS["listend_amqp_prefetch"] == "32"
  assert cfg.get_listend_amqp_prefetch() == 32
  assert cfg.INI_OPTION_DEFAULTS["listend_db_ingest_enabled"] == "yes"
  assert cfg.get_listend_db_ingest_enabled() is True

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "[PIPELINE]\n",
    "[PIPELINE]\nlistend_amqp_consumer_count = 0\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_listend_amqp_consumer_count() == 1

  content = content.replace(
    "listend_amqp_consumer_count = 0",
    "listend_amqp_consumer_count = 24",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_listend_amqp_consumer_count() == 24

  content = content.replace(
    "listend_amqp_consumer_count = 24",
    "listend_amqp_consumer_count = 99",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_listend_amqp_consumer_count() == 99


def test_archive_zstd_nice_ionice_keys_are_retired(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  for key in (
    "archive_zstd_nice",
    "archive_zstd_ionice_class",
    "archive_zstd_ionice_level",
  ):
    assert key not in cfg.INI_OPTION_DEFAULTS
    assert ("PIPELINE", key) not in cfg._INI_OPTION_REGISTRY_KEYS
    assert not hasattr(cfg, f"get_{key}")
  # Two seals at a time by default (2026-11-03); saturated shared volumes
  # set 1 so each tar's space comes back soonest (hpcperfstats01 2026-11-02).
  assert cfg.get_archive_seal_parallel_workers() == 2
  assert cfg.get_sync_pipeline_drop_page_cache() is True


def test_get_sync_pipeline_drop_page_cache_opt_out(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_pipeline_drop_page_cache() is True

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\nsync_pipeline_drop_page_cache = no",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_pipeline_drop_page_cache() is False


def test_archive_zstd_drop_page_cache_alias_is_not_read(temp_ini, monkeypatch):
  """The removed legacy key no longer turns the page-cache hints off."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\narchive_zstd_drop_page_cache = no",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_pipeline_drop_page_cache() is True
  assert "archive_zstd_drop_page_cache" not in cfg.INI_OPTION_DEFAULTS
  assert not hasattr(cfg, "get_archive_zstd_drop_page_cache")


def test_site_ini_with_removed_today_tar_grace_key_still_loads(
  temp_ini, monkeypatch
):
  """A site INI that still sets the removed grace-hours key loads; the line
  is ignored and the live keep getter reads the site value.
  """
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\n"
    "archive_keep_uncompressed_tar = yes\n"
    "archive_today_uncompressed_tar_grace_hours = 8",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_archive_keep_uncompressed_tar() is True
  assert cfg.get_archive_zstd_threads() == 4
  assert "archive_today_uncompressed_tar_grace_hours" not in (
    cfg.INI_OPTION_DEFAULTS
  )
  assert not hasattr(cfg, "get_archive_today_uncompressed_tar_grace_hours")


def test_site_ini_with_removed_dead_keys_still_loads(temp_ini, monkeypatch):
  """A site INI that still sets the removed cooperative-recycle, batch
  telemetry, listend peak-lookup and checkpoint-flush keys loads; the lines
  are ignored and live getters still read.
  """
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\n"
    "sync_ingest_recycle_worker_on_failure = no\n"
    "sync_ingest_worker_memory_telemetry = yes\n"
    "sync_ingest_worker_memory_telemetry_every_n_chunks = 4\n"
    "listend_db_ingest_proc_peak_lookup_chunk = 64\n"
    "sync_ingest_cooperative_recycle_rss_fraction = 0.9\n"
    "sync_ingest_rss_recheck_delay_ms = 5\n"
    "sync_ingest_pool_maxtasksperchild = 4\n"
    "sync_checkpoint_flush_batch_size = 42\n"
    "sync_timedb_mem_telemetry = yes",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_timedb_mem_telemetry() is True
  assert cfg.get_sync_timedb_tar_append_batch_size() == 256
  for key in (
    "sync_ingest_recycle_worker_on_failure",
    "sync_ingest_worker_memory_telemetry",
    "sync_ingest_worker_memory_telemetry_every_n_chunks",
    "listend_db_ingest_proc_peak_lookup_chunk",
    "sync_ingest_cooperative_recycle_rss_fraction",
    "sync_ingest_rss_recheck_delay_ms",
    "sync_ingest_pool_maxtasksperchild",
    "sync_checkpoint_flush_batch_size",
  ):
    assert key not in cfg.INI_OPTION_DEFAULTS, key
    assert not hasattr(cfg, f"get_{key}"), key


def test_get_archive_zstd_threads_default_and_override(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_archive_zstd_threads() == 4

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\narchive_zstd_threads = 12",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_archive_zstd_threads() == 12


def test_get_ingest_zstd_threads_default_and_override(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_ingest_zstd_threads() == 4
  assert not hasattr(cfg, "get_sync_ingest_imap_inflight_cap")

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\ningest_zstd_threads = 8",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_ingest_zstd_threads() == 8


def test_get_archive_zstd_level_clamps(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_archive_zstd_level() == 9

  with open(temp_ini) as f:
    base = f.read()
  for raw, expected in (("0", 1), ("99", 19), ("7", 7)):
    content = base.replace(
      "daily_archive_dir = /tmp",
      f"daily_archive_dir = /tmp\narchive_zstd_level = {raw}",
    )
    with open(temp_ini, "w") as f:
      f.write(content)
    importlib.reload(cfg)
    assert cfg.get_archive_zstd_level() == expected


def test_archive_compress_scripts_default_to_ini_zstd_level():
  """Operator seal/migrate scripts compress at the same level as the seal."""
  from pathlib import Path

  import hpcperfstats.dbload.lib.conf_parser as cfg

  root = Path(__file__).resolve().parents[2]
  level = cfg.INI_OPTION_DEFAULTS["archive_zstd_level"]
  assert level == "9"
  for script in (
    "scripts/seal_open_daily_tars_to_zst.sh",
    "scripts/migrate_daily_archive_gz_to_zst.sh",
  ):
    assert f"\nLEVEL={level}\n" in (root / script).read_text(), script
  # Level 9 writes ~11% of the tar on hpcperfstats01 data (x9.1); the seal
  # script's space reservation must cover that, not level 19's ~5%.
  seal = (root / "scripts/seal_open_daily_tars_to_zst.sh").read_text()
  assert "\nRESERVE_PCT=15\n" in seal


def test_archive_compress_scripts_default_to_ini_zstd_threads():
  """Operator seal/migrate scripts compress with the seal's -T default (4)."""
  from pathlib import Path

  import hpcperfstats.dbload.lib.conf_parser as cfg

  root = Path(__file__).resolve().parents[2]
  threads = cfg.INI_OPTION_DEFAULTS["archive_zstd_threads"]
  assert threads == "4"
  for script in (
    "scripts/seal_open_daily_tars_to_zst.sh",
    "scripts/migrate_daily_archive_gz_to_zst.sh",
  ):
    text = (root / script).read_text()
    assert f"\nTHREADS={threads}\n" in text, script
    assert "-T0" not in text, script
    assert '-T"$THREADS"' in text, script


def test_get_archive_zstd_threads_override(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_archive_zstd_threads() == 4

  with open(temp_ini) as f:
    base = f.read()
  content = base.replace(
    "daily_archive_dir = /tmp",
    "daily_archive_dir = /tmp\narchive_zstd_threads = 0",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_archive_zstd_threads() == 0


def test_get_effective_cores_caps_by_host(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  monkeypatch.setattr(cfg.os, "cpu_count", lambda: 2)
  assert cfg.get_effective_cores() == 2


def test_get_effective_cores_caps_by_ini(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  monkeypatch.setattr(cfg.os, "cpu_count", lambda: 64)
  assert cfg.get_effective_cores() == 4


def test_total_cores_defaults_to_40_when_missing(monkeypatch, tmp_path):
  ini = tmp_path / "no-total.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\n"
    "server = test\n"
    "data_dir = /tmp\n"
    "staff_email_domain = local\n"
    "timezone = UTC\n"
    "debug = no\n"
    "[PORTAL]\n"
    "dbname = test\n"
    "username = u\n"
    "password = p\n"
    "port = 5432\n"
    "host = localhost\n"
    "archive_dir = /tmp\n"
    "acct_path = /tmp\n"
    "daily_archive_dir = /tmp\n"
    "engine_name = django.db.backends.postgresql\n"
    "[RMQ]\n"
    "rmq_server = localhost\n"
    "rmq_queue = test\n"
    "[XALT]\n"
    "xalt_engine = django.db.backends.sqlite3\n"
    "xalt_name = xalt\n"
    "xalt_user = u\n"
    "xalt_password = p\n"
    "xalt_host = localhost\n"
    "[OAUTH2]\n"
    "client_id = id\n"
    "client_key = key\n"
    "authorize_url = http://localhost\n"
    "oauth_base_url = http://localhost\n"
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_total_cores() == "40"
  monkeypatch.setattr(cfg.os, "cpu_count", lambda: 4)
  assert cfg.get_effective_cores() == 4


def test_get_valkey_location_default(temp_ini, monkeypatch):
  """get_valkey_location returns default when CACHE section missing."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_valkey_location() == "unix:///run/valkey/valkey.sock?db=1"


def test_get_valkey_location_from_config(temp_ini, monkeypatch):
  """get_valkey_location returns value from [CACHE] when set."""
  with open(temp_ini) as f:
    content = f.read()
  content += "\n[CACHE]\nvalkey_location = valkey://192.168.1.1:6379/2\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_valkey_location() == "valkey://192.168.1.1:6379/2"


def test_get_secret_key_missing(temp_ini, monkeypatch):
  """get_secret_key returns None when DEFAULT.secret_key is not set."""
  with open(temp_ini) as f:
    content = f.read()
  content = "\n".join(
    line
    for line in content.splitlines()
    if not line.strip().startswith("secret_key")
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_secret_key() is None


def test_get_secret_key_from_config(temp_ini, monkeypatch):
  """get_secret_key returns value from DEFAULT.secret_key when set."""
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "secret_key = test-secret-key-do-not-use-in-production",
    "secret_key = my-secret-key-value",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_secret_key() == "my-secret-key-value"


def test_get_local_timezone(temp_ini, monkeypatch):
  """get_local_timezone returns ZoneInfo for DEFAULT.timezone."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  from zoneinfo import ZoneInfo

  tz = cfg.get_local_timezone()
  assert tz == ZoneInfo("UTC")


def test_missing_debug_defaults_to_false(monkeypatch, tmp_path):
  ini = tmp_path / "missing-debug.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\n"
    "server = test\n"
    "data_dir = /tmp\n"
    "staff_email_domain = local\n"
    "timezone = UTC\n"
    "total_cores = 4\n"
    "[PORTAL]\n"
    "dbname = test\n"
    "username = u\n"
    "password = p\n"
    "port = 5432\n"
    "host = localhost\n"
    "archive_dir = /tmp\n"
    "acct_path = /tmp\n"
    "daily_archive_dir = /tmp\n"
    "engine_name = django.db.backends.postgresql\n"
    "[RMQ]\n"
    "rmq_server = localhost\n"
    "rmq_queue = test\n"
    "[XALT]\n"
    "xalt_engine = django.db.backends.sqlite3\n"
    "xalt_name = xalt\n"
    "xalt_user = u\n"
    "xalt_password = p\n"
    "xalt_host = localhost\n"
    "[OAUTH2]\n"
    "client_id = id\n"
    "client_key = key\n"
    "authorize_url = http://localhost\n"
    "oauth_base_url = http://localhost\n"
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)

  assert cfg.get_debug() is False


def test_fallback_to_cwd_hpcperfstats_ini(monkeypatch, tmp_path):
  """When env is unset, conf_parser loads ./hpcperfstats.ini."""
  ini = tmp_path / "hpcperfstats.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\n"
    "server = test\n"
    "host_name_ext = local\n"
    "data_dir = /tmp\n"
    "staff_email_domain = local\n"
    "timezone = UTC\n"
    "total_cores = 4\n"
    "dbname = test\n"
    "username = u\n"
    "password = p\n"
    "port = 5432\n"
    "host = localhost\n"
    "[PIPELINE]\n"
    "archive_dir = /tmp\n"
    "acct_path = /tmp\n"
    "daily_archive_dir = /tmp\n"
    "engine_name = django.db.backends.postgresql\n"
    "[RMQ]\n"
    "rmq_server = localhost\n"
    "rmq_queue = test\n"
    "[XALT]\n"
    "xalt_engine = django.db.backends.sqlite3\n"
    "xalt_name = xalt\n"
    "xalt_user = u\n"
    "xalt_password = p\n"
    "xalt_host = localhost\n"
    "[OAUTH2]\n"
    "client_id = id\n"
    "client_key = key\n"
    "authorize_url = http://localhost\n"
    "oauth_base_url = http://localhost\n"
  )
  monkeypatch.delenv("HPCPERFSTATS_INI", raising=False)
  monkeypatch.chdir(tmp_path)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)

  assert cfg.get_rmq_server() == "localhost"
  assert cfg.get_db_name() == "test"


def test_missing_config_file_raises_helpful_error(monkeypatch, tmp_path):
  """Raise FileNotFoundError when explicit env path does not exist."""
  missing_ini = tmp_path / "does-not-exist.ini"
  monkeypatch.setenv("HPCPERFSTATS_INI", str(missing_ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)

  with pytest.raises(FileNotFoundError, match="Unable to locate HPCPerfStats"):
    cfg.get_db_name()


def test_parallel_db_prefetch_and_api_defaults(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_parallel_db_prefetch_max() == 4
  assert cfg.get_api_small_executor_max_workers() == 4


def test_api_small_executor_override(temp_ini, monkeypatch):
  with open(temp_ini) as f:
    content = f.read()
  content += "\n[PORTAL]\napi_small_executor_max_workers = 3\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_api_small_executor_max_workers() == 3
  assert cfg.get_parallel_db_prefetch_max() == 4


def test_db_conn_max_age_default(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_db_conn_max_age() == 90
  monkeypatch.setenv("DJANGO_CONN_MAX_AGE", "30")
  importlib.reload(cfg)
  assert cfg.get_db_conn_max_age() == 30


def test_build_postgres_options_statement_timeout(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  opts = cfg.build_postgres_connection_options()
  assert "options" in opts
  assert "statement_timeout=120000" in opts["options"]
  assert "idle_in_transaction_session_timeout=300000" in opts["options"]


def test_build_postgres_options_disabled_by_env(monkeypatch, temp_ini):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  monkeypatch.setenv("DJANGO_DB_STATEMENT_TIMEOUT_MS", "0")
  monkeypatch.setenv("DJANGO_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "0")
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  opts = cfg.build_postgres_connection_options()
  assert "options" not in opts
  assert opts.get("application_name")


def test_build_postgres_options_always_set_application_name(
  temp_ini,
  monkeypatch,
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  opts = cfg.build_postgres_connection_options()
  name = opts.get("application_name")
  assert isinstance(name, str) and name
  assert "\n" not in name
  assert len(name) <= 63


def test_sync_archive_pool_processes_ini_knob_default_and_override(
  temp_ini, monkeypatch
):
  """Archive slots come only from sync_archive_pool_processes (default 4)."""
  monkeypatch.delenv("SYNC_ARCHIVE_POOL_PROCESS_CAP", raising=False)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  monkeypatch.setattr(cfg.os, "cpu_count", lambda: 64)
  assert cfg.get_sync_archive_pool_processes() == 4
  assert not hasattr(cfg, "get_sync_archive_pool_process_cap")
  with open(temp_ini) as f:
    content = f.read()
  if "sync_archive_pool_processes" not in content:
    content = content.replace(
      "total_cores = 4",
      "total_cores = 4\nsync_archive_pool_processes = 5",
    )
  else:
    content = content.replace(
      "sync_archive_pool_processes = 4",
      "sync_archive_pool_processes = 5",
    )
    if "sync_archive_pool_processes = 5" not in content:
      content = content.replace(
        "sync_archive_pool_processes = 2",
        "sync_archive_pool_processes = 5",
      )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_archive_pool_processes() == 5


def test_get_metrics_readiness_window_coverage_defaults(temp_ini, monkeypatch):
  """Default coverage gate: require=yes, margins=600s."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_metrics_readiness_require_window_coverage() is True
  assert cfg.get_metrics_readiness_start_margin_seconds() == 600.0
  assert cfg.get_metrics_readiness_end_margin_seconds() == 600.0
  assert cfg.get_metrics_readiness_host_wait_seconds() == 21600.0
  assert cfg.get_metrics_scheduler_pass_interval_s() == 60.0
  assert cfg.get_metrics_public_ef_interval_s() == 3600.0


def test_get_metrics_readiness_host_wait_seconds_ini_override(
  temp_ini, monkeypatch
):
  """C1: the per-host wait is an INI tunable; invalid values use 21600."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  with open(temp_ini) as f:
    content = f.read()
  with open(temp_ini, "w") as f:
    f.write(
      content.replace(
        "total_cores = 4",
        "total_cores = 4\nmetrics_readiness_host_wait_seconds = 3600",
      )
    )
  importlib.reload(cfg)
  assert cfg.get_metrics_readiness_host_wait_seconds() == 3600.0
  with open(temp_ini, "w") as f:
    f.write(
      content.replace(
        "total_cores = 4",
        "total_cores = 4\nmetrics_readiness_host_wait_seconds = soon",
      )
    )
  importlib.reload(cfg)
  assert cfg.get_metrics_readiness_host_wait_seconds() == 21600.0


def test_get_metrics_readiness_window_coverage_ini_override(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_metrics_readiness_require_window_coverage() is True
  assert cfg.get_metrics_readiness_start_margin_seconds() == 600.0
  assert cfg.get_metrics_readiness_end_margin_seconds() == 600.0

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\n"
    "metrics_readiness_require_window_coverage = no\n"
    "metrics_readiness_start_margin_seconds = 120\n"
    "metrics_readiness_end_margin_seconds = 90",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_metrics_readiness_require_window_coverage() is False
  assert cfg.get_metrics_readiness_start_margin_seconds() == 120.0
  assert cfg.get_metrics_readiness_end_margin_seconds() == 90.0


def test_get_metrics_per_jid_phase_diagnostics_enabled_env(monkeypatch):
  import hpcperfstats.dbload.lib.conf_parser as cfg

  monkeypatch.delenv("HPCPERFSTATS_METRICS_PER_JID_PHASE_LOG", raising=False)
  assert cfg.get_metrics_per_jid_phase_diagnostics_enabled() is False
  monkeypatch.setenv("HPCPERFSTATS_METRICS_PER_JID_PHASE_LOG", "true")
  assert cfg.get_metrics_per_jid_phase_diagnostics_enabled() is True


def test_metrics_scheduler_tunables_without_prewarm_pool_keys(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_metrics_scheduler_mode() == "global_priority"
  assert cfg.get_metrics_scheduler_ready_queue_target() == 100
  assert cfg.get_metrics_idle_slot_supplement_enabled() is True
  assert cfg.get_metrics_supplement_sample_soft_max() == 10000
  assert cfg.get_metrics_supplement_sample_hard_max() == 80000
  assert cfg.get_metrics_plot_prewarm_mode() == "pipeline_required"
  assert cfg.get_metrics_run_poll_timeout_s() == 5.0
  assert cfg.get_metrics_run_stall_timeout_s() == 900.0
  assert cfg.get_metrics_worker_statement_timeout_ms() == 120000
  assert cfg.get_metrics_copy_statement_timeout_ms() == 600000
  assert cfg.get_metrics_gc_threshold() == 0
  assert cfg.get_metrics_persist_statement_timeout_ms() == 120000
  assert cfg.get_metrics_persist_lock_timeout_ms() == 10000
  assert cfg.get_metrics_proxy_reject_jid_batch_size() == 48
  assert cfg.get_metrics_compute_batch_max_window_s() == 0.0
  assert cfg.get_metrics_compute_batch_max_single_job_s() == 0.0
  assert cfg.get_metrics_compute_batch_unknown_runtime_s() == 172800.0
  assert cfg.get_metrics_compute_watchdog_s() == 120.0
  assert cfg.get_metrics_compute_total_watchdog_s() == 0.0
  assert cfg.get_metrics_deferred_not_ready_retry_s() == 10.0
  assert cfg.get_metrics_deferred_not_ready_max_retries() == 30
  assert cfg.get_metrics_deferred_not_ready_max_age_s() == 900.0
  assert cfg.get_metrics_deferred_not_ready_quarantine_s() == 300.0
  assert cfg.get_metrics_readiness_require_window_coverage() is True
  assert cfg.get_metrics_readiness_start_margin_seconds() == 600.0
  assert cfg.get_metrics_readiness_end_margin_seconds() == 600.0

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\n"
    "metrics_scheduler_mode = strict_date\n"
    "metrics_scheduler_ready_queue_target = 111\n"
    "metrics_plot_prewarm_mode = inline\n"
    "metrics_run_poll_timeout_s = 1.5\n"
    "metrics_run_stall_timeout_s = 120\n"
    "metrics_worker_statement_timeout_ms = 300000\n"
    "metrics_copy_statement_timeout_ms = 0\n"
    "metrics_gc_threshold = 150000\n"
    "metrics_persist_statement_timeout_ms = 45000\n"
    "metrics_persist_lock_timeout_ms = 7000\n"
    "metrics_proxy_reject_jid_batch_size = 32",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_metrics_scheduler_mode() == "strict_date"
  assert cfg.get_metrics_scheduler_ready_queue_target() == 111
  assert cfg.get_metrics_plot_prewarm_mode() == "inline"
  assert cfg.get_metrics_run_poll_timeout_s() == 1.5
  assert cfg.get_metrics_run_stall_timeout_s() == 120.0
  assert cfg.get_metrics_worker_statement_timeout_ms() == 300000
  assert cfg.get_metrics_copy_statement_timeout_ms() == 0
  assert cfg.get_metrics_gc_threshold() == 150000
  assert cfg.get_metrics_persist_statement_timeout_ms() == 45000
  assert cfg.get_metrics_persist_lock_timeout_ms() == 7000
  assert cfg.get_metrics_proxy_reject_jid_batch_size() == 32
  monkeypatch.setenv("HPCPERFSTATS_METRICS_SCHEDULER_MODE", "strict_date")
  monkeypatch.setenv(
    "HPCPERFSTATS_METRICS_PLOT_PREWARM_MODE", "pipeline_required"
  )
  monkeypatch.setenv("HPCPERFSTATS_METRICS_RUN_POLL_TIMEOUT_S", "2.5")
  monkeypatch.setenv("HPCPERFSTATS_METRICS_RUN_STALL_TIMEOUT_S", "45")
  monkeypatch.setenv(
    "HPCPERFSTATS_METRICS_WORKER_STATEMENT_TIMEOUT_MS", "90000"
  )
  monkeypatch.setenv(
    "HPCPERFSTATS_METRICS_PERSIST_STATEMENT_TIMEOUT_MS", "9000"
  )
  monkeypatch.setenv("HPCPERFSTATS_METRICS_PERSIST_LOCK_TIMEOUT_MS", "3000")
  monkeypatch.setenv("HPCPERFSTATS_METRICS_COMPUTE_WATCHDOG_S", "90")
  monkeypatch.setenv("HPCPERFSTATS_METRICS_COMPUTE_TOTAL_WATCHDOG_S", "600")
  monkeypatch.setenv("HPCPERFSTATS_METRICS_DEFERRED_NOT_READY_RETRY_S", "15")
  assert cfg.get_metrics_scheduler_mode() == "strict_date"
  assert cfg.get_metrics_plot_prewarm_mode() == "pipeline_required"
  assert cfg.get_metrics_run_poll_timeout_s() == 2.5
  assert cfg.get_metrics_run_stall_timeout_s() == 45.0
  assert cfg.get_metrics_worker_statement_timeout_ms() == 90000
  assert cfg.get_metrics_persist_statement_timeout_ms() == 9000
  assert cfg.get_metrics_persist_lock_timeout_ms() == 3000
  assert cfg.get_metrics_compute_watchdog_s() == 90.0
  assert cfg.get_metrics_compute_total_watchdog_s() == 600.0
  assert cfg.get_metrics_deferred_not_ready_retry_s() == 15.0


def test_large_job_numeric_env_invalid_falls_back_to_defaults(
  temp_ini, monkeypatch
):
  """Non-numeric large-job env (e.g. mistaken hostname export) must not raise."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  bogus = "c636-041.vista.tacc.utexas.edu"
  monkeypatch.setenv("HPCPERFSTATS_LARGE_JOB_HOST_DATA_ROWS", bogus)
  monkeypatch.setenv("HPCPERFSTATS_LARGE_JOB_TIME_BUCKETS", bogus)
  monkeypatch.setenv("HPCPERFSTATS_LARGE_JOB_WINDOW_ROW_COUNT_CACHE_TTL", bogus)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_large_job_host_data_row_threshold() == 1_500_000
  assert cfg.get_large_job_time_buckets() == 2048
  assert cfg.get_large_job_window_row_count_cache_ttl() == 300


def test_plot_aggregate_chunk_budget_defaults_and_env(temp_ini, monkeypatch):
  """Plot aggregate time-slice and hostxtime budget (design 5000x48x60)."""
  monkeypatch.delenv(
    "HPCPERFSTATS_METRICS_PLOT_AGGREGATE_TIME_SLICE_S", raising=False
  )
  monkeypatch.delenv(
    "HPCPERFSTATS_PLOT_AGGREGATE_MAX_HOST_TIME_POINTS", raising=False
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_metrics_plot_aggregate_time_slice_s() == 3600
  assert cfg.get_plot_aggregate_max_host_time_points() == 1_000_000
  monkeypatch.setenv("HPCPERFSTATS_METRICS_PLOT_AGGREGATE_TIME_SLICE_S", "1800")
  monkeypatch.setenv(
    "HPCPERFSTATS_PLOT_AGGREGATE_MAX_HOST_TIME_POINTS", "500000"
  )
  assert cfg.get_metrics_plot_aggregate_time_slice_s() == 1800
  assert cfg.get_plot_aggregate_max_host_time_points() == 500000


def test_sync_pipeline_tunable_defaults_and_overrides(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_queue_max_size() == 50000
  assert cfg.get_sync_ingest_rescan_mtime_days() == 1
  assert cfg.get_sync_archive_retry_max_attempts() == 5
  assert cfg.get_sync_timedb_tar_append_batch_size() == 256
  assert cfg.get_sync_ingest_write_pool_processes() == 32
  assert cfg.get_sync_ingest_parse_queue_max() == 128
  assert cfg.get_sync_ingest_parse_flush_max_mib() == 512
  assert not hasattr(cfg, "get_sync_bulk_create_batch_size")
  assert cfg.get_sync_pool_poll_timeout_s() == 5.0
  assert cfg.get_sync_pool_worker_recycle_grace_seconds() == 60.0
  assert cfg.get_sync_pool_stall_defer_log_interval_s() == 60.0
  assert cfg.get_sync_ingest_stall_idle_s() == 1800.0
  assert cfg.get_sync_ingest_per_file_timeout_max_s() == 86400.0
  assert cfg.get_sync_archive_members_cache_enabled() is True
  assert cfg.get_sync_archive_members_cache_max_entries() == 64
  assert cfg.get_sync_archive_members_populate_max_seconds() == 0
  assert cfg.get_sync_archive_members_fnctl_read_lock_timeout_seconds() == 180
  assert cfg.get_sync_archive_members_wait_poll_seconds() == 0.25

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\n"
    "sync_ingest_queue_max_size = 111\n"
    "sync_ingest_rescan_mtime_days = 3\n"
    "sync_archive_retry_max_attempts = 7\n"
    "sync_timedb_tar_append_batch_size = 2048\n"
    "sync_pool_stall_abort_after_timeouts = 90\n"
    "sync_pool_poll_timeout_s = 2.5\n"
    "sync_pool_stall_defer_log_interval_s = 30\n"
    "sync_ingest_per_file_timeout_s = 900\n"
    "sync_ingest_per_file_timeout_max_s = 7200\n"
    "sync_ingest_per_file_timeout_s_per_mib = 1.0\n"
    "sync_archive_members_cache_enabled = no\n"
    "sync_archive_members_cache_max_entries = 32\n"
    "sync_archive_members_populate_max_seconds = 1800\n"
    "sync_archive_members_fnctl_read_lock_timeout_seconds = 300\n"
    "sync_archive_members_wait_poll_seconds = 0.5",
  )
  with open(temp_ini, "w") as f:
    f.write(content)

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_queue_max_size() == 111
  assert cfg.get_sync_ingest_rescan_mtime_days() == 3
  assert cfg.get_sync_archive_retry_max_attempts() == 7
  assert cfg.get_sync_timedb_tar_append_batch_size() == 2048
  assert cfg.get_sync_pool_poll_timeout_s() == 2.5
  assert cfg.get_sync_pool_stall_defer_log_interval_s() == 30.0
  assert cfg.get_sync_ingest_per_file_timeout_max_s() == 7200.0
  assert cfg.get_sync_archive_members_cache_enabled() is False
  assert cfg.get_sync_archive_members_cache_max_entries() == 32
  assert cfg.get_sync_archive_members_populate_max_seconds() == 1800
  assert cfg.get_sync_archive_members_fnctl_read_lock_timeout_seconds() == 300
  assert cfg.get_sync_archive_members_wait_poll_seconds() == 0.5
  monkeypatch.setenv("HPCPERFSTATS_SYNC_INGEST_STALL_IDLE_S", "45")
  assert cfg.get_sync_ingest_stall_idle_s() == 45.0


def test_sync_ingest_rescan_mtime_days_clamp(temp_ini, monkeypatch):
  """rescan mtime_days remains INI-backed with minimum 1."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_ingest_rescan_mtime_days() == 1

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\nsync_ingest_rescan_mtime_days = 0\n",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_ingest_rescan_mtime_days() == 1


def test_sync_host_itimes_cache_max_timestamps_per_entry(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_host_itimes_cache_max_timestamps_per_entry() == 100000

  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "total_cores = 4",
    "total_cores = 4\nsync_host_itimes_cache_max_timestamps_per_entry = 50000",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  importlib.reload(cfg)
  assert cfg.get_sync_host_itimes_cache_max_timestamps_per_entry() == 50000


def test_sync_phase2_feature_flags(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  monkeypatch.setattr(cfg.os, "cpu_count", lambda: 16)
  assert cfg.get_sync_process_tree_rss_limit_cgroup_pct() == 40
  assert cfg.get_sync_process_tree_rss_exit_cgroup_pct() == 0


def test_get_syslog_allow_from_ipv4_networks_empty_default(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_syslog_allow_from_ipv4_networks() == []


def test_get_syslog_allow_from_ipv4_networks_parses_csv(temp_ini, monkeypatch):
  with open(temp_ini) as f:
    content = f.read()
  content += (
    "\n[SYSLOG]\n"
    "allow_from = 10.0.0.0/8, 192.168.1.2/32\n"
    "listen_tcp = no\n"
    "listen_udp = yes\n"
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_syslog_allow_from_ipv4_networks() == [
    "10.0.0.0/8",
    "192.168.1.2/32",
  ]
  assert cfg.get_syslog_listen_tcp() is False
  assert cfg.get_syslog_listen_udp() is True


def test_get_syslog_allow_from_ipv4_networks_rejects_invalid(
  temp_ini, monkeypatch
):
  with open(temp_ini) as f:
    content = f.read()
  content += "\n[SYSLOG]\nallow_from = not-a-network\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  with pytest.raises(ValueError, match="allow_from"):
    cfg.get_syslog_allow_from_ipv4_networks()


def test_render_syslog_ng_generated_text_allowlist(temp_ini, monkeypatch):
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace("data_dir = /tmp", "data_dir = /tmp/syslog-data")
  content += "\n[SYSLOG]\nallow_from = 10.0.0.0/8\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg
  import hpcperfstats.render_syslog_ng_generated as rsg

  importlib.reload(cfg)
  importlib.reload(rsg)
  text = rsg.render_syslog_ng_generated_text()
  assert "netmask(10.0.0.0/8)" in text
  assert "source s_net" in text
  assert "filter f_hps_syslog_allow_net" in text


def test_format_cors_allowed_origins_csv_from_ini_production(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.format_cors_allowed_origins_csv_from_ini() == "https://test"


def test_format_cors_allowed_origins_csv_empty_when_debug(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  with open(temp_ini) as f:
    content = f.read().replace("debug = no", "debug = yes")
  with open(temp_ini, "w") as f:
    f.write(content)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.format_cors_allowed_origins_csv_from_ini() == ""


def test_format_cors_allowed_origins_multiple_hosts(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  with open(temp_ini) as f:
    content = f.read().replace(
      "server = test\n", "server = a.example, b.example\n"
    )
  with open(temp_ini, "w") as f:
    f.write(content)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.format_cors_allowed_origins_csv_from_ini() == (
    "https://a.example,https://b.example"
  )


def test_format_cors_allowed_origins_respects_scheme_ini(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  with open(temp_ini) as f:
    content = f.read().replace("server = test\n", "server = legacy.example\n")
  content += "\n[PORTAL]\ncors_origin_scheme = http\n"
  with open(temp_ini, "w") as f:
    f.write(content)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_cors_origin_scheme() == "http"
  assert (
    cfg.format_cors_allowed_origins_csv_from_ini() == "http://legacy.example"
  )


def test_format_cors_allowed_origins_preserves_full_url_token(
  temp_ini, monkeypatch
):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  with open(temp_ini) as f:
    content = f.read().replace(
      "server = test\n",
      "server = https://already.example\n",
    )
  with open(temp_ini, "w") as f:
    f.write(content)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert (
    cfg.format_cors_allowed_origins_csv_from_ini() == "https://already.example"
  )


def test_db_keys_only_under_portal_are_not_read(tmp_path, monkeypatch):
  """The [PORTAL] fallback for [DEFAULT] PostgreSQL keys is gone."""
  ini = tmp_path / "legacy-portal-db.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\nserver = test\ndata_dir = /tmp\n"
    "staff_email_domain = local\ntimezone = UTC\ndebug = no\n"
    "host_name_ext = local\nrestricted_queue_keywords =\n"
    "total_cores = 4\n"
    "[PORTAL]\n"
    "dbname = legacydb\nusername = u\npassword = p\nport = 5432\n"
    "host = legacy-host\nengine_name = django.db.backends.postgresql\n"
    "[PIPELINE]\narchive_dir = /tmp\nacct_path = /tmp\ndaily_archive_dir = /tmp\n"
    "[RMQ]\nrmq_server = localhost\nrmq_queue = test\n"
    "[XALT]\nxalt_engine = django.db.backends.sqlite3\nxalt_name = xalt\n"
    "xalt_user = u\nxalt_password = p\nxalt_host = localhost\n"
    "[OAUTH2]\nclient_id = id\nclient_key = key\n"
    "authorize_url = http://localhost\noauth_base_url = http://localhost\n",
    encoding="utf-8",
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_db_name() == cfg.INI_OPTION_DEFAULTS["dbname"]
  assert cfg.get_host() == cfg.INI_OPTION_DEFAULTS["host"]


def test_default_section_value_inherits_into_pipeline(tmp_path, monkeypatch):
  """configparser [DEFAULT] inheritance still reaches an existing [PIPELINE]."""
  ini = tmp_path / "legacy-default-pipeline.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\nserver = test\ndata_dir = /tmp\n"
    "staff_email_domain = local\ntimezone = UTC\ndebug = no\n"
    "host_name_ext = local\nrestricted_queue_keywords =\n"
    "total_cores = 4\n"
    "sync_archive_require_db_ingest = no\n"
    "engine_name = django.db.backends.postgresql\n"
    "dbname = test\nusername = u\npassword = p\nport = 5432\nhost = localhost\n"
    "[PIPELINE]\narchive_dir = /tmp\nacct_path = /tmp\ndaily_archive_dir = /tmp\n"
    "[RMQ]\nrmq_server = localhost\nrmq_queue = test\n"
    "[XALT]\nxalt_engine = django.db.backends.sqlite3\nxalt_name = xalt\n"
    "xalt_user = u\nxalt_password = p\nxalt_host = localhost\n"
    "[OAUTH2]\nclient_id = id\nclient_key = key\n"
    "authorize_url = http://localhost\noauth_base_url = http://localhost\n",
    encoding="utf-8",
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_archive_require_db_ingest() is False


def test_default_section_pipeline_key_without_pipeline_section_is_not_read(
  tmp_path, monkeypatch
):
  """With no [PIPELINE] section a [DEFAULT] pipeline key reads as default."""
  ini = tmp_path / "no-pipeline-section.ini"
  ini.write_text(
    "[DEFAULT]\nmachine = test\nsync_archive_require_db_ingest = no\n",
    encoding="utf-8",
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_archive_require_db_ingest() is True


def test_process_tree_rss_absolute_mb_getters_removed(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert not hasattr(cfg, "get_sync_process_tree_rss_limit_mb")
  assert not hasattr(cfg, "get_sync_process_tree_rss_exit_mb")
  assert not hasattr(cfg, "get_sync_cgroup_admit_max_file_cache_mib")
  assert cfg.get_sync_process_tree_rss_limit_cgroup_pct() == 40
  assert cfg.get_sync_process_tree_rss_exit_cgroup_pct() == 0
  assert cfg.get_sync_cgroup_admit_max_file_cache_cgroup_pct() == 60


def test_sync_archive_db_ingest_gate_mode_removed(temp_ini, monkeypatch):
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert not hasattr(cfg, "get_sync_archive_db_ingest_gate_mode")
  assert not hasattr(cfg, "sync_archive_db_ingest_gate_uses_sample_mode")
  assert not hasattr(cfg, "get_sync_archive_db_ingest_gate_sample_stride")
  assert cfg.get_sync_archive_require_db_ingest() is True


def test_archive_janitor_and_dispatch_defaults(temp_ini, monkeypatch):
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  # Thrown B janitor keys: hard-coded stubs; NEW day_close keys remain live.
  assert cfg.get_sync_day_close_raw_paths_per_batch() == 1000
  assert cfg.get_sync_day_close_max_inflight() == 8
  assert cfg.get_sync_day_close_raw_removal_max_deletes_per_pass() == 0
  assert cfg.get_archive_keep_uncompressed_tar() is False
  assert not hasattr(cfg, "get_archive_janitor_days_per_tick")
  assert not hasattr(cfg, "get_archive_janitor_raw_paths_per_tick")
  assert not hasattr(cfg, "get_archive_janitor_budget_seconds")
  assert not hasattr(cfg, "get_sync_ingest_current_proximity_days")
  assert not hasattr(cfg, "get_sync_archive_maint_hints")
  assert not hasattr(cfg, "get_sync_startup_snapshot_wait_seconds")
  assert not hasattr(cfg, "get_sync_startup_day_close_max_inflight")
  assert not hasattr(cfg, "get_archive_seal_idle_seconds")
  assert not hasattr(cfg, "get_archive_maintenance_max_defer_seconds")
  assert not hasattr(cfg, "get_sync_day_close_raw_removal_wait_seconds")
  assert not hasattr(cfg, "get_sync_cold_path_max_concurrent_seals")
  assert not hasattr(cfg, "get_sync_dispatch_step_size")
  assert not hasattr(cfg, "get_metrics_scheduler_compute_threads")
  assert not hasattr(cfg, "get_db_connection_string")
  assert not hasattr(cfg, "get_machine_name")
  assert cfg.get_sync_ingest_pool_processes() == 64
  assert not hasattr(cfg, "get_sync_archive_pool_process_cap")


def test_day_close_max_inflight_default_8(temp_ini, monkeypatch):
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_sync_day_close_max_inflight() == 8


@pytest.mark.parametrize("raw", ["global_fifo", "bogus"])
def test_metrics_scheduler_mode_unknown_value_reads_as_global_priority(
  temp_ini, monkeypatch, raw
):
  """global_fifo is retired; it and any other value read as the default."""
  monkeypatch.delenv("HPCPERFSTATS_METRICS_SCHEDULER_MODE", raising=False)
  with open(temp_ini) as f:
    content = f.read()
  content = content.replace(
    "daily_archive_dir = /tmp",
    f"daily_archive_dir = /tmp\nmetrics_scheduler_mode = {raw}",
  )
  with open(temp_ini, "w") as f:
    f.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_metrics_scheduler_mode() == "global_priority"
  monkeypatch.setenv("HPCPERFSTATS_METRICS_SCHEDULER_MODE", "global_fifo")
  assert cfg.get_metrics_scheduler_mode() == "global_priority"


def test_unread_ini_keys_and_dead_helpers_are_removed():
  """Keys with no reader are gone from the registry, defaults and getters."""
  import hpcperfstats.dbload.lib.conf_parser as cfg

  removed_keys = (
    "metrics_scheduler_prefetch_chunks",
    "sync_codon_context_pool_fraction",
    "sync_archive_queue_max_size",
    "sync_archive_retry_backoff_base_seconds",
    "sync_archive_retry_backoff_max_seconds",
    "sync_supervisor_rss_limit_mb",
    "sync_enable_ingest_first_durability_mode",
    "sync_day_close_manifest_stale_seconds",
    "sync_archive_worker_stall_seconds",
    "archive_today_uncompressed_tar_grace_hours",
    "sync_ingest_recycle_worker_on_failure",
    "sync_ingest_worker_memory_telemetry",
    "sync_ingest_worker_memory_telemetry_every_n_chunks",
    "listend_db_ingest_proc_peak_lookup_chunk",
    "sync_ingest_cooperative_recycle_rss_fraction",
    "sync_ingest_rss_recheck_delay_ms",
    "sync_ingest_pool_maxtasksperchild",
    "sync_checkpoint_flush_batch_size",
  )
  registry_opts = {opt for _sec, opt, _default in cfg.INI_OPTION_REGISTRY}
  for key in removed_keys:
    assert key not in registry_opts, key
    assert key not in cfg.INI_OPTION_DEFAULTS, key
    assert not hasattr(cfg, f"get_{key}"), key
  for name in (
    "collect_sync_timedb_non_default_settings",
    "format_sync_timedb_non_default_settings_line",
    "ini_option_registry_pairs",
    "ini_option_registry_set",
    "get_listend_db_ingest_queue_max_gb",
    "get_worker_process_count",
  ):
    assert not hasattr(cfg, name), name


def test_archive_paths_only_under_portal_read_as_defaults(
  tmp_path, monkeypatch
):
  """The [PORTAL] fallback for [PIPELINE] path keys is gone."""
  ini = tmp_path / "legacy-portal-archive.ini"
  ini.write_text(
    "[DEFAULT]\n"
    "machine = test\nserver = test\ndata_dir = /tmp\n"
    "staff_email_domain = local\ntimezone = UTC\ndebug = no\n"
    "host_name_ext = local\nrestricted_queue_keywords =\n"
    "total_cores = 4\n"
    "engine_name = django.db.backends.postgresql\n"
    "dbname = test\nusername = u\npassword = p\nport = 5432\nhost = localhost\n"
    "[PORTAL]\narchive_dir = /legacy/archive\n"
    "acct_path = /legacy/acct\ndaily_archive_dir = /legacy/daily\n"
    "[RMQ]\nrmq_server = localhost\nrmq_queue = test\n"
    "[XALT]\nxalt_engine = django.db.backends.sqlite3\nxalt_name = xalt\n"
    "xalt_user = u\nxalt_password = p\nxalt_host = localhost\n"
    "[OAUTH2]\nclient_id = id\nclient_key = key\n"
    "authorize_url = http://localhost\noauth_base_url = http://localhost\n",
    encoding="utf-8",
  )
  monkeypatch.setenv("HPCPERFSTATS_INI", str(ini))
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_archive_dir_path() == "/tmp/archive"
  assert cfg.get_accounting_path() == "/tmp/accounting"
  assert cfg.get_daily_archive_dir_path() == "/tmp/daily_archive"


def test_get_separate_test_login_defaults_false(temp_ini, monkeypatch):
  """Missing PORTAL.separate_test_login follows the registry default no."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_separate_test_login() is False


def test_get_separate_test_login_true(temp_ini, monkeypatch):
  """yes/true/1/on enable the development-only test-login surface."""
  with open(temp_ini) as handle:
    content = handle.read()
  content += "\n[PORTAL]\nseparate_test_login = yes\n"
  with open(temp_ini, "w") as handle:
    handle.write(content)
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.get_separate_test_login() is True
  content = content.replace(
    "separate_test_login = yes", "separate_test_login = true"
  )
  with open(temp_ini, "w") as handle:
    handle.write(content)
  importlib.reload(cfg)
  assert cfg.get_separate_test_login() is True
  content = content.replace(
    "separate_test_login = true", "separate_test_login = 1"
  )
  with open(temp_ini, "w") as handle:
    handle.write(content)
  importlib.reload(cfg)
  assert cfg.get_separate_test_login() is True
  content = content.replace(
    "separate_test_login = 1", "separate_test_login = on"
  )
  with open(temp_ini, "w") as handle:
    handle.write(content)
  importlib.reload(cfg)
  assert cfg.get_separate_test_login() is True


def test_get_metrics_backfill_knobs_defaults_and_ini_override(
  temp_ini, monkeypatch
):
  """Backfill lane knobs: defaults, INI override, invalid values fall back."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  with open(temp_ini) as f:
    content = f.read()
  importlib.reload(cfg)
  assert cfg.get_metrics_backfill_enabled() is True
  assert cfg.get_metrics_backfill_min_slots() == 0
  assert cfg.get_metrics_backfill_fresh_reserve_slots() == 2
  assert cfg.get_metrics_backfill_quiescence_days() == 7.0
  assert cfg.get_metrics_backfill_max_jobs_per_hour() == 0
  with open(temp_ini, "w") as f:
    f.write(
      content.replace(
        "total_cores = 4",
        "total_cores = 4\nmetrics_backfill_enabled = no\n"
        "metrics_backfill_min_slots = 3\nmetrics_backfill_fresh_reserve_slots = 4\n"
        "metrics_backfill_quiescence_days = 2.5\n"
        "metrics_backfill_max_jobs_per_hour = 40",
      )
    )
  importlib.reload(cfg)
  assert cfg.get_metrics_backfill_enabled() is False
  assert cfg.get_metrics_backfill_min_slots() == 3
  assert cfg.get_metrics_backfill_fresh_reserve_slots() == 4
  assert cfg.get_metrics_backfill_quiescence_days() == 2.5
  assert cfg.get_metrics_backfill_max_jobs_per_hour() == 40
  with open(temp_ini, "w") as f:
    f.write(
      content.replace(
        "total_cores = 4",
        "total_cores = 4\nmetrics_backfill_min_slots = many\n"
        "metrics_backfill_fresh_reserve_slots = some\n"
        "metrics_backfill_quiescence_days = soon\n"
        "metrics_backfill_max_jobs_per_hour = lots",
      )
    )
  importlib.reload(cfg)
  assert cfg.get_metrics_backfill_min_slots() == 0
  assert cfg.get_metrics_backfill_fresh_reserve_slots() == 2
  assert cfg.get_metrics_backfill_quiescence_days() == 7.0
  assert cfg.get_metrics_backfill_max_jobs_per_hour() == 0


def test_space_pressure_seal_min_age_days_defaults_to_3(temp_ini, monkeypatch):
  """Under space pressure only days at least 3 days past their end may seal
  without the quiet wait (user decision 2026-12-21)."""
  monkeypatch.setenv("HPCPERFSTATS_INI", temp_ini)
  import importlib

  import hpcperfstats.dbload.lib.conf_parser as cfg

  importlib.reload(cfg)
  assert cfg.INI_OPTION_DEFAULTS["sync_space_pressure_seal_min_age_days"] == "3"
  assert cfg.get_sync_space_pressure_seal_min_age_days() == 3

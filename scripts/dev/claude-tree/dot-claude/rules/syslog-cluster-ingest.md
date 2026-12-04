---
paths:
  - "**/hpcperfstats.ini.example"
  - "README.md"
  - "docker-compose.yaml*"
  - "docs/reference/compose-services.md"
  - "hpcperfstats.ini.example"
  - "hpcperfstats/dbload/lib/conf_parser.py"
  - "hpcperfstats/render_syslog_ng_generated.py"
  - "hpcperfstats/seal_syslog_daily.py"
  - "services-conf/supervisor_startup.sh"
  - "services-conf/supervisord.conf"
  - "services-conf/supervisord.conf*"
  - "services-conf/syslog-ng.conf"
---
# Syslog cluster ingest workflow

Cluster syslog ingest (syslog-ng, ini allowlist, daily seal, logs under data_dir)

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

- **Single data volume:** cluster syslog lives only under **`data_dir/logs/`** (`current/` for live files, `log_archive/` for sealed `YYYY-MM-DD-syslog.tar.gz`). Do not reintroduce a separate compose volume for `/hpcperfstatslog/`.
- **Not supervised:** **`syslog-ng`** and **`seal_syslog_daily`** are **not** supervisord programs. Pipeline **`[supervisord] user=hpcperfstats`** cannot bind privileged port 514. Compose still publishes **514**; enable syslog manually as root when a site needs it.
- **Generated syslog-ng:** runtime file is **`/var/lib/hpcperfstats-syslog/generated.conf`** (see `get_syslog_generated_config_path()`), written by **`python -m hpcperfstats.render_syslog_ng_generated`**. The **`supervisor_startup.sh`** mkdir + render lines are **commented out** (re-enable note in the script). The image may ship a build-time fallback fragment; live allowlist freshness requires a **manual** render before starting syslog-ng. When changing allowlist behavior, update **render logic**, **ini example**, **README**, and **tests** together.
- **Manual start (root in `pipeline`):** `mkdir -p /var/lib/hpcperfstats-syslog`, then **`python -m hpcperfstats.render_syslog_ng_generated`**, then start **`syslog-ng`** (`-F --no-caps -f …/syslog-ng.conf`). For daily seals run **`seal_syslog_daily`** as **`hpcperfstats`**: from cron or another one-shot scheduler always pass **`--date YYYY-MM-DD`** (seals one day and exits); with no arguments it polls forever (`run_loop`, env knobs `HPCPERFSTATS_SYSLOG_SEAL_POLL_SECONDS` / `_AFTER_HOUR` / `_AFTER_MINUTE`), so never schedule the bare command.
- **Allowlist ↔ syslog-ng:** `conf_parser.get_syslog_allow_from_ipv4_networks()` drives **`netmask()`** filters (IPv4 only today). Empty list means **allow all IPv4** (`0.0.0.0/0`).
- **Per-host filenames:** syslog-ng writes **`$HOST.$R_YEAR$R_MONTH$R_DAY.log`** under `logs/current/`. **`seal_syslog_daily`** must glob the same **`YYYYMMDD`** pattern when sealing.
- **Startup ownership:** `supervisor_startup.sh` (root) still creates **`logs/current`** and **`logs/log_archive`** with **`hpcperfstats`** ownership before supervisord drops privileges. Do **not** add compose **`user: "901860:901860"`** on **`pipeline`**.
- **Install docs:** keep the **Cluster syslog** section of **`docs/reference/compose-services.md`** and the `[SYSLOG]` table in **`docs/reference/pipeline-configuration.md`** aligned with **`[SYSLOG]`** (`allow_from`, `listen_tcp` / `listen_udp`, pipeline **514**, manual enable, troubleshooting). Legacy `/hpcperfstatslog/` volume migrate: **`docs/reference/release-notes.md`**.

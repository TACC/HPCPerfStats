---
paths:
  - "monitor/measurement/**"
  - "monitor/scripts/lib/measure_overhead.sh"
  - "monitor/scripts/prepare_rpmbuild_dirs.sh"
---
# Monitor overhead measurement

Whole-machine overhead profile of the release RPM - headline numbers, leg design, collector sets, NOT_MEASURED, provenance

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Applies to `monitor/measurement/**` (harness, sampler, FWQ, report) and the
`prepare_rpmbuild_dirs.sh --measure-overhead` path.

## Laws

1. Headline numbers come only from the release RPM under its real unit properties. The
   harness installs the `rpmbuild -ba` release RPM and runs it as `hpcperfstats.service`
   (Nice, IOSchedulingClass, sandbox unchanged). An instrumented build (debug, metric
   profiler) is never a headline number; label it and keep it out of `HEADLINE_METRICS`.
2. Bracketed, replicated blocks. OFF -> NONE -> ALL -> SOLO(driver groups, seeded shuffle) ->
   ALL -> OFF, the closing OFF shared with the next block. SOLO deltas are paired with the
   same block's NONE leg. Report the interaction residual
   `ALL − [NONE + Σ(SOLO − NONE)]` with its CI and the drift check across blocks. Do not
   replace this with peak-%CPU subtraction or leave-one-out legs.
3. Collector sets come only from the runtime drop-in
   `/run/systemd/system/hpcperfstats.service.d/90-measure.conf`
   (`HPCPERFSTATS_DISABLE_TYPES`). Never edit the site conf to disable collectors; preflight
   refuses a site conf with `disable_types` / non-default `collection_profile` and a
   sysconfig that sets those variables. Verify each leg against its own `Enabled types:`
   journal line.
4. Partial payloads never reach the production queue. NONE / SOLO / CADENCE legs point
   `ExecStart` at a `/run` copy of the site conf whose only change is
   `queue <queue>_measure` (CADENCE also changes `sample_freq`). Do not use `-q` /
   `--sample-frequency` for this: the daemon reads the conf after the CLI, so conf keys win
   (`test_daemon_reads_conf_after_cli_so_queue_needs_a_conf_copy`). Cleanup deletes only
   `<production>_measure` and prints the `rabbitmqctl` command when it cannot.
5. `NOT_MEASURED`, never 0 or an estimate. Every metric slot is
   `{value, unit, ci95, n, source}` or `{status: NOT_MEASURED, reason}`. Missing perf, RAPL,
   PSI, broker socket, OFF legs, or an interrupted run each have a named reason.
6. Provenance is mandatory: host/CPU/microcode/NUMA/kernel, RPM NVRA + sha256, binary
   sha256, git commit + dirty flag, build capabilities, redacted conf, unit properties, tool
   versions, harness and schema versions. Every reported number must be recomputable from
   `raw/` (`bin/summarize_profile.py`).
7. A cadence sweep measures; it does not change defaults (`.claude/rules/monitor/monitor-jitter-and-fidelity-priority.md`).
8. Driver groups, not types (`x86_perf`, `arm_cpu`, `dcgm_gpu` and `hwmon_power` are separate groups;
   `x86_perf` is the x86 core, IMC / HBM / DF uncore and RAPL types, all direct perf_event).
   A type in an `Enabled types:` line with no group in
   `lib/driver_map.py` fails preflight; `test_driver_map_covers_all_st_names` fails when a new
   `.st_name` lands unmapped. Add the type to the map in the same change as the collector.
   A type with its own fds gets its own group (`host_power_socket` -> `hwmon_power`;
   `arm_aarch64_imc` reads SCF on its own perf fds and is the `perf_event` group). A type that only
   works with another group's backend goes in that group; the one such case is the 3.0-x
   baseline alias: when a baseline RPM's build-info carries one of `driver_map.GRACE_OVERLAY_FLAGS`
   (a LIKWID (3.0) Grace overlay build, see `docs/history/likwid-migration.md`), `arm_aarch64_imc` maps to
   `arm_cpu`, because there it only waited for the overlay (c122-018 2026-11-05: its SOLO leg
   measured ~0, not the SCF cost). 3.1 builds never carry those flags. Build-info `cpu_backend` `dcgm` (RPMs
   before the `arm` rename) resolves like `arm`, and the 3.0-x x86 value `likwid` is only an
   alias that resolves like `x86` (`x86_perf`), so a baseline RPM and a candidate get the same
   groups.
9. Restore on every exit path: drop-in removed, measure queue deleted, site conf and
   service active/enabled state restored; `restore.sh` is written before the first change.
   The measured package stays installed afterwards: off Stampede3 the campaign post-run puts it
   back on its packaged conf, and a Stampede3 node is handed back by hand
   (`monitor-operator-node-testing.md`).
10. Cost a feature inside a group with a VARIANT leg, never a SOLO subtraction across groups.
   `driver_map.VARIANTS` runs the base group with one measurement-only daemon knob in the same
   runtime drop-in (the only entry, `arm_cpu_noscf`: `host_cpu_hw` with `driver_map.NOSCF_ENV=0`), is
   shuffled with the SOLO legs, and is paired with SOLO(base) in the same block
   (`collector_matrix.variants`; excluded from the interaction residual). The pair counts only
   when the leg journal contains the variant's `marker` (the daemon's log that the knob took
   effect) - otherwise `NOT_MEASURED`, so a daemon without the knob cannot report a false 0.
   `arm_cpu_noscf` is 3.0-x alias handling: `variants_for` schedules it only for a LIKWID (3.0)
   Grace overlay baseline (`GRACE_OVERLAY_FLAGS`); 3.1 builds have no such knob and get no variant
   (SCF cost is the `perf_event` SOLO leg). The literal marker string is pinned in
   `test_schedule_drivers.py`; `test_grace_scf_variant_and_schema.py` pins its derived form
   (`SCF uncore events off ({NOSCF_ENV}=0)`) and the matrix's use of it.
11. Emitted keys are captured, not assumed. After every leg on `<queue>_measure` the harness
   drains that queue (management API, guarded to `_measure` only, after the sampler stops) and
   keeps the last `$` schema message as `raw/legs/<id>/schema.txt`; `profile.json`
   `schema_keys` holds keys per type (`NOT_MEASURED` when nothing was captured) and
   `bin/compare_schema_keys.py BASE CAND [--type nvidia_gpu]` exits 1 when a key was removed.
12. Every profile names its governor and runs per governor (D13, D25). The same daemon used
   ~8 core-s/h under `performance` and ~109 under `ondemand` at the same ~620 wakeups/s
   (c122-018, finding 18). The default `--governors performance` runs one leg set with every
   CPU pinned to `performance` (user decision 2026-11-06: no low-MHz `ondemand` re-sampling by
   default). A comma list (`performance,dynamic`) runs one full leg set per governor;
   `dynamic` = `ondemand` on `cppc_cpufreq` / `acpi-cpufreq` / passive
   `amd-pstate`, `powersave` on `intel_pstate` / `amd-pstate-epp` (`lib/cpufreq.py`). The
   harness writes `scaling_governor` for every CPU before each set and restores every CPU's
   original governor on every exit path (and in `restore.sh`); a governor the driver does not
   offer fails preflight before any change. Each leg records governor, `scaling_cur_freq`
   min/p50/max and node busy cores. Never quote core-s/h without its governor; never compare
   core-s/h across governors. A node with no cpufreq interface (firmware-managed clock, LS6
   c313-031 2026-11-24) runs `--governors none` (`HPCS_GOVERNORS=none` in
   `campaign_node_run.sh`, which stops before the build otherwise); `compare_runs.py` accepts
   that only when provenance `cpufreq_governor` is null and lists it as `host.cpufreq`.
13. Wakeups/s is the headline metric - voluntary + nonvoluntary context switches of
   every daemon thread per second (per-tid `status`; `/proc/<pid>/status` is the leader
   only). It does not depend on the governor, so it is the cross-architecture number;
   `report.md` puts it next to core-s/h per governor. Old raw without per-thread counters
   falls back to the leader and is labelled `main_thread`; new per-thread columns are `null`,
   never 0.
14. Refuse a busy node. Preflight measures node busy cores minus the daemon's CPU (the
   OFF-state load) and refuses above 1 core unless `--allow-busy-node` (flagged `busy_node`).
   Round 1 ran with ~17 busy cores in every leg, OFF included (finding 13).
15. A/B a tool on the live PID before blaming it for a CPU gap. perf, the 1 Hz sampler and
   the build were each suspected and each ruled out by an A/B on the live daemon before the
   governor was found (findings 10, 12, 18). Compare RPMs only as two harness runs on the same
   node with the same `--governors` (D24), never against an older harness run.
16. Campaigns compare per leg: never shorten legs, one generated conf everywhere. Every leg
   of every node uses the same `--leg-seconds` (1800), settle, FWQ, `--blocks` and governor;
   total time, leg count and collector set may differ by architecture. The harness refuses an
   over-budget plan (raise `--max-hours`); `--allow-fit` is never used for a campaign
   (2026-11-09: c122-018's legs were auto-cut to 1200 s while Vista ran 1800 s). Each node gets
   a harness-built `--conf`, identical except `server`/`queue`/`user`/`password`
   (`buffer_hours 6`, `sample_freq 30`, `sample_freq_slow 600`, `send_freq 300`,
   `enable_slow_tier 1`, `cpu_counter_mode reduced` on x86 and `cpu_counter_mode full` on
   Grace (`compare_runs.py` treats it as must-match within an arch and lists it as intended
   across arches; a run without capabilities keeps it must-match), no `jobid_file`); never a
   site conf (buffer 48 h / 4096 / 6 h and different `jobid_file` made the 2026-11-09 runs incomparable). Each
   cluster keeps its own fleet build; that difference is intended and recorded. Every run in a
   campaign uses the same monitor Version (`compare_runs.py` must-match `build.version`):
   3.0 measured LIKWID and a timer that could collect twice per period, 3.1 is direct perf with
   one collect per period, so 3.0 numbers never mix with 3.1. Fleet builds (Horizon,
   Stampede3, LS6) refuse the repo-default localhost broker at prepare time; a measured RPM
   sets `HPCS_ALLOW_DEFAULT_BROKER=1`, since the harness replaces the conf. Record PMU
   sharers (`provenance.host.pmu_sharers`, e.g. `nvidia-powerd` on GB200): a sharer changes the
   cost of every multiplexed 3.1 counter read. The campaign's x86 core event set is the
   explicit `reduced`. That is self-rotation when the row's extra keys do not fit
   (`monitor-x86-direct-perf.md` law 2), so a campaign run includes the rotation ioctls and
   group reads; record the banner's `rotated <G>` per node. The self-rotation cost (ioctls and
   group reads per collect) gets its own committed record before a release claims it.
   Kernel-rotation (`full` at a raised interval) cost is measured only by the 60 s rows of
   `measurement/bin/counter_rotation_check.sh`, which records `nmi_watchdog` and
   `perf_event_mux_interval_ms` and is read-only by default (it refuses while the daemon or the
   harness runs). The one exception is opt-in `--daemon-rows`: it rewrites the unit's
   conf for `cpu_counter_mode` `reduced`, `full` and `auto` (with the core PMU's mux interval
   raised to `HPCS_RAISED_MUX_MS`, default 10 ms; `devices/cpu` on x86, the first
   `devices/armv8_pmuv3_*` on Grace) on both arches, runs the unit for each and restores the
   conf, the interval and the unit state on every exit path (`trap`); `campaign_post_node.sh`
   passes it on both arches. Grace report rows are `fit7` (7-event set), `reduced` and
   `monitor`. `--out DIR` names the report directory.
17. Every Grace node has bound CoreSight PMUs before a run. Preflight refuses an
   `arm-cs-arch-pmu.*` device without a `driver` link (c642-041 2026-11-09: firmware APMT gave
   `No cpu associated with the PMU`, no `nvidia_scf_pmu_*`, so `arm_aarch64_imc` disabled
   itself). `--allow-unbound-pmu` only for diagnosis, flagged `unbound_pmu`; such a node is
   not part of a campaign.
18. A campaign is published only with a passing `bin/compare_runs.py`. Run it over all the
   campaign's run directories; exit 0 (`COMPARABLE`: every must-match row identical, no
   `fit_steps`) is required, and its `compare.md` is committed with the profiles. Intended
   differences (fleet build, OS, hardware, collector groups) are listed, never failures.
19. The cluster manager must not replace the measured package. TACC cluster managers push
   the site's `hpcperfstatsd` RPM onto compute nodes, even mid-run, when the installed package
   is older than theirs or not installed at all (i618-141 2026-11-10: the site pushed
   `3.0-15` at 16:22 CST over the measured `3.0-9`, so the CADENCE leg ran the site binary).
   Before building a measured RPM, check the node's / cluster manager's version
   (`rpm -q hpcperfstatsd`) and build with a `Release` above it via
   `--define "hpc_release N"` / `HPCS_RELEASE=N` (never a spec edit;
   `.claude/rules/monitor/monitor-version-and-packaging.md`). The harness records the daemon's
   sha256 after install and aborts when it changes before or during any leg
   (`check_daemon_binary`); after every run check `rpm -qa --last | grep hpcperf` and drop legs
   that ran after a foreign install. When the visit is over, a Stampede3 node is handed back by
   hand without our package, confs or spool, so the next fleet RPM install meets nothing of
   ours; the other clusters keep the release package (`monitor-operator-node-testing.md`).
20. Memory is reported with CPU. Every profile carries daemon RSS next to core-s/h: the
   sampler stores `VmRSS`, `RssAnon`, `RssFile`, `VmHWM`, PSS and USS per second, and helper
   processes (standalone DCGM `nv-hostengine`) with their CPU ticks and `VmRSS`. Each leg reports
   mean RSS / RssAnon / PSS / USS, peak RSS and `rss_slope_mib_per_h` (least squares within each
   same-PID segment over the quiet window, so a restart is never growth; `None` under 60 s). The
   headline adds peak RSS (max over ALL legs), RssAnon, growth within a leg, the RSS change from
   the first to the last ALL leg and helper RSS; the per-group table adds `RSS Δ MiB` and
   `Helper RSS Δ MiB` beside CPU. A slow leak shows in the growth rows, never only in a mean
   (81 GB RSS on one node, 2026-12). Raw without a field reports `NOT_MEASURED`, never 0.

## Tests

`.venv/bin/python3 -m pytest -p no:django -q HPCPerfStats/monitor/measurement/tests` and
`monitor/measurement/bin/run_local_checks.sh`; prepare flag:
`monitor/tests/test_prepare_rpmbuild_measure_flag.sh` (registered in `tests/Makefile.am`).
Statistics use fixed seeds; parsers use fixtures captured from a real `/proc`.

## Overlap

- `.claude/rules/monitor/monitor-jitter-and-fidelity-priority.md` - cadence is not changed to cut cost.
- `.claude/rules/monitor/monitor-systemd-service-contract.md` - measured unit is the shipped unit; the drop-in lives under `/run` only.
- `.claude/rules/monitor/monitor-version-and-packaging.md` - spec `build-info/` stash, `Release:` bumps.
- `.claude/rules/monitor/monitor-workspace-contract.md` - listend consumes only configured queues; `_measure` is never ingested.
- `.claude/skills/monitor-test-runs-output-directory/SKILL.md` - trial-run logs under `test_runs/`; committed profiles under `docs/measurements/`.
- `.claude/rules/monitor/monitor-measurement-records.md` - what gets committed under `docs/measurements/`, when, and how it stays consistent with the plans.
- `.claude/rules/monitor/monitor-operator-node-testing.md` - no script removes our RPM, a conf or the spool; Stampede3 nodes are handed back by hand (RUNBOOK), the other clusters keep the release package.

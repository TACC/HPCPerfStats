# Runtime resource and metrics safety incidents

Historical record, 2026-12-04. Not maintained.

This record keeps the dated production evidence that was removed from the `runtime-resource-and-metrics-safety` rule when it was condensed for Claude Code.
The contracts themselves stay in the rule (`.claude/rules/runtime-resource-and-metrics-safety.md`).

## Cgroup admit: why `inactive_file` is credited

Original rule text:

> Raw ``memory.current`` and raw ``file`` count reclaimable cache as occupied (hpcperfstats02 2026-10-12: append held at 0/4 for 48h, ``file`` 96.3% of max, ``oom_kill`` 0), hence the ``inactive_file`` credit.

On hpcperfstats02 on 2026-10-12, append was held at 0/4 for 48h.
The cgroup `file` counter stood at 96.3% of `memory.max` while `oom_kill` stayed 0, so the cache was reclaimable and not real memory pressure.
The cgroup-headroom admit (`sync_cgroup_admit_headroom_mib`) and the file-cache admit (`sync_cgroup_admit_max_file_cache_cgroup_pct`) therefore credit `inactive_file` before comparing against their limits.

## Stale mentions dropped from the rule (operator review, 2026-12-04)

The code no longer has these names or behaviors (checked with `git grep` on 2026-12-04), so the Claude rule no longer states them.

- Pool stall bullet: "before unwinding through `archive_pool` `__exit__` or `manager.shutdown()`". No manager exists; the rule says pool terminate or context-manager `__exit__`, as `_handle_pool_worker_exit_fatal` does.
- Day-close verify bullet: the gate id "`GT-03`" in "filesystem-complete (`GT-03` / day_close predicate)". No code or doc uses it.

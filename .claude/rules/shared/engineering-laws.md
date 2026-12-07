# Engineering laws (both stacks)

General laws for every code, test, config and doc change in this checkout, container or monitor. Domain rules apply them to one subsystem with concrete names; where a domain rule sets its own contract for its subsystem (for example the monitor's fail-soft collector reads with value sentinels, `.claude/rules/monitor/monitor-value-sentinel-contract.md`), the domain rule governs there. Container sessions load this rule at start; the `monitor` agent Reads it before its first monitor edit (edit gate).

Rule names in parentheses are container examples of the law. They are citations, not reading instructions: a `monitor` agent does not open them.

## Root cause first

- Start from the failure signature, enumerate every code path that can produce it (skill `exhaustive-error-path-analysis`), and fix the smallest root-cause path. When the first fix fails, look for the systemic cause; do not stack symptom patches.
- Preserve user-facing and operator-facing behavior unless the user asked to change it. Removing or downgrading utility needs the user's answer first (`no-silent-utility-removal.md`).
- Do not mask slowness or a hang by raising a timeout, statement budget or stall threshold, or by shrinking batch width; find what is slow.
- Fix bad data where it is produced, not by clamping or hiding it where it is displayed; keep one definition per metric or value.

## Hangs, waits and failure

- No wall-clock soft-kill of your own work as a hang fix. Long work reports semantic progress, and an idle timeout kills only work that stopped progressing; process liveness alone is not progress. Every wait states its bound. A child process is stopped with SIGTERM, a grace period, SIGKILL, then reaped, with locks released in `finally`. (`sync-timedb-no-timers.md`)
- Fail closed on an unmet precondition: raise and stay retryable; never log-and-skip work and record it as done. Skip only when there is no work to do. (`migration-fail-closed-gates.md`)
- No silent fallback to another path mid-run; a failure on the canonical path is an error, logged with actionable context.
- In batch work one bad item is skipped and reported, and the batch continues; a stall returns the partial results it has. (`update-metrics-batch-resilience.md`)
- Every negative or retry state names what clears it, its bounded retry and its terminal exit, each with a regression test. (`sync-timedb-state-machine-contract.md`)
- Never destroy the only copy of data until a verified replacement exists. A check that was killed or hit a transient error is inconclusive, not a failure. No destructive cleanup (deleting live or stale state, force resets, global prunes) unless the user asked. (`sync-timedb-lock-and-archive-contract.md`)
- Retry counts, timeouts, pool sizes and other resource knobs come from configuration with one documented default, not magic constants.

## Contracts between components

- A producer and its consumer (wire format, file format, log line, KEYS, schema, API) change together, with tests on both sides; when they live in different stacks, the session runs one agent per side and lands both (`.claude/rules/monitor/monitor-consumer-side-plan.md` on the monitor side).
- When the meaning of persisted or transmitted data changes, version it, keep reading the old version, and treat persisted hints as hints: re-check reality before acting on them. (`sync-timedb-persistence-contract.md`)
- A log line or token that a reader, smoke check or operator greps is a contract: change it only with that reader, its doc and its drift test. (`pipeline-daemon-smoke-signatures.md`)
- A hot wait, poll or retry log line is rate-limited and reports what it suppressed; keep a line at INFO only when a named reader needs it. (`sync-timedb-anti-log-spam.md`)
- Names stay consistent across layers; extend the canonical registry, map or constant instead of adding a one-off branch around it. Every cross-layer registry has a drift test.
- Fakes, stubs and twin implementations follow the real one's interface in the same change, with a parity test.
- Production artifacts ship runtime files only; test and dev files are excluded with a guard test, and production code never imports test code.
- After a service or daemon config change, check that the config parses and that the service reaches a healthy state.

## Tests and guards

- Never skip, `xfail`, delete or narrow a test, a validation or a drift guard to get green, and never hand-edit generated output: fix the code, or regenerate the output with its generator in the same change.
- Prove behavior at the narrowest test layer that can; a test names the behavior and the outcome; test outcomes, not implementation details.
- Timing gates compare paired, order-alternating replicates and assert on the median of per-pair ratios, with a mutation check that the gate still fails when the candidate is no faster.
- Coverage is a gap-finding signal, not a quota.
- Test cleanup always runs, pass or fail, and touches only the resources the test created.
- A check that a change needs after deploy becomes an automated check in the same change; only when none can decide it, write `Smoke: not automatable - <REASON>` beside the manual step. (`post-deploy-checks-in-smoke.md`)

## Evidence

- Performance, throughput, concurrency and tuning claims need a recorded measurement (same corpus, same repetitions, an explicit gate) with logs under `test_runs/` and the numbers in the commit or record.

## Code and doc hygiene

- Renames are incremental: rename in files you already edit, update imports and tests in the same change, no repo-wide churn unless asked. On a rename or delete, grep code, docs and `.claude/` for pointers to the old name.
- No duplicate config entries (ignore patterns, lint globs); one entry, the broader one subsuming the narrower.
- Docstrings and header comments describe behavior, never echo the name; an override documents what the parent does and what it changes. Adding comments, docstrings or type hints changes no behavior.
- Keep a no-op that has a side effect, and a public parameter a caller needs, and say why in a comment.
- When a dependency is bumped, re-verify every local patch or shim of it, and delete the ones upstream made unneeded.

## Security

- Never put user- or input-controlled strings into a shell command or SQL text unescaped: pass argument vectors and parameters.
- Errors and logs never print secrets, tokens or credentials.
- Bound the size of inputs and the cost of work an input can trigger.
- Record dependency upgrades that fix a CVE, and keep security-sensitive behavior under tests.

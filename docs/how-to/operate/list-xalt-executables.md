# List XALT executables per job

This page lists the XALT executable paths of every job that ended on a range of days.
It is for operators of a site with XALT integration; use it when you need the executables of many jobs at once instead of one Job Detail page at a time.

## Prerequisites

- The `[XALT]` keys in `hpcperfstats.ini` point at the site's XALT database: `[XALT] xalt_engine`, `[XALT] xalt_name`, `[XALT] xalt_user`, `[XALT] xalt_password` and `[XALT] xalt_host`.
  Django opens it as the `xalt` database and reads the upstream XALT `xalt_run` table.
- The `pipeline` service is running.

## List the executables

`hpcperfstats.site.lib.machine.update_xalt` is a read-only command-line module; nothing in the stack runs it on a schedule.
For each day from the start date through the end date (both included), it prints the day, then one line per XALT run of every job in `job_data` that ended that day.
It skips executable paths with a `usr` path segment, such as `/usr/bin/srun`.

To list the executables:

1. Run the module as `hpcperfstats` inside `pipeline`:

   ```bash
   podman-compose -p hpcperfstats exec pipeline su hpcperfstats -c '
     python3 -m hpcperfstats.site.lib.machine.update_xalt \
       <START_DATE> <END_DATE>'
   ```

   `<START_DATE>`, `<END_DATE>`: the first and last day as `YYYY-MM-DD`.

2. Read the output: a `YYYY-MM-DD` line for each day, followed by `jid=<JID> exec_path=<PATH>` lines for that day's jobs.

## Verify the result

Each day in the range prints its own date line, even when no job matches.
A day with jobs but no `jid=` lines means XALT recorded no runs for those jobs, or only runs under a `usr` path segment.

## Troubleshooting

- The range starts or ends on today instead of the dates you gave: that argument is missing or not in `YYYY-MM-DD` form, and the module uses the current day for it.
- Nothing prints after the command: the start date is later than the end date.
- `ImproperlyConfigured` or a connection error after the first date line: the `[XALT]` keys are empty or the XALT database is unreachable from `pipeline`.

## Related

- [Pipeline configuration](../../reference/pipeline-configuration.md)
- [Explore jobs in the web UI](../../tutorials/explore-jobs-in-the-web-ui.md)

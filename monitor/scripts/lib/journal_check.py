#!/usr/bin/env python3
"""journal_check: the daemon journal of its current run against the conf in force and the class
rotation table.

- Config: the release startup line ``Config: ... cpu_counter_mode=<m> pmu_contention=<w>/<t>/<h>s``
  must match the conf (default ``auto`` and 10 / 0.90 / max(600, sample_freq_slow) s; a hold below
  ``sample_freq_slow`` is raised the same way, the renamed mode reads as ``reduced`` through
  ``MODE_ALIASES``). A DEBUG build prints no Config line: each ``cpu_counter_mode`` /
  ``pmu_contention_*`` key the conf sets must then have its ``Setting <key> to <value>`` line
  with the conf's value.
- Begin verdicts: the core line (``x86_core_perf:`` / ``arm_core_perf: cpu_counter_mode=...``) and
  the AMD uncore fit line must state the verdict ``correctness_rotation.tsv`` expects for the class
  and requested mode (``rotation_plan.expected_plan``).
- Forbidden lines: a failed rotation ioctl (``perf_util_rotate: ... failed``), a set that
  ``cannot be split into (perf) groups``, ``rotation groups could not be set up``,
  ``PMU counters shared`` while no other perf_event holder exists, and the uncore socket-coverage
  WARN unless the PMU cpumasks really name fewer CPUs than the node has sockets (an el8 kernel
  puts ``amd_df`` / ``amd_umc_<N>`` on CPU 0: a NOTE, not a daemon fault).

``--all-runs`` (the post-run over the release journal of the overhead run, one daemon run per
harness leg): every Config line must match the conf; every run with a core begin line must state
the table's verdicts (a leg with host_cpu_hw disabled has none, but one run must have it); the
forbidden lines as above, except that a contention WARN is judged by the holders it names
(``possible holders: none found`` fails, a named holder such as the harness's ``perf stat -p``
is a NOTE); at least one hourly status line, and none with ``opa_mad_fail_delta`` above 0.

Spool report (both modes), only when the installed daemon has it: its binary
(``--daemon-binary``) holds the hourly format's ``spool_left_s=``, or the journal shows
``spool_left_s=`` or a ``%spool v=1`` trailer. Every hourly status line must then carry
``spool_left_s=<int>`` (>= 0), and no line may warn about ``rmq_confirm_timeout`` (the packaged
conf leaves it at its default). No hourly line in the window, or an older daemon, is a NOT_RUN
note for these items, not a failure. The broker first-fail lines (``RMQ_FIRST_FAIL``: publishers
blocked, a nacked publish, a confirm timeout) found in the window are a NOTE each with their line
count, highest ``count=`` and first timestamp: information only, never a failure (a site broker
in a resource alarm blocks publishers by design).

CLI exit 0 PASS, 1 FAIL, 2 NOT_RUN (empty journal or unknown class); ``--mode`` defaults to the
conf's ``cpu_counter_mode``. Python 3.7+.
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import rotation_plan  # noqa: E402

WINDOW_DEFAULT, THRESHOLD_DEFAULT, HOLD_DEFAULT_S = 10, 0.9, 600.0
CONFIG_RE = re.compile(r"Config: .*\bcpu_counter_mode=(\S+) pmu_contention=(\d+)/([0-9.]+)/(\d+)s;")
SETTING_RE = re.compile(r"Setting (cpu_counter_mode|pmu_contention_window|pmu_contention_threshold|"
                        r"pmu_contention_hold) to (\S+) based on file")
RUN_START_RE = re.compile(r"Started (hpcperfstats\.service|Job-level Monitoring Service)")
COVERAGE_RE = re.compile(r"cpumask names \d+ CPU\(s\) on a \d+-socket node")
FORBIDDEN = (
    (re.compile(r"perf_util_rotate: .* failed"), "a rotation ioctl failed"),
    (re.compile(r"cannot be split into (perf )?groups"), "a set cannot be split into groups"),
    (re.compile(r"rotation groups could not be set up"), "rotation groups could not be set up"),
)
SHARED = "PMU counters shared"
NAMED_HOLDERS_RE = re.compile(r"possible holders: ([^;]+)")
HOURLY_RE = re.compile(r"hourly status: .*\bopa_mad_fail_delta=(\d+)")
MODE_ALIASES = {"fit": "reduced"}  # legacy-fit
SPOOL_MARKER = b"spool_left_s="
SCAN_CHUNK = 1 << 20
HOURLY_STATUS = "hourly status: "
SPOOL_LEFT_RE = re.compile(r"\bspool_left_s=(\d+)(?=\s|$)")
CONFIRM_WARN_RE = re.compile(r"(?i)\b(ignor\w*|invalid|unknown|warn\w*|error)\b")
# Release first-fail lines of src/stats_buffer_rmq.c; rmq_note_send_failure appends (count=N).
RMQ_FIRST_FAIL = (
    "RMQ broker blocks publishers (connection.blocked); sends skipped",
    "RMQ broker nacked a publish; resending unacked messages",
    "RMQ confirm timeout; reconnecting and resending unacked messages",
)
RMQ_COUNT_RE = re.compile(r"\(count=(\d+)\)")
# journalctl -o short ("Dec 24 10:00:01") or -o short-iso; -o cat has no timestamp.
JOURNAL_TIME_RE = re.compile(r"^([A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d|\d{4}-\d\d-\d\dT\S+)")


def parse_conf(text):
    """{key: last value} of a daemon conf (``key value`` lines; ``#`` comments)."""
    conf = {}
    for line in (text or "").splitlines():
        f = line.split("#", 1)[0].split()
        if len(f) >= 2:
            conf[f[0]] = f[1]
    return conf


def _float(conf, key, default):
    try:
        return float(conf[key])
    except (KeyError, ValueError):
        return default


def expected_contention(conf):
    """(window, threshold, effective hold s) the daemon derives from ``conf``
    (``monitor_options.c``, ``pmu_contention_effective_hold``)."""
    window = _float(conf, "pmu_contention_window", WINDOW_DEFAULT)
    window = int(window) if 1 <= window <= 1000 and window == int(window) else WINDOW_DEFAULT
    threshold = _float(conf, "pmu_contention_threshold", THRESHOLD_DEFAULT)
    if not 0 < threshold <= 1:
        threshold = THRESHOLD_DEFAULT
    slow = _float(conf, "sample_freq_slow", HOLD_DEFAULT_S)
    hold = _float(conf, "pmu_contention_hold", 0.0)
    eff = hold if hold > 0 and hold >= slow else max(HOLD_DEFAULT_S, slow)
    return window, threshold, eff


def conf_mode(conf):
    """The requested cpu_counter_mode of ``conf`` (``auto`` when unset, MODE_ALIASES applied)."""
    mode = conf.get("cpu_counter_mode", "auto")
    return MODE_ALIASES.get(mode, mode)


def split_runs(text):
    """The journal cut at every systemd start line of the unit: one text per daemon run."""
    runs, cur = [], []
    for line in (text or "").splitlines(True):
        if RUN_START_RE.search(line):
            runs.append("".join(cur))
            cur = []
        else:
            cur.append(line)
    return [r for r in runs + ["".join(cur)] if r.strip()]


def last_run(text):
    """The journal after the last systemd start line of the unit (all of it without one)."""
    lines = (text or "").splitlines(True)
    for i in range(len(lines) - 1, -1, -1):
        if RUN_START_RE.search(lines[i]):
            return "".join(lines[i + 1:])
    return "".join(lines)


def _config_problems(journal, conf, debug):
    mode = conf_mode(conf)
    window, threshold, hold = expected_contention(conf)
    found = CONFIG_RE.findall(journal)
    if found:
        m, w, t, h = found[-1]
        out = []
        if m != mode:
            out.append("Config line cpu_counter_mode=%s, conf says %s" % (m, mode))
        want = "%d/%.2f/%ds" % (window, threshold, int(hold + 0.5))
        if "%s/%s/%ss" % (w, t, h) != want:
            out.append("Config line pmu_contention=%s/%s/%ss, conf in force gives %s"
                       % (w, t, h, want))
        return out
    if not debug:
        return ["no Config line in the journal of this daemon run"]
    got = dict(SETTING_RE.findall(journal))
    out = []
    for key in ("cpu_counter_mode", "pmu_contention_window", "pmu_contention_threshold",
                "pmu_contention_hold"):
        if key not in conf:
            continue
        if key not in got:
            out.append("no 'Setting %s' line for the conf key" % key)
        elif _same(key, got[key], conf[key]):
            continue
        else:
            out.append("Setting %s to %s, conf says %s" % (key, got[key], conf[key]))
    return out


def _same(key, logged, conf_value):
    if key == "cpu_counter_mode":
        return logged == MODE_ALIASES.get(conf_value, conf_value)
    try:
        return abs(float(logged) - float(conf_value)) < 0.005
    except ValueError:
        return False


def _verdict_problems(journal, cls, mode, table):
    row = table.get((cls, mode))
    if row is None:
        return ["no rotation table row %s %s" % (cls, mode)]
    begin = rotation_plan.parse_begin(journal)
    plan = rotation_plan.expected_plan(row, begin)
    out = []
    core = begin["core"]
    if core is None:
        out.append("no core begin line (x86_core_perf / arm_core_perf)")
    elif plan["core"] not in (None, "rotated ?") and core["verdict"] != plan["core"]:
        out.append("%s begin verdict %s, class table wants %s" % (
            core["reader"], core["verdict"], plan["core"]))
    for t, want in plan["uncore"].items():
        line = begin["uncore"].get(t)
        if line is None:
            out.append("no %s begin line" % t)
        elif want is not None and line["verdict"] != want:
            out.append("%s begin verdict %s, class table wants %s" % (t, line["verdict"], want))
    return out + [p for p in plan["problems"] if "begin" in p]


def check(journal, conf, cls, mode, holders, debug, table=None, coverage=None):
    """(problems, notes) for one daemon run's journal text. ``holders``: the other perf_event
    holders found on the node (empty: none); ``coverage``: (PMU cpumask CPUs, sockets) when
    known."""
    table = rotation_plan.load_table() if table is None else table
    problems = _config_problems(journal, conf, debug) + _verdict_problems(journal, cls, mode, table)
    line_problems, notes = _line_findings(journal, holders, coverage)
    return problems + line_problems, notes


def check_release(journal, conf, cls, mode, table=None, coverage=None):
    """(problems, notes) for the release journal of every daemon run in a window (``--all-runs``,
    module docstring)."""
    table = rotation_plan.load_table() if table is None else table
    runs = split_runs(journal)
    problems = []
    if not CONFIG_RE.search(journal):
        problems.append("no Config line in the window")
    core_runs = [r for r in runs if rotation_plan.parse_begin(r)["core"] is not None]
    if not core_runs:
        problems.append("no core begin line (x86_core_perf / arm_core_perf) in any daemon run")
    for r in runs:
        if CONFIG_RE.search(r):
            problems += _config_problems(r, conf, False)
    for r in core_runs:
        problems += _verdict_problems(r, cls, mode, table)
    fails = [int(n) for n in HOURLY_RE.findall(journal)]
    if not fails:
        problems.append("no hourly status line in the window")
    elif any(fails):
        problems.append("hourly opa_mad_fail_delta above 0: %s"
                        % ", ".join(str(n) for n in fails if n))
    line_problems, notes = _line_findings(journal, None, coverage)
    return list(dict.fromkeys(problems + line_problems)), notes


def spool_report_built(binary, journal):
    """True when the daemon has the spool report: ``spool_left_s=`` in ``binary`` (read in
    overlapping chunks) or ``spool_left_s=`` / a ``%spool v=1`` trailer in ``journal``."""
    if "spool_left_s=" in journal or "%spool v=1 " in journal:
        return True
    try:
        with open(binary, "rb") as f:
            tail = b""
            for chunk in iter(lambda: f.read(SCAN_CHUNK), b""):
                if SPOOL_MARKER in tail + chunk:
                    return True
                tail = chunk[-len(SPOOL_MARKER):]
    except OSError:
        pass
    return False


def rmq_first_fail_notes(journal):
    """One note per ``RMQ_FIRST_FAIL`` message in ``journal``: line count, highest ``count=`` and
    the first line's timestamp."""
    notes = []
    for msg in RMQ_FIRST_FAIL:
        lines = [line for line in journal.splitlines() if msg in line]
        if not lines:
            continue
        counts = [int(m.group(1)) for m in map(RMQ_COUNT_RE.search, lines) if m]
        when = JOURNAL_TIME_RE.match(lines[0])
        notes.append("rmq first-fail (information only): %s: %d line(s), count up to %s, first "
                     "at %s" % (msg, len(lines), max(counts) if counts else "?",
                                when.group(1) if when
                                else "an unknown time (no timestamp in the journal)"))
    return notes


def spool_report_findings(journal, built):
    """(problems, notes) for the spool report items (module docstring)."""
    if not built:
        return [], ["spool report: NOT_RUN (the installed daemon has no spool_left_s=; older "
                    "build)"]
    problems, hourly = [], 0
    for line in journal.splitlines():
        if HOURLY_STATUS in line:
            hourly += 1
            if not SPOOL_LEFT_RE.search(line):
                problems.append("hourly status line without spool_left_s=<int>: %s"
                                % line.strip()[-160:])
        if "rmq_confirm_timeout" in line and CONFIRM_WARN_RE.search(line):
            problems.append("rmq_confirm_timeout warning with the conf in force: %s"
                            % line.strip()[:200])
    rmq = rmq_first_fail_notes(journal)
    if not hourly:
        return problems, ["spool report: NOT_RUN for spool_left_s= (no hourly status line in "
                          "the window)"] + rmq
    if problems:
        return problems, rmq
    return [], ["spool report: %d hourly line(s) with spool_left_s=" % hourly] + rmq


def _named_holders(line):
    """The holders a contention WARN names ("" for ``none found`` or no list)."""
    named = NAMED_HOLDERS_RE.search(line)
    found = named.group(1).strip() if named else ""
    return "" if found == "none found" else found


def _line_findings(journal, holders, coverage):
    """(problems, notes) from single lines: forbidden lines, contention WARNs and socket coverage.
    ``holders`` None judges a WARN by the holders it names itself."""
    problems, notes = [], []
    for line in journal.splitlines():
        for rx, what in FORBIDDEN:
            if rx.search(line):
                problems.append("forbidden line: %s: %s" % (what, line.strip()[:200]))
        if SHARED in line:
            line_holders = _named_holders(line) if holders is None else holders
            if line_holders:
                notes.append("contention WARN with holders present (%s): %s"
                             % (line_holders, line.strip()[:160]))
            else:
                problems.append("forbidden line: PMU counters shared with no other perf_event "
                                "holder: %s" % line.strip()[:200])
        if COVERAGE_RE.search(line):
            if coverage is not None and coverage[0] < coverage[1]:
                notes.append("socket coverage: PMU cpumasks name %d CPU(s) on %d socket(s) "
                             "(kernel): %s" % (coverage[0], coverage[1], line.strip()[:160]))
            else:
                problems.append("forbidden line: socket-coverage WARN while the cpumasks cover "
                                "%s: %s" % ("every socket" if coverage
                                            else "an unknown number of sockets",
                                            line.strip()[:160]))
    return problems, notes


def socket_coverage(devices, sys_cpu):
    """(CPUs named by the amd_df / amd_umc_<N> cpumasks, sockets) or None without those PMUs."""
    cpus = set()
    for path in glob.glob(os.path.join(devices, "amd_umc_*", "cpumask")) + \
            glob.glob(os.path.join(devices, "amd_df", "cpumask")):
        for part in (_read(path) or "").strip().split(","):
            lo, _, hi = part.partition("-")
            if lo.isdigit():
                cpus.update(range(int(lo), int(hi or lo) + 1))
    if not cpus:
        return None
    pkgs = {(_read(p) or "").strip() for p in
            glob.glob(os.path.join(sys_cpu, "cpu[0-9]*", "topology", "physical_package_id"))}
    return len(cpus), len(pkgs - {""}) or 1


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--journal", required=True)
    p.add_argument("--conf", required=True)
    p.add_argument("--mode", choices=rotation_plan.MODES, help="default: the conf's")
    p.add_argument("--all-runs", action="store_true",
                   help="every daemon run of the journal (release journal of the overhead run)")
    p.add_argument("--class", dest="cls")
    p.add_argument("--host", default=socket.gethostname())
    p.add_argument("--cpuinfo", default="/proc/cpuinfo")
    p.add_argument("--holders", default="", help="other perf_event holders on the node")
    p.add_argument("--debug-build", action="store_true")
    p.add_argument("--pmu-devices", default="/sys/bus/event_source/devices")
    p.add_argument("--sys-cpu", default="/sys/devices/system/cpu")
    p.add_argument("--daemon-binary", default="/usr/sbin/hpcperfstatsd",
                   help="the installed daemon (spool report detection)")
    args = p.parse_args(argv)
    journal = _read(args.journal) or ""
    if not args.all_runs:
        journal = last_run(journal)
    if not journal.strip():
        print("journal_check: NOT_RUN: empty journal for this daemon run (%s)" % args.journal)
        return 2
    table = rotation_plan.load_table()
    cls, how = rotation_plan.resolve_class(table, args.host, args.cpuinfo, override=args.cls)
    if cls is None:
        print("journal_check: NOT_RUN: %s" % how)
        return 2
    coverage = socket_coverage(args.pmu_devices, args.sys_cpu)
    conf = parse_conf(_read(args.conf))
    mode = args.mode or conf_mode(conf)
    if args.all_runs:
        problems, notes = check_release(journal, conf, cls, mode, table, coverage)
    else:
        problems, notes = check(journal, conf, cls, mode, args.holders, args.debug_build, table,
                                coverage)
    spool_problems, spool_notes = spool_report_findings(
        journal, spool_report_built(args.daemon_binary, journal))
    problems, notes = problems + spool_problems, notes + spool_notes
    for n in notes:
        print("NOTE journal_check %s" % n)
    for pr in problems:
        print("FAIL journal_check %s" % pr)
    print("journal_check: %s (class %s by %s, mode %s%s)" % (
        "FAIL" if problems else "PASS", cls, how, mode, ", all runs" if args.all_runs else ""))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

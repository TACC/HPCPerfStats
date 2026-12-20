#!/usr/bin/env python3
"""dram_oracle check: the daemon's AMD DRAM rows against `perf stat -a` on the same PMUs over the
same window, within the source's limit (``LIMITS``: UMC 2%, DF 5%; DRAM_ORACLE_LIMIT overrides).

The events are the daemon's own sets (``x86_uncore_perf.c`` profiles), so this is an oracle on its
reading, scaling and summing, not on the event choice (that is the counter-accuracy layer's job
against exact load bytes):

- Genoa / Turin with ``amd_umc_<N>`` PMUs: ``event=0xa,rdwrmask=1`` (read CAS) and ``rdwrmask=2``
  (write CAS) on every PMU against ``dram_read_beats`` / ``dram_write_beats`` summed over the
  ``chan<N>`` rows (2 daemon + 2 perf events fit a UMC's 4 counters: no multiplexing);
- Milan / Rome ``amd_df``: ``dram_channel_data_controller_N`` (``event=0x07 + 0x40 N, umask=0x38``,
  channels 0-7) against ``dram_data_beats``;
- Genoa / Turin without ``amd_umc``: the DF fallback beats (``event=0x1f + 0x40 N``, channels
  0-11, umask ``0xffe`` read / ``0xfff`` write).

One window per kind (read kernel for read / data, write kernel for write), pinned to the socket-0
CPUs: perf runs from just after a daemon sample until the first sample after the load ends and is
divided by its own wall time; the daemon delta is divided by its sample timestamps. A row set that
self-rotates (schema ``G=<n>``, Milan DF G 2) runs (G - 1) x interval / ROTATION_LIMIT seconds
(1500 s at G 2 and 30 s) so rotation stays within 2%; each end takes a rotated-out row from the
next collects. The window keeps that 2% bound under the 5% DF limit: DF rows self-rotate and
perf's DF count is kernel-multiplexed, so both sides are estimates and the extra 3% is for perf.
UMC events fit their counters on both sides. Exit 0 PASS, 1 FAIL, 2 NOT_RUN (no AMD DRAM PMU or
type, no perf, no load).
Python 3.7+.
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.counter_accuracy import (  # noqa: E402
    _spawn, _stop, measure_interval, read_snapshot, rotation_seconds, settle, socket0_cpus,
    sum_delta, wait_new_snapshot)

LIMITS = {"umc": 0.02, "df": 0.05}
ROTATION_LIMIT = LIMITS["umc"]
DF_TYPES = ("amd_x86_uncore_df_rome", "amd_x86_uncore_df_milan", "amd_x86_uncore_df_genoa",
            "amd_x86_uncore_df_turin")


def plan(devices, daemon_type):
    """{"type", "kinds": {kind: key}, "events": {kind: [perf event]}} for the node, or None."""
    if daemon_type is None:
        return None
    umcs = sorted(os.path.basename(p) for p in glob.glob(os.path.join(devices, "amd_umc_*")))
    zen3 = daemon_type in ("amd_x86_uncore_df_rome", "amd_x86_uncore_df_milan")
    if umcs and not zen3:
        return {"type": daemon_type, "source": "umc",
                "kinds": {"read": "dram_read_beats", "write": "dram_write_beats"},
                "events": {k: ["%s/event=0xa,rdwrmask=%d/" % (u, m) for u in umcs]
                           for k, m in (("read", 1), ("write", 2))}}
    if not os.path.isdir(os.path.join(devices, "amd_df")):
        return None
    if zen3:
        return {"type": daemon_type, "source": "df", "kinds": {"data": "dram_data_beats"},
                "events": {"data": ["amd_df/event=0x%x,umask=0x38/" % (0x07 + 0x40 * n)
                                    for n in range(8)]}}
    return {"type": daemon_type, "source": "df",
            "kinds": {"read": "dram_read_beats", "write": "dram_write_beats"},
            "events": {k: ["amd_df/event=0x%x,umask=%s/" % (0x1f + 0x40 * n, u)
                           for n in range(12)]
                       for k, u in (("read", "0xffe"), ("write", "0xfff"))}}


def limit_for(p, override):
    """Relative limit for plan ``p``: ``override`` when given, else the source's ``LIMITS`` row."""
    return LIMITS[p["source"]] if override is None else override


def perf_counts(text, p):
    """{kind: summed count or None} from ``perf stat -x,`` output; any uncounted event of a kind
    makes that kind None (never a partial sum)."""
    values = {}
    for line in (text or "").splitlines():
        f = line.split(",", 2)  # value, unit, then the event (its terms hold commas) and the rest
        if len(f) < 3:
            continue
        event = next((e for es in p["events"].values() for e in es
                      if f[2].startswith(e + ",")), None)
        if event is not None:
            try:
                values[event] = float(f[0])
            except ValueError:
                values[event] = None
    out = {}
    for kind, events in p["events"].items():
        got = [values.get(e) for e in events]
        out[kind] = None if any(v is None for v in got) else sum(got)
    return out


def verdict(kind, mine, theirs, limit):
    """(status, line) for daemon rate ``mine`` against perf rate ``theirs``."""
    if mine is None or theirs is None or theirs <= 0:
        return "NOT_RUN", "dram_oracle %s: no comparison (daemon %s, perf %s)" % (
            kind, mine, theirs)
    r = mine / theirs
    status = "PASS" if abs(r - 1) <= limit else "FAIL"
    return status, ("dram_oracle %s %s: daemon/perf %.3f (daemon %.4g /s, perf %.4g /s, "
                    "limit %g%%)" % (kind, status, r, mine, theirs, 100 * limit))


def window_seconds(seconds, groups, interval, error=ROTATION_LIMIT):
    """Load seconds: ``seconds``, or the rotation bound for G at ``interval`` within ``error``."""
    if groups <= 1 or interval is None:
        return seconds
    return max(seconds, rotation_seconds(groups, interval, error))


def _daemon_type(snap):
    for t in DF_TYPES:
        if snap and t in snap["rows"]:
            return t
    return None


def run_kind(args, p, kind, perf, cpus, n0, groups, interval):
    """(status, line) for one kind's window."""
    key = p["kinds"][kind]
    load_s = window_seconds(args.seconds, groups, interval)
    kernel = "write" if kind == "write" else "read"
    a = wait_new_snapshot(args.shm, args.wait_max)
    if a is None:
        return "FAIL", "dram_oracle %s: daemon samples did not advance" % kind
    a = settle(a, args.shm, args.wait_max, keep_last=True)
    out = os.path.join(args.work, "perf-%s.csv" % kind)
    started = time.time()
    perf_proc = _spawn([perf, "stat", "-a", "-x,", "-o", out, "-e", ",".join(p["events"][kind])],
                       subprocess.DEVNULL)
    try:
        with open(os.path.join(args.work, "load-%s.log" % kind), "w") as log:
            load = _spawn(["taskset", "-c", cpus, args.load, "run", "--kernel", kernel, "--mib",
                           str(args.mib), "--threads", str(n0), "--seconds", str(load_s)], log)
            try:
                rc = load.wait(timeout=load_s + args.load_grace)
            except subprocess.TimeoutExpired:
                _stop(load)
                rc = None
        b = wait_new_snapshot(args.shm, args.wait_max)
        _stop(perf_proc, signal.SIGINT, grace=15)
    finally:
        _stop(perf_proc)
    wall = time.time() - started
    if rc != 0:
        return "NOT_RUN", "dram_oracle %s: load exit %s (see %s)" % (kind, rc, args.work)
    if b is None:
        return "FAIL", "dram_oracle %s: daemon samples did not advance after the load" % kind
    b = dict(settle(b, args.shm, args.wait_max))
    b["rotation"] = {"interval": interval, "load_s": load_s, "error": ROTATION_LIMIT}
    mine, problem = sum_delta(a, b, p["type"], key)
    if problem:
        return "NOT_RUN", "dram_oracle %s: %s" % (kind, problem)
    try:
        with open(out) as f:
            counted = perf_counts(f.read(), p)[kind]
    except OSError:
        counted = None
    dt = b["ts"] - a["ts"]
    return verdict(kind, mine / dt if dt > 0 else None,
                   counted / wall if counted is not None and wall > 0 else None, args.limit)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--shm", required=True)
    ap.add_argument("--pmu-devices", default="/sys/bus/event_source/devices")
    ap.add_argument("--sys-cpu", default="/sys/devices/system/cpu")
    ap.add_argument("--perf", default="perf")
    ap.add_argument("--load", default=os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "canary_gemm_load.sh"))
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--mib", type=int, default=8192)
    env_limit = os.environ.get("DRAM_ORACLE_LIMIT")
    ap.add_argument("--limit", type=float, default=float(env_limit) if env_limit else None,
                    help="relative limit for every source (default: LIMITS per source)")
    ap.add_argument("--wait-max", type=float, default=150.0)
    ap.add_argument("--load-grace", type=float, default=600.0)
    ap.add_argument("--work", default=None)
    args = ap.parse_args(argv)
    snap = read_snapshot(args.shm)
    p = plan(args.pmu_devices, _daemon_type(snap))
    if p is None:
        print("dram_oracle: NOT_RUN: no AMD DRAM PMU (amd_umc_<N> / amd_df) with its daemon type")
        return 2
    args.limit = limit_for(p, args.limit)
    perf = shutil.which(args.perf)
    cpus, n0 = socket0_cpus(args.sys_cpu)
    if perf is None or not cpus or shutil.which("taskset") is None:
        print("dram_oracle: NOT_RUN: needs perf, taskset and the socket-0 CPU list")
        return 2
    groups = max(snap["groups"].get(p["type"], {}).values() or [1])
    interval = measure_interval(args.shm, args.wait_max) if groups > 1 else None
    if args.work is None:
        args.work = os.path.join(os.environ.get("TMPDIR", "/tmp"), "dram-oracle-%d" % os.getpid())
    os.makedirs(args.work, exist_ok=True)
    statuses = []
    for kind in p["kinds"]:
        status, line = run_kind(args, p, kind, perf, cpus, n0, groups, interval)
        print(line)
        statuses.append(status)
    overall = "FAIL" if "FAIL" in statuses else "NOT_RUN" if "NOT_RUN" in statuses else "PASS"
    print("dram_oracle: %s (%s, %s G=%d)" % (overall, ", ".join(p["kinds"]), p["type"], groups))
    return {"PASS": 0, "FAIL": 1}.get(overall, 2)


if __name__ == "__main__":
    sys.exit(main())

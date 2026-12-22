#!/usr/bin/env python3
"""opa_pma check: host_opa ports whose classic sysfs data counters are unusable (Cornelis CN5000)
read the STL PMA DataPortCounters over libibumad, and publish those raw counters unconverted
(``opa_stl_pma_publish``: 8-byte flits for the data keys, packets for the packet keys).

Per ``host_opa`` row of the debug shm, a port is CN5000-like when its classic
``counters/port_xmit_data`` / ``port_rcv_data`` do not read (the daemon's own latch test,
``opa_sysfs_classic_data_readable``):

- CN5000 ports must have the latch INFO line ``host_opa <hfi>/<port>: classic sysfs data counters
  unusable; reading the STL PMA over libibumad`` in this run's journal and no ``no umad source``
  WARN (READ_FAILED path); OPA100 ports must have neither.
- No hourly status line may report ``opa_mad_fail_delta`` above 0.
- CN5000 bracket: between two daemon samples,
  ``opapmaquery -o getdatacounters -h <hfi + 1> -p <port> -n <1 << port>`` (opa-basic-tools)
  must read ``port_xmit_data`` / ``port_rcv_data`` (flits) and ``port_xmit_pkts`` /
  ``port_rcv_pkts`` inside [first sample, second sample]; a sentinel sample is a FAIL (the umad
  path emits READ_FAILED on a failed MAD, never 0).

Exit 0 PASS, 1 FAIL, 2 NOT_RUN (no host_opa rows; CN5000 ports without opapmaquery or with output
this parser does not understand). Python 3.7+.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.counter_accuracy import read_snapshot, wait_new_snapshot  # noqa: E402
from lib.sentinel_catalog import sentinel_slug  # noqa: E402

KEYS = ("port_xmit_data", "port_rcv_data", "port_xmit_pkts", "port_rcv_pkts")
QUERY_LABELS = {"Xmit Data": "port_xmit_data", "Rcv Data": "port_rcv_data",
                "Xmit Pkts": "port_xmit_pkts", "Rcv Pkts": "port_rcv_pkts"}
_QUERY_RE = re.compile(r"^\s*(Xmit Data|Rcv Data|Xmit Pkts|Rcv Pkts)\b(.*)$")
_FLITS_RE = re.compile(r"\((\d+) Flits\)")
_INT_RE = re.compile(r"(\d+)")
_MAD_FAIL_RE = re.compile(r"opa_mad_fail_delta=(\d+)")


def latch_line(dev):
    return "host_opa %s: classic sysfs data counters unusable; reading the STL PMA" % dev


def no_umad_line(dev):
    return "host_opa %s: classic sysfs data counters unusable and no umad source" % dev


def parse_opapmaquery(text):
    """{key: count} from ``opapmaquery -o getdatacounters`` output: the ``(N Flits)`` count of the
    data lines, the first integer of the packet lines."""
    out = {}
    for line in (text or "").splitlines():
        m = _QUERY_RE.match(line)
        if not m:
            continue
        key, rest = QUERY_LABELS[m.group(1)], m.group(2)
        num = _FLITS_RE.search(rest) if key.endswith("_data") else _INT_RE.search(rest)
        if num:
            out[key] = int(num.group(1))
    return out


def bracket(dev, a, q, b):
    """Problems unless every KEYS value of the query ``q`` lies in [a, b] (daemon samples)."""
    out = []
    for key in KEYS:
        va, vq, vb = a.get(key), q.get(key), b.get(key)
        bad = [v for v in (va, vb) if v is not None and v < 0]
        if bad:
            out.append("%s %s: daemon sample is sentinel %d (%s), not a value" % (
                dev, key, bad[0], sentinel_slug(-bad[0])))
        elif None in (va, vq, vb):
            out.append("%s %s: missing in the %s"
                       % (dev, key, "query" if vq is None else "samples"))
        elif not va <= vq <= vb:
            out.append("%s %s: opapmaquery %d outside the daemon samples [%d, %d]" % (
                dev, key, vq, va, vb))
    return out


def classic_readable(sys_root, dev):
    hfi, _, port = dev.partition("/")
    base = os.path.join(sys_root, "class", "infiniband", hfi, "ports", port, "counters")
    for key in ("port_xmit_data", "port_rcv_data"):
        try:
            with open(os.path.join(base, key)) as f:
                int(f.read().strip())
        except (OSError, ValueError):
            return False
    return True


def query(tool, dev, timeout=60):
    """(counts, problem) from one opapmaquery run for ``hfi1_<n>/<port>``."""
    hfi, _, port = dev.partition("/")
    idx = re.search(r"(\d+)$", hfi)
    if not idx or not port.isdigit():
        return None, "cannot map %s to opapmaquery -h / -p" % dev
    cmd = [tool, "-o", "getdatacounters", "-h", str(int(idx.group(1)) + 1), "-p", port,
           "-n", hex(1 << int(port))]
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                             universal_newlines=True, check=False).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, "%s: %s" % (" ".join(cmd), exc)
    counts = parse_opapmaquery(out)
    if not counts:
        first = (out.strip().splitlines() or ["no output"])[0][:120]
        return None, "opapmaquery output not understood (%s)" % first
    return counts, None


def stalled(shm, wait_max, when):
    """FAIL line for a bracket wait (``when`` the opapmaquery read) that saw no new sample, with
    each mirror's age: all old is a stalled daemon, a fresh schema only is header collects, a
    fresh fast / full is a sample the reader did not take."""
    now, ages = time.time(), []
    for name in ("fast", "full", "schema"):
        try:
            ages.append("%s %.0f s old" % (name, now - os.stat(os.path.join(shm, name)).st_mtime))
        except OSError:
            ages.append("%s missing" % name)
    return ("FAIL daemon samples did not advance within %g s %s the opapmaquery read "
            "(mirror ages: %s)" % (wait_max, when, ", ".join(ages)))


def check(shm, journal, sys_root, tool, wait_max):
    """(status, lines): status PASS / FAIL / NOT_RUN."""
    snap = read_snapshot(shm)
    rows = (snap or {}).get("rows", {}).get("host_opa", {})
    if not rows:
        return "NOT_RUN", ["no host_opa rows in the debug shm (no Omni-Path port)"]
    problems, notes, cn5000 = [], [], []
    for dev in sorted(rows):
        latched = latch_line(dev) in journal
        if classic_readable(sys_root, dev):
            notes.append("%s: classic sysfs data counters read (OPA100)" % dev)
            if latched or no_umad_line(dev) in journal:
                problems.append("%s: STL PMA latch line on a port whose classic counters read"
                                % dev)
            continue
        cn5000.append(dev)
        if no_umad_line(dev) in journal:
            problems.append("%s: no umad source (READ_FAILED path)" % dev)
        elif not latched:
            problems.append("%s: classic counters unusable but no STL PMA latch line" % dev)
        else:
            notes.append("%s: reads the STL PMA over libibumad" % dev)
    fails = [int(n) for n in _MAD_FAIL_RE.findall(journal)]
    if any(fails):
        problems.append("hourly opa_mad_fail_delta above 0: %s" % fails)
    elif not fails:
        notes.append("no hourly status line yet (opa_mad_fail_delta not seen)")
    if problems or not cn5000:
        return ("FAIL" if problems else "PASS"), notes + ["FAIL %s" % p for p in problems]
    exe = shutil.which(tool) or (tool if os.access(tool, os.X_OK) else None)
    if exe is None:
        return "NOT_RUN", notes + ["opapmaquery not found (%s): no bracket for %s" % (
            tool, ", ".join(cn5000))]
    a = wait_new_snapshot(shm, wait_max)
    if a is None:
        return "FAIL", notes + [stalled(shm, wait_max, "before")]
    got = {}
    for dev in cn5000:
        counts, problem = query(exe, dev)
        if problem:
            return "NOT_RUN", notes + [problem]
        got[dev] = counts
    b = wait_new_snapshot(shm, wait_max, after_ts=a["ts"])
    if b is None:
        return "FAIL", notes + [stalled(shm, wait_max, "after")]
    for dev in cn5000:
        problems += bracket(dev, a["rows"].get("host_opa", {}).get(dev, {}), got[dev],
                            b["rows"].get("host_opa", {}).get(dev, {}))
    for dev in cn5000:
        if not any(p.startswith(dev + " ") for p in problems):
            notes.append("%s: opapmaquery %s inside the daemon samples" % (
                dev, " ".join("%s=%d" % kv for kv in sorted(got[dev].items()))))
    return ("FAIL" if problems else "PASS"), notes + ["FAIL %s" % p for p in problems]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--shm", required=True)
    p.add_argument("--journal", required=True, help="daemon journal of this run (hourly lines)")
    p.add_argument("--sys-root", default="/sys")
    p.add_argument("--opapmaquery", default="opapmaquery")
    p.add_argument("--wait-max", type=float, default=150.0)
    args = p.parse_args(argv)
    try:
        with open(args.journal) as f:
            journal = f.read()
    except OSError:
        journal = ""
    status, lines = check(args.shm, journal, args.sys_root, args.opapmaquery, args.wait_max)
    for line in lines:
        print(line if line.startswith("FAIL ") else "NOTE opa_pma %s" % line)
    print("opa_pma: %s" % status)
    return {"PASS": 0, "FAIL": 1}.get(status, 2)


if __name__ == "__main__":
    sys.exit(main())

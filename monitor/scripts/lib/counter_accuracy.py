#!/usr/bin/env python3
"""Counter accuracy: the installed DEBUG daemon's own counter deltas against known loads.

Driven by ``canary_counter_check.sh --accuracy`` (the counter-accuracy layer of
``rpm_debug_shm_verify.sh``). One *window* is two snapshots of the DEBUG ``/dev/shm`` mirrors
(the newer of ``fast`` and ``full``; first non-blank line is the header) with a bounded load
between them; the second snapshot is the first sample written after the load ended, so the
daemon delta covers the whole load. Checks per window (``WINDOW_CHECKS``):

- memory: read / write kernel exact bytes vs ``dram_cas_*`` (64 B) + ``hbm_cas_*`` (32 B) on the
  Intel IMC / HBM rows, AMD ``chan<N>`` row counts (64 B; Rome / Milan DF beats, read + write
  combined; Genoa / Turin UMC read / write CAS, or DF beats without amd_umc) or the
  Grace SCF ``dram_cas_*`` (64 B), summed over every row; on Grace the ``scf0`` share of a
  socket-0 pinned read (x86 rows sum every socket, so there is no per-socket row);
- FLOPs: GEMM exact FLOPs vs the weighted total ``fp_ops_retired`` (Intel and AMD; the Intel
  ``fp_arith_inst_retired_*`` lane-weighted sum must agree with it when the lanes are measured,
  and a daemon without an Intel total falls back to the lanes; Zen5 splits DP with
  ``amd_fp_dp_ops``) or the Grace ``arm_fp_*_spec`` operation count (flops per op must not
  exceed the 128-bit SVE FMA ceiling);
- instructions: ``instr_retired`` (``instr_retired_any``) vs ``perf stat -a instructions`` over
  its own short dp window (``gemm-instr``). perf holds a general counter, and over a rotated FLOP
  window (Intel reduced G 3: 1200 s at 30 s) the daemon would read it as another PMU user: past
  ``pmu_contention_window`` collects its gate publishes PMU_CONTENDED on the FLOP totals that
  window judges and re-plans its groups. ``instr_retired`` is always on, so this window keeps the
  requested seconds (20 s, against the 300 s of 10 collects at 30 s);
- energy (x86): ``pkg_energy`` / ``dram_energy`` (mJ, mod 2^32) vs powercap ``energy_uj``
  (package-N zones, dram subzones) chained over reads every POWERCAP_POLL_S seconds of the load,
  each step mod max_energy_range_uj + 1; a step long enough for a second wrap at
  POWERCAP_MAX_ZONE_W is NOT_RUN (an SPR package range of 262 kJ wraps every ~750 s at 350 W).

Self-rotated keys (schema option ``G=<n>``, banner ``$cpu_counter_mode <effective> <requested>
rotated <G>``): a key's perf group counts one collect in n and the daemon scales that collect by
the wall time since the group last counted, so a steady load of L seconds reads within about
(n - 1) x interval / L of its total. ``load-seconds`` sizes each window's load from the live G and
the measured sample interval so that error stays at ROTATION_ERROR, and each window end that
reads ROTATED_OUT takes that key's value from the next idle collects (at most n - 1). A rotated
key is judged only when the load ran that long; a shorter load (cut short, unknown interval) is
NOT_RUN with the reason.

A missing source (no PMU, a sentinel, no powercap, no perf, a load that cannot run) is NOT_RUN
with the reason, never PASS. A daemon whose ``fast`` payload stops advancing is FAIL. Results go
to a TSV (name, status, ratio, reason) that ``correctness_summary.py`` folds into the per-node
campaign JSON. Python 3.6 compatible (EL8 system python3).
"""

import argparse
import copy
import glob
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time

# Accepted daemon / reference ratio per check family.
TOLERANCES = {
    "flops": (0.90, 1.10),
    "instructions": (0.95, 1.05),
    "memory": (0.75, 1.50),
    "energy": (0.95, 1.05),
    "socket0_share": (0.75, 1.00),
}
# Grace: GEMM FLOPs per arm_fp_*_spec operation must not exceed one 128-bit SVE FMA (1% slack).
GRACE_FLOPS_PER_OP_CEILING = {"dp": 4, "sp": 8, "hp": 16}
GRACE_CEILING_SLACK = 1.01

INTEL_FP_WEIGHTS = {
    "dp": {
        "fp_arith_inst_retired_scalar_double": 1,
        "fp_arith_inst_retired_128b_packed_double": 2,
        "fp_arith_inst_retired_256b_packed_double": 4,
        "fp_arith_inst_retired_512b_packed_double": 8,
    },
    "sp": {
        "fp_arith_inst_retired_scalar_single": 1,
        "fp_arith_inst_retired_128b_packed_single": 4,
        "fp_arith_inst_retired_256b_packed_single": 8,
        "fp_arith_inst_retired_512b_packed_single": 16,
    },
}

# (type prefix, {"read": ((key, bytes per count), ...), "write": ...}). Rows whose key carries a
# STRUCTURAL code in both snapshots are left out of the sum.
MEMORY_SOURCES = (
    ("intel_x86_uncore_imc_", {"read": (("dram_cas_reads", 64), ("hbm_cas_reads", 32)),
                               "write": (("dram_cas_writes", 64), ("hbm_cas_writes", 32))}),
    ("amd_x86_uncore_df_", {"read": (("dram_data_beats", 64), ("dram_read_beats", 64)),
                            "write": (("dram_write_beats", 64),)}),
    ("arm_aarch64_imc", {"read": (("dram_cas_reads", 64),), "write": (("dram_cas_writes", 64),)}),
)
RAPL_TYPES = ("intel_x86_rapl", "amd_x86_rapl")
# Accepted rotation error of a self-rotated key over one window: the load lasts
# (G - 1) x sample interval / ROTATION_ERROR seconds (600 s at G 2 and 30 s).
ROTATION_ERROR = 0.05
# Powercap read cadence during a load window, and the zone power above which a step between two
# reads could hold a second wrap of max_energy_range_uj (above any package or DRAM zone shipped).
POWERCAP_POLL_S = 5.0
POWERCAP_MAX_ZONE_W = 1000
ROTATED_OUT = 14
MIRRORS = ("fast", "full")
# Least share of their enabled time the daemon's core counters must run for instr_retired to be
# compared with perf -a. The window's own perf group can at most halve it (the two take turns on
# the counters); GB200 under nvidia-powerd ran 7%, and the collects where they never ran add
# nothing (NOT_SCHEDULED).
MIN_RUNNING_SHARE = 0.40
# perf stat -a for the instructions oracle: one count per CPU (-A) per second (-I 1000), each
# scaled by its own enabled / running. One aggregate count scaled by the window's totals reads
# low when perf's share differs between the load and the idle rest of the window or between the
# loaded and the idle socket (c492-081 SKX full beside vnfs-collector: perf -a 2.697e12 against
# 3.042e12 in the reduced pass, daemon 3.033e12 in both at equal GEMM GFLOP/s).
PERF_STAT_ARGS = ("stat", "-a", "-A", "-I", "1000", "-x,", "-e", "instructions")

# host_cpu_hw keys the GEMM windows judge (FLOPs, Intel lanes, instructions).
INSTR_KEYS = ("instr_retired", "instr_retired_any")
GEMM_KEYS = ("fp_ops_retired", "amd_fp_dp_ops", "arm_fp_dp_spec", "arm_fp_sp_spec",
             "arm_fp_hp_spec", "instr_retired", "instr_retired_any")
NOT_BUILT = 10
NOT_PRESENT = 2
STRUCTURAL = {NOT_BUILT: "NOT_BUILT", NOT_PRESENT: "NOT_PRESENT"}

COUNTER_CHECKS = ("mem_read", "mem_write", "mem_socket0", "flops_dp", "flops_sp",
                  "instructions", "energy_pkg", "energy_dram")
WINDOW_CHECKS = {
    "memory-read": ("mem_read", "mem_socket0"),
    "memory-write": ("mem_write",),
    "gemm-dp": ("flops_dp", "energy_pkg", "energy_dram"),
    "gemm-sp": ("flops_sp",),
    "gemm-instr": ("instructions",),
}
_ORACLE = {
    "memory-read": re.compile(r"total_bytes_read=(\d+)"),
    "memory-write": re.compile(r"total_bytes_written=(\d+)"),
    "gemm-dp": re.compile(r"done total_flops=(\d+)"),
    "gemm-sp": re.compile(r"done total_flops=(\d+)"),
    "gemm-instr": re.compile(r"done total_flops=(\d+)"),
}
_ZONE_RE = re.compile(r"^intel-rapl:\d+(:\d+)?$")
STATUSES = ("PASS", "FAIL", "NOT_RUN", "SKIP")


def result(name, status, ratio=None, reason=""):
    return {"name": name, "status": status, "ratio": ratio, "reason": reason}


def within(family, ratio):
    lo, hi = TOLERANCES[family]
    return ratio is not None and lo <= ratio <= hi


def _limit(family):
    return "limit %g-%g" % TOLERANCES[family]


def _ratio_result(name, family, num, den, detail):
    ratio = float(num) / den
    status = "PASS" if within(family, ratio) else "FAIL"
    return result(name, status, ratio, "%s; ratio %.4f, %s" % (detail, ratio, _limit(family)))



def parse_schema(text):
    """{type: [(key, width, slow, groups)]} from the ``!type key,flags ...`` lines; groups is the
    ``G=<n>`` of a self-rotated key, else 1."""
    schema = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("!"):
            continue
        fields = line[1:].split()
        if len(fields) < 2:
            continue
        keys = []
        for tok in fields[1:]:
            parts = tok.split(",")
            width, slow, groups = 64, False, 1
            for opt in parts[1:]:
                if opt.startswith("W=") and opt[2:].isdigit():
                    width = int(opt[2:])
                elif opt.startswith("G=") and opt[2:].isdigit():
                    groups = max(int(opt[2:]), 1)
                elif opt == "R=S":
                    slow = True
            keys.append((parts[0], width, slow, groups))
        schema[fields[0]] = keys
    return schema


def parse_sample(text, schema):
    """(header ts, {type: {dev: {key: int}}}); a sentinel ``-n`` stays a negative int."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None, {}
    try:
        ts = float(lines[0].split()[0])
    except ValueError:
        ts = None
    rows = {}
    for line in lines[1:]:
        tok = line.split()
        if len(tok) < 3 or tok[0] not in schema:
            continue
        keys = schema[tok[0]]
        if tok[2] in ("@fast", "@full"):
            values = tok[3:]
            if tok[2] == "@fast":
                keys = [k for k in keys if not k[2]]
        else:
            values = tok[2:]
        row = rows.setdefault(tok[0], {}).setdefault(tok[1], {})
        for (key, _, _, _), val in zip(keys, values):
            try:
                row[key] = int(val)
            except ValueError:
                continue
    return ts, rows


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


# ``$cpu_counter_mode`` values older daemons printed, and the current name of each.
MODE_ALIASES = {"fit": "reduced"}  # legacy-fit


def cpu_counter_banner(schema_text):
    """(effective mode, core rotation groups G) from ``$cpu_counter_mode <eff> <req> [rotated
    <G>]`` (G 1 without the rotated token; archived values read through MODE_ALIASES), or
    (None, None) without a well-formed banner line."""
    for line in schema_text.splitlines():
        f = line.split()
        if f[:1] != ["$cpu_counter_mode"]:
            continue
        if len(f) == 3:
            return MODE_ALIASES.get(f[1], f[1]), 1
        if len(f) == 5 and f[3] == "rotated" and f[4].isdigit():
            return MODE_ALIASES.get(f[1], f[1]), max(int(f[4]), 1)
    return None, None


def _header_ts(text):
    for line in (text or "").splitlines():
        if line.strip():
            try:
                return float(line.split()[0])
            except ValueError:
                return None
    return None


def _newest_sample(shm_dir):
    """Text of the newer of the ``fast`` and ``full`` mirrors (each collect writes one of them,
    so reading one would skip the collects of the other), or None."""
    best, best_ts = None, None
    for name in MIRRORS:
        text = _read(os.path.join(shm_dir, name))
        ts = _header_ts(text)
        if ts is not None and (best_ts is None or ts > best_ts):
            best, best_ts = text, ts
    return best


def read_snapshot(shm_dir, powercap_root=None):
    """Snapshot of the newest sample (+ powercap read right after), or None when unreadable."""
    sample = _newest_sample(shm_dir)
    schema_text = _read(os.path.join(shm_dir, "schema"))
    if sample is None or schema_text is None:
        return None
    mode, rotated = cpu_counter_banner(schema_text)
    schema = parse_schema(schema_text)
    ts, rows = parse_sample(sample, schema)
    if ts is None:
        return None
    return {
        "ts": ts,
        "wall": time.time(),
        "rows": rows,
        "widths": {t: {k: w for k, w, _, _ in keys} for t, keys in schema.items()},
        "groups": {t: {k: g for k, _, _, g in keys if g > 1} for t, keys in schema.items()},
        "powercap": read_powercap(powercap_root) if powercap_root else None,
        "mode": mode,
        "rotated": rotated,
    }


def _sample_ts(shm_dir):
    """Header timestamp of the newest sample, or None."""
    return _header_ts(_newest_sample(shm_dir))


def wait_new_snapshot(shm_dir, wait_max, powercap_root=None, after_ts=None, poll=0.2):
    """First snapshot whose header ts differs from ``after_ts`` (default: the current one)."""
    ref = _sample_ts(shm_dir) if after_ts is None else after_ts
    deadline = time.time() + wait_max
    while time.time() < deadline:
        ts = _sample_ts(shm_dir)
        if ts is not None and ts != ref:
            snap = read_snapshot(shm_dir, powercap_root)
            if snap is not None and snap["ts"] != ref:
                return snap
        time.sleep(poll)
    return None


def rotation_seconds(groups, interval, error=ROTATION_ERROR):
    """Load seconds after which a key rotated in ``groups`` perf groups at ``interval`` s per
    collect reads within ``error`` of its total: (groups - 1) x interval / error."""
    return int(math.ceil((groups - 1) * interval / error))


def window_groups(snap, kind):
    """Largest G=<n> of the keys a window of ``kind`` judges (1: nothing rotates)."""
    g = 1
    for t, keys in snap.get("groups", {}).items():
        if kind.startswith("memory-"):
            wanted = any(t.startswith(prefix) for prefix, _ in MEMORY_SOURCES)
        else:
            wanted = t == "host_cpu_hw"
        for key, n in keys.items():
            if kind == "gemm-instr":
                wanted = wanted and key in INSTR_KEYS
            if wanted and (kind.startswith("memory-") or key in GEMM_KEYS
                           or key.startswith("fp_arith_inst_retired_")):
                g = max(g, n)
    return g


def measure_interval(shm_dir, wait_max, samples=3):
    """Sample interval: the smallest gap between ``samples`` + 1 consecutive new samples (a
    capture may miss one), or None when the daemon stops writing."""
    stamps = [_sample_ts(shm_dir)]
    for _ in range(samples):
        snap = wait_new_snapshot(shm_dir, wait_max, after_ts=stamps[-1])
        if snap is None:
            return None
        stamps.append(snap["ts"])
    gaps = [b - a for a, b in zip(stamps, stamps[1:]) if a is not None and b > a]
    return min(gaps) if gaps else None


def _rotated_out_cells(snap):
    return [(t, d, k) for t, keys in snap.get("groups", {}).items() for k in keys
            for d, row in snap["rows"].get(t, {}).items() if row.get(k) == -ROTATED_OUT]


def _merged(snaps, keep_last):
    """The base snapshot (first, or last with ``keep_last``) with each ROTATED_OUT cell of a
    rotated key taken from the nearest other snapshot that has a value."""
    base = copy.deepcopy(snaps[-1] if keep_last else snaps[0])
    for other in (reversed(snaps[:-1]) if keep_last else snaps[1:]):
        for t, d, k in _rotated_out_cells(base):
            v = other["rows"].get(t, {}).get(d, {}).get(k)
            if v is not None and v >= 0:
                base["rows"][t][d][k] = v
    return base


def settle(first, shm_dir, wait_max, powercap_root=None, keep_last=False):
    """``first`` with each ROTATED_OUT cell of a rotated key filled from the next collects (at
    most G - 1 of them, idle around the load). ``keep_last`` (the window start, right before the
    load): the latest snapshot is the base and the earlier ones fill it."""
    snaps = [first]
    extra = max([n for keys in first.get("groups", {}).values() for n in keys.values()] or [1]) - 1
    while True:
        base = _merged(snaps, keep_last)
        if extra <= 0 or not _rotated_out_cells(base):
            return base
        nxt = wait_new_snapshot(shm_dir, wait_max, powercap_root, after_ts=snaps[-1]["ts"])
        if nxt is None:
            return base
        snaps.append(nxt)
        extra -= 1


def load_seconds(shm_dir, kind, seconds, wait_max, error=ROTATION_ERROR):
    """``<load seconds> <interval> <G>`` for a window of ``kind``: ``seconds`` when nothing it
    judges rotates, else at least rotation_seconds for the largest G at the measured sample
    interval (``-`` when the interval could not be measured: the load keeps ``seconds`` and
    evaluate reports the rotated keys NOT_RUN). Mirrors a restart removed are awaited (wait_max)."""
    snap = read_snapshot(shm_dir) or wait_new_snapshot(shm_dir, wait_max)
    groups = window_groups(snap, kind) if snap is not None else 1
    if groups <= 1:
        return "%d - 1" % seconds
    interval = measure_interval(shm_dir, wait_max)
    if interval is None:
        return "%d - %d" % (seconds, groups)
    return "%d %g %d" % (max(seconds, rotation_seconds(groups, interval, error)), interval, groups)


def read_powercap(root):
    """{zone: {name, energy_uj, max_uj}} for intel-rapl:N[:M] zones; None when none readable."""
    zones = {}
    for path in sorted(glob.glob(os.path.join(root, "intel-rapl:*"))):
        zone = os.path.basename(path)
        if not _ZONE_RE.match(zone):
            continue
        name, uj, mx = (_read(os.path.join(path, f)) for f in
                        ("name", "energy_uj", "max_energy_range_uj"))
        try:
            zones[zone] = {"name": name.strip(), "energy_uj": int(uj), "max_uj": int(mx)}
        except (AttributeError, ValueError):
            continue
    return zones or None



def sum_delta(a, b, type_name, key, skip=()):
    """(sum over rows of the mod-2^W delta, None) or (None, problem); rows in @skip are left out.
    A self-rotated key (schema ``G=<n>`` in either snapshot) is a problem: one window of a few
    collects cannot judge it."""
    rows_b = b["rows"].get(type_name)
    if not rows_b:
        return None, "no %s rows" % type_name
    groups = max(s.get("groups", {}).get(type_name, {}).get(key, 1) for s in (a, b))
    if groups > 1:
        rot = b.get("rotation") or {}
        interval, load_s = rot.get("interval"), rot.get("load_s")
        error = rot.get("error") or ROTATION_ERROR
        if interval is None or load_s is None:
            return None, ("%s %s is self-rotated (G=%d, cpu_counter_mode %s rotated %s) and the "
                          "sample interval was not measured, so the load could not be sized"
                          % (type_name, key, groups, b.get("mode"), b.get("rotated")))
        need = rotation_seconds(groups, interval, error)
        if load_s + 1 < need:
            return None, ("%s %s is self-rotated (G=%d at %g s per collect): the load ran %d s, "
                          "a rotation error within %g needs >= %d s"
                          % (type_name, key, groups, interval, load_s, error, need))
    rows_a = a["rows"].get(type_name, {})
    width = b["widths"].get(type_name, {}).get(key, 64)
    total = 0
    for dev in sorted(set(rows_b) - set(skip)):
        vb = rows_b[dev].get(key)
        va = rows_a.get(dev, {}).get(key)
        if vb is None or va is None:
            return None, "%s %s %s missing in the %s snapshot" % (
                type_name, dev, key, "first" if va is None else "second")
        if va < 0 or vb < 0:
            return None, "%s %s %s emitted sentinel %d" % (type_name, dev, key, min(va, vb))
        total += (vb - va) % (1 << width)
    return total, None



def _memory_bytes(a, b, types, kernel):
    """(bytes, notes, None) over every matching row and key, or (None, None, problem)."""
    total, notes, used = 0, [], 0
    structural = tuple(-c for c in STRUCTURAL)
    for t, src in types:
        rows_a, rows_b = a["rows"].get(t, {}), b["rows"][t]
        for key, scale in src[kernel]:
            if key not in b["widths"].get(t, {}) or all(r.get(key) is None for r in rows_b.values()):
                continue
            skip = {d for d, r in rows_b.items()
                    if r.get(key) in structural and rows_a.get(d, {}).get(key) in structural}
            if skip:
                code = "/".join(sorted({STRUCTURAL[-rows_b[d][key]] for d in skip}))
                if len(skip) == len(rows_b):
                    notes.append("%s %s %s, excluded" % (t, key, code))
                    continue
                notes.append("%s %s: %d row(s) %s, excluded" % (t, key, len(skip), code))
            d, problem = sum_delta(a, b, t, key, skip)
            if problem:
                return None, None, problem
            total += d * scale
            used += 1
    if not used:
        return None, None, "no counted %s key (%s)" % (kernel, "; ".join(notes) or "none in schema")
    return total, notes, None


def _scf0_share(a, b, kernel):
    """scf0 bytes / all scf bytes, or None when the payload has no SCF rows."""
    t = "arm_aarch64_imc"
    rows = b["rows"].get(t)
    if not rows or "scf0" not in rows:
        return None
    src = dict(MEMORY_SOURCES)[t]
    total, _, problem = _memory_bytes(a, b, [(t, src)], kernel)
    if problem or not total:
        return None
    s0 = 0
    for key, scale in src[kernel]:
        va = a["rows"].get(t, {}).get("scf0", {}).get(key, 0)
        s0 += ((rows["scf0"].get(key, 0) - va) % (1 << b["widths"][t].get(key, 64))) * scale
    return float(s0) / total


def check_memory(a, b, kernel, oracle_bytes):
    """Memory-controller bytes vs the load's exact bytes; read also yields mem_socket0."""
    name = "mem_" + kernel
    types = [(t, src) for t in sorted(b["rows"]) for prefix, src in MEMORY_SOURCES
             if t.startswith(prefix)]
    if not types:
        main = result(name, "NOT_RUN", reason="no memory-controller type in the fast payload")
    elif oracle_bytes is None or oracle_bytes <= 0:
        main = result(name, "NOT_RUN", reason="load printed no exact byte total")
    else:
        total, notes, problem = _memory_bytes(a, b, types, kernel)
        if problem:
            main = result(name, "NOT_RUN", reason=problem)
        else:
            detail = "daemon %.4g B over %s / load %.4g B" % (
                total, ",".join(t for t, _ in types), oracle_bytes)
            if notes:
                detail += " (" + "; ".join(notes) + ")"
            main = _ratio_result(name, "memory", total, oracle_bytes, detail)
    if kernel != "read":
        return [main]
    share = _scf0_share(a, b, kernel) if main["status"] in ("PASS", "FAIL") else None
    if share is not None:
        status = "PASS" if within("socket0_share", share) else "FAIL"
        s0 = result("mem_socket0", status, share, "scf0 carries %.1f%% of the socket-0 pinned "
                    "read; %s" % (100 * share, _limit("socket0_share")))
    elif main["status"] in ("PASS", "FAIL"):
        s0 = result("mem_socket0", "NOT_RUN",
                    reason="x86 uncore rows sum every socket (no per-socket row)")
    else:
        s0 = result("mem_socket0", "NOT_RUN", reason=main["reason"])
    return [main, s0]


def _weighted(a, b, weights):
    total = 0
    for key, w in sorted(weights.items()):
        d, problem = sum_delta(a, b, "host_cpu_hw", key)
        if problem:
            return None, problem
        total += d * w
    return total, None


def _intel_flops(a, b, name, precision, oracle_flops):
    """fp_ops_retired (FLOPs of every width and precision) vs the GEMM. When the per-width keys are
    measured (none self-rotated), their lane-weighted sum must match that total; a daemon that has
    no Intel total (key absent, NOT_PRESENT or NOT_BUILT) is judged on the lanes alone."""
    rows = b["rows"].get("host_cpu_hw", {}).values()
    if all(r.get("fp_ops_retired") in (None, -NOT_PRESENT, -NOT_BUILT) for r in rows):
        flops, problem = _weighted(a, b, INTEL_FP_WEIGHTS[precision])
        if problem:
            return result(name, "NOT_RUN", reason=problem)
        how = "fp_arith_inst_retired_*_%s lane-weighted" % ("double" if precision == "dp" else "single")
        return _ratio_result(name, "flops", flops, oracle_flops,
                             "daemon %.4g FLOPs (%s) / GEMM %.4g" % (flops, how, oracle_flops))
    total, problem = sum_delta(a, b, "host_cpu_hw", "fp_ops_retired")
    if problem:
        return result(name, "NOT_RUN", reason=problem)
    r = _ratio_result(name, "flops", total, oracle_flops,
                      "daemon %.4g FLOPs (fp_ops_retired weighted total) / GEMM %.4g"
                      % (total, oracle_flops))
    if not total:
        return r
    lanes, lane_problem = _weighted(a, b, dict(INTEL_FP_WEIGHTS["dp"], **INTEL_FP_WEIGHTS["sp"]))
    if lane_problem:
        r["reason"] += "; lane sum not checked: %s" % lane_problem
        return r
    agree = float(lanes) / total
    r["reason"] += "; lane sum %.4g / total, ratio %.4f" % (lanes, agree)
    if not within("flops", agree):
        r["status"] = "FAIL"
        r["reason"] += " outside %s" % _limit("flops")
    return r


def check_flops(a, b, precision, oracle_flops, arch_class):
    name = "flops_" + precision
    if arch_class not in ("intel", "amd", "grace"):
        return result(name, "NOT_RUN",
                      reason="no FP counter mapping for arch class %s" % arch_class)
    if oracle_flops is None or oracle_flops <= 0:
        return result(name, "NOT_RUN", reason="GEMM printed no done total_flops line")
    if arch_class == "grace":
        key = "arm_fp_%s_spec" % precision
        ops, problem = sum_delta(a, b, "host_cpu_hw", key)
        if problem:
            return result(name, "NOT_RUN", reason=problem)
        ceil = GRACE_FLOPS_PER_OP_CEILING[precision]
        if ops == 0:
            return result(name, "FAIL", reason="%s counted 0 under the GEMM" % key)
        fpo = float(oracle_flops) / ops
        status = "PASS" if fpo <= ceil * GRACE_CEILING_SLACK else "FAIL"
        return result(name, status, fpo, "GEMM %.4g FLOPs / %s %.4g ops = %.3f flops per op, "
                      "ceiling %d (above it the count reads low)"
                      % (oracle_flops, key, ops, fpo, ceil))
    if arch_class == "intel":
        return _intel_flops(a, b, name, precision, oracle_flops)
    total, problem = sum_delta(a, b, "host_cpu_hw", "fp_ops_retired")
    dp, dp_problem = sum_delta(a, b, "host_cpu_hw", "amd_fp_dp_ops")
    if dp_problem:
        flops, how = total, "fp_ops_retired total (no precision split: %s)" % dp_problem
    elif precision == "dp":
        flops, how = dp, "amd_fp_dp_ops"
    else:
        flops = None if total is None else total - dp
        how = "fp_ops_retired - amd_fp_dp_ops"
    if problem:
        return result(name, "NOT_RUN", reason=problem)
    return _ratio_result(name, "flops", flops, oracle_flops,
                         "daemon %.4g FLOPs (%s) / GEMM %.4g" % (flops, how, oracle_flops))


def _perf_count(text, event="instructions"):
    """(count, share, unit, None) or (None, None, None, problem) from perf -x, output: the sum
    of every line whose event field contains ``event`` (each already scaled by perf; with -I / -A
    one per CPU per interval, the count two fields before the event; an uncore event name such
    as ``cmem_rd_data`` sums every PMU), perf's running share of its enabled time (None when no
    line gives one) and the unit perf applied ("" when none)."""
    count, run, enabled = 0.0, 0.0, 0.0
    lines, unit = 0, ""
    for line in text.splitlines():
        f = line.split(",")
        ev = next((i for i, x in enumerate(f) if event in x), -1)
        if ev < 2:
            continue
        try:
            count += float(f[ev - 2])
        except ValueError:
            return None, None, None, "perf %s: %s" % (event, f[ev - 2])
        lines += 1
        unit = unit or f[ev - 1]
        try:
            r, pct = float(f[ev + 1]), float(f[ev + 2])
        except (IndexError, ValueError):
            continue
        if pct > 0:
            run += r
            enabled += r * 100.0 / pct
    if not lines:
        return None, None, None, "perf printed no %s line" % event
    return count, (run / enabled if enabled else None), unit, None


def perf_rates(text, events, seconds):
    """One ``<rate|NA> <running %|NA> <unit|->`` line per event (canary_counter_check.sh's perf
    oracles) and the problems that made an event NA."""
    lines, problems = [], []
    for event in events:
        count, share, unit, problem = _perf_count(text, event)
        if problem:
            problems.append(problem)
            lines.append("NA NA -")
            continue
        lines.append("%.6g %s %s" % (count / seconds,
                                     "NA" if share is None else "%.2f" % (100.0 * share),
                                     unit or "-"))
    return lines, problems


def perf_event_holders(proc_root="/proc", skip_comms=("hpcperfstatsd",)):
    """``comm(pid)`` of each process other than the daemon that holds perf_event fds."""
    out = []
    for pid in sorted((p for p in os.listdir(proc_root) if p.isdigit()), key=int):
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            held = any(os.readlink(os.path.join(fd_dir, fd)) == "anon_inode:[perf_event]"
                       for fd in os.listdir(fd_dir))
        except OSError:
            continue
        comm = (_read(os.path.join(proc_root, pid, "comm")) or "?").strip()
        if held and comm not in skip_comms:
            out.append("%s(%s)" % (comm, pid))
    return out


def check_instructions(a, b, perf, holders=None):
    name = "instructions"
    if not perf:
        return result(name, "NOT_RUN", reason="perf was not run for this window")
    if perf.get("error"):
        return result(name, "NOT_RUN", reason=perf["error"])
    count, perf_share, _, problem = _perf_count(perf.get("output", ""))
    if problem or not count:
        return result(name, "NOT_RUN", reason=problem or "perf counted 0 instructions")
    # Another perf_event holder leaves the daemon's counters part of their enabled time (D6 keys).
    run, _ = sum_delta(a, b, "host_cpu_hw", "pmu_running_time")
    enabled, _ = sum_delta(a, b, "host_cpu_hw", "pmu_enabled_time")
    share = "; daemon counters ran %.1f%% of their enabled time" % (100.0 * run / enabled) \
        if run is not None and enabled else ""
    perf_note = "; perf -a ran %.1f%% of its enabled time" % (100.0 * perf_share) \
        if perf_share is not None and perf_share < 1.0 else ""
    if share and run < MIN_RUNNING_SHARE * enabled:
        return result(name, "NOT_RUN", reason=(
            "%s, under %d%%: another perf_event holder takes the core counters (%s), and the "
            "collects where they never ran count nothing, so the daemon does not compare with "
            "perf -a" % (share[2:], 100 * MIN_RUNNING_SHARE,
                         ", ".join(holders) if holders else "no other holder found at the "
                         "window start")))
    for key in INSTR_KEYS:
        mine, problem = sum_delta(a, b, "host_cpu_hw", key)
        if not problem:
            return _ratio_result(name, "instructions", mine, count,
                                 "daemon %s %.4g / perf -a %.4g%s%s"
                                 % (key, mine, count, share, perf_note))
    return result(name, "NOT_RUN", reason=problem)


def _powercap_delta(a, b, want):
    """(uJ over the zones ``want`` picks, None) or (None, problem): each zone chained from the
    window start through the load's reads (``b["powercap_reads"]``) to the window end, one wrap
    at most per step; a step long enough for two wraps at POWERCAP_MAX_ZONE_W is a problem."""
    za, zb = a.get("powercap") or {}, b.get("powercap") or {}
    reads = ([(a["wall"], za)] + [(r["t"], r["zones"] or {}) for r in b.get("powercap_reads") or ()]
             + [(b["wall"], zb)])
    total, n = 0, 0
    for zone in sorted(zb):
        if not want(zone, zb[zone]["name"]) or zone not in za:
            continue
        chain = [(t, zones[zone]) for t, zones in reads if zone in zones]
        for (t0, z0), (t1, z1) in zip(chain, chain[1:]):
            d, span = z1["energy_uj"] - z0["energy_uj"], z1["max_uj"] + 1
            if z1["max_uj"] > 0:
                if (t1 - t0) * POWERCAP_MAX_ZONE_W * 1e6 > span:
                    return None, ("powercap %s reads %.0f s apart: at %d W the zone can wrap more "
                                  "than once in its %d uJ range"
                                  % (zone, t1 - t0, POWERCAP_MAX_ZONE_W, span))
                d %= span
            elif d < 0:
                return None, "powercap %s went backwards with no max_energy_range_uj" % zone
            total += d
        n += 1
    return (total, None) if n else (None, "no readable powercap zone")


def _package_zone(zone, label):
    return zone.count(":") == 1 and label.startswith("package-")


def _dram_zone(_zone, label):
    return label == "dram"


def check_energy(a, b):
    out = []
    rapl = [t for t in RAPL_TYPES if t in b["rows"]]
    for name, key, want in (("energy_pkg", "pkg_energy", _package_zone),
                            ("energy_dram", "dram_energy", _dram_zone)):
        if not rapl:
            out.append(result(name, "NOT_RUN",
                              reason="no RAPL type in the fast payload (x86 only)"))
            continue
        if key not in b["widths"].get(rapl[0], {}):
            out.append(result(name, "NOT_RUN", reason="%s has no %s key" % (rapl[0], key)))
            continue
        mj, problem = sum_delta(a, b, rapl[0], key)
        if problem:
            out.append(result(name, "NOT_RUN", reason=problem))
            continue
        if not (a.get("powercap") and b.get("powercap")):
            out.append(result(name, "NOT_RUN", reason="powercap energy_uj not readable"))
            continue
        uj, problem = _powercap_delta(a, b, want)
        if problem or not uj:
            out.append(result(name, "NOT_RUN", reason=problem or "powercap delta 0"))
            continue
        out.append(_ratio_result(name, "energy", mj * 1000.0, uj,
                                 "daemon %s %.4g mJ / powercap %.4g uJ" % (key, mj, uj)))
    return out


def oracle_from_log(text, kind):
    found = _ORACLE[kind].findall(text or "")
    return int(found[-1]) if found else None


def evaluate_window(w, kind, arch_class):
    names = WINDOW_CHECKS[kind]
    if w is None:
        return [result(n, "NOT_RUN", reason="window did not finish (killed or timed out)")
                for n in names]
    if w.get("error"):
        return [result(n, w.get("error_status", "NOT_RUN"), reason=w["error"]) for n in names]
    a, b, load = w["a"], dict(w["b"]), w.get("load") or {}
    b["rotation"] = {"interval": w.get("interval"), "load_s": load.get("seconds"),
                     "error": w.get("rotation_error")}
    b["powercap_reads"] = w.get("powercap_reads")
    oracle = oracle_from_log(load.get("log_tail", ""), kind)
    if kind.startswith("memory-"):
        out = check_memory(a, b, kind.split("-")[1], oracle)
    elif kind == "gemm-instr":
        out = [check_instructions(a, b, w.get("perf"), w.get("holders"))]
    else:
        out = [check_flops(a, b, kind.split("-")[1], oracle, arch_class)]
        if kind == "gemm-dp":
            out.extend(check_energy(a, b))
    if oracle is None:
        last = (load.get("log_tail", "").strip().splitlines() or ["none"])[-1][:200]
        why = "load exit %s%s; last line: %s" % (
            load.get("rc"), " (timed out)" if load.get("timed_out") else "", last)
        for r in out:
            if r["status"] == "NOT_RUN" and "printed no" in r["reason"]:
                r["reason"] += " (%s)" % why
    return out



def _child_setup():
    os.setsid()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _spawn(cmd, out):
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            preexec_fn=_child_setup)


def _stop(proc, sig=signal.SIGTERM, grace=5):
    """Signal the child's process group, then SIGKILL it after ``grace`` seconds."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, sig)
        proc.wait(timeout=grace)
    except (OSError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()


def run_window(shm, out, cmd, wait_max, load_timeout, log, perf=None, powercap=None,
               interval=None, error=ROTATION_ERROR, powercap_poll=POWERCAP_POLL_S):
    """Snapshot, run ``cmd`` (bounded; perf -a alongside; powercap read every ``powercap_poll``
    s into ``powercap_reads``), snapshot after it; JSON to ``out``.
    Both ends are settled (``settle``) so a self-rotated key has a value; ``interval`` (the
    measured sample interval) and ``error`` go with the window for evaluate to judge it."""
    w = {"a": None, "b": None, "load": None, "perf": None, "error": None,
         "interval": interval, "rotation_error": error, "powercap_reads": []}
    procs = []

    def _term(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    perf_out = out + ".perf"
    try:
        w["a"] = wait_new_snapshot(shm, wait_max, powercap)
        if w["a"] is None:
            w.update(error="fast payload did not advance within %g s" % wait_max,
                     error_status="FAIL")
            return 3
        w["a"] = settle(w["a"], shm, wait_max, powercap, keep_last=True)
        w["holders"] = perf_event_holders()  # before this window's own perf holds a counter
        perf_proc = None
        if perf:
            exe = shutil.which(perf)
            if exe is None:
                w["perf"] = {"output": "", "error": "perf not found (%s)" % perf}
            else:
                perf_proc = _spawn([exe, *PERF_STAT_ARGS, "-o", perf_out], subprocess.DEVNULL)
                procs.append(perf_proc)
        with open(log, "w") as logf:
            started = time.time()
            try:
                load = _spawn(cmd, logf)
            except OSError as exc:
                logf.write("cannot run %s: %s\n" % (cmd[0], exc))
                w["load"] = {"rc": 127, "timed_out": False}
            else:
                procs.append(load)
                deadline = started + load_timeout
                while w["load"] is None:
                    try:
                        rc = load.wait(timeout=max(0.0, min(powercap_poll, deadline - time.time())))
                        w["load"] = {"rc": rc, "timed_out": False}
                    except subprocess.TimeoutExpired:
                        if powercap:
                            w["powercap_reads"].append({"t": time.time(),
                                                        "zones": read_powercap(powercap)})
                        if time.time() >= deadline:
                            _stop(load)
                            w["load"] = {"rc": load.returncode, "timed_out": True}
        w["load"]["seconds"] = time.time() - started
        w["load"]["log_tail"] = (_read(log) or "")[-8192:]
        w["b"] = wait_new_snapshot(shm, wait_max, powercap, after_ts=_sample_ts(shm))
        if w["b"] is not None:
            w["b"] = settle(w["b"], shm, wait_max, powercap)
        if perf_proc is not None:
            _stop(perf_proc, signal.SIGINT, grace=15)
            w["perf"] = {"output": _read(perf_out) or "", "rc": perf_proc.returncode,
                         "error": None}
        if w["b"] is None:
            w.update(error="fast payload did not advance within %g s after the load" % wait_max,
                     error_status="FAIL")
            return 3
        return 0
    except SystemExit:
        w.update(error="interrupted", error_status="NOT_RUN")
        raise
    finally:
        for p in procs:
            _stop(p)
        with open(out, "w") as f:
            json.dump(w, f)



def _field(text, name):
    m = re.search(r"^%s\s*:\s*(.*)$" % re.escape(name), text, re.M)
    return m.group(1).strip() if m else ""


def arch_info(cpuinfo="/proc/cpuinfo", pmu_name="/sys/bus/event_source/devices/cpu/caps/pmu_name"):
    """{class, vendor, family, model, pmu_name}; class is intel, amd, grace or other."""
    text = _read(cpuinfo) or ""
    pmu = (_read(pmu_name) or "").strip() or "none"
    vendor = _field(text, "vendor_id")
    if vendor:
        cls = {"GenuineIntel": "intel", "AuthenticAMD": "amd"}.get(vendor, "other")
        return {"class": cls, "vendor": vendor, "family": _field(text, "cpu family"),
                "model": _field(text, "model"), "pmu_name": pmu}
    impl, part = _field(text, "CPU implementer"), _field(text, "CPU part")
    if impl:
        cls = "grace" if (impl.lower(), part.lower()) == ("0x41", "0xd4f") else "other"
        return {"class": cls, "vendor": "ARM", "family": impl, "model": part, "pmu_name": pmu}
    return {"class": "other", "vendor": "unknown", "family": "", "model": "", "pmu_name": pmu}


def socket0_cpus(sys_cpu="/sys/devices/system/cpu"):
    """(cpulist, count) of the online CPUs of physical package 0."""
    found = []
    for path in glob.glob(os.path.join(sys_cpu, "cpu[0-9]*")):
        cpu = os.path.basename(path)[3:]
        if not cpu.isdigit():
            continue
        if (_read(os.path.join(path, "online")) or "1").strip() != "1":
            continue
        if (_read(os.path.join(path, "topology", "physical_package_id")) or "").strip() == "0":
            found.append(int(cpu))
    found.sort()
    spans = []
    for c in found:
        if spans and c == spans[-1][1] + 1:
            spans[-1][1] = c
        else:
            spans.append([c, c])
    return ",".join(str(s) if s == e else "%d-%d" % (s, e) for s, e in spans), len(found)



def append_results(path, results):
    with open(path, "a") as f:
        for r in results:
            ratio = "-" if r["ratio"] is None else "%.4f" % r["ratio"]
            reason = " ".join(str(r["reason"]).split())
            f.write("%s\t%s\t%s\t%s\n" % (r["name"], r["status"], ratio, reason))


def load_results(path):
    """{name: result} from a results TSV (last line per name wins)."""
    got = {}
    for line in (_read(path) or "").splitlines():
        f = line.split("\t")
        if len(f) < 2 or f[1] not in STATUSES:
            continue
        try:
            ratio = float(f[2]) if len(f) > 2 and f[2] not in ("", "-") else None
        except ValueError:
            ratio = None
        got[f[0]] = result(f[0], f[1], ratio, f[3] if len(f) > 3 else "")
    return got


def _print(r):
    ratio = "-" if r["ratio"] is None else "%.4f" % r["ratio"]
    print("counter_accuracy %-12s %-7s ratio=%s %s" % (r["name"], r["status"], ratio, r["reason"]))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("arch")
    s.add_argument("--cpuinfo", default="/proc/cpuinfo")
    s.add_argument("--pmu-name", default="/sys/bus/event_source/devices/cpu/caps/pmu_name")
    s.add_argument("--field")
    s = sub.add_parser("socket0-cpus")
    s.add_argument("--sys-cpu", default="/sys/devices/system/cpu")
    s = sub.add_parser("load-seconds")
    s.add_argument("--shm", required=True)
    s.add_argument("--kind", required=True, choices=sorted(WINDOW_CHECKS))
    s.add_argument("--seconds", type=int, required=True)
    s.add_argument("--wait-max", type=float, required=True)
    s.add_argument("--error", type=float, default=ROTATION_ERROR)
    s = sub.add_parser("window")
    s.add_argument("--shm", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--wait-max", type=float, required=True)
    s.add_argument("--load-timeout", type=float, required=True)
    s.add_argument("--log", required=True)
    s.add_argument("--perf")
    s.add_argument("--powercap")
    s.add_argument("--powercap-poll", type=float, default=POWERCAP_POLL_S)
    s.add_argument("--interval", type=float)
    s.add_argument("--error", type=float, default=ROTATION_ERROR)
    s.add_argument("command", nargs=argparse.REMAINDER)
    s = sub.add_parser("evaluate")
    s.add_argument("--window", required=True)
    s.add_argument("--kind", required=True, choices=sorted(WINDOW_CHECKS))
    s.add_argument("--arch", required=True)
    s.add_argument("--results", required=True)
    s = sub.add_parser("record")
    s.add_argument("--results", required=True)
    s.add_argument("--status", required=True, choices=STATUSES)
    s.add_argument("--reason", required=True)
    s.add_argument("--all", action="store_true")
    s.add_argument("names", nargs="*")
    s = sub.add_parser("summarize")
    s.add_argument("--results", required=True)
    s = sub.add_parser("perf-rates")
    s.add_argument("--file", required=True)
    s.add_argument("--seconds", type=float, required=True)
    s.add_argument("events", nargs="+")
    args = p.parse_args(argv)

    if args.cmd == "arch":
        info = arch_info(args.cpuinfo, args.pmu_name)
        print(info[args.field] if args.field else json.dumps(info, sort_keys=True))
        return 0
    if args.cmd == "socket0-cpus":
        print("%s %d" % socket0_cpus(args.sys_cpu))
        return 0
    if args.cmd == "load-seconds":
        print(load_seconds(args.shm, args.kind, args.seconds, args.wait_max, args.error))
        return 0
    if args.cmd == "window":
        cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not cmd:
            p.error("window needs -- CMD")
        return run_window(args.shm, args.out, cmd, args.wait_max, args.load_timeout, args.log,
                          args.perf, args.powercap, args.interval, args.error, args.powercap_poll)
    if args.cmd == "evaluate":
        text = _read(args.window)
        try:
            w = json.loads(text) if text else None
        except ValueError:
            w = None
        res = evaluate_window(w, args.kind, args.arch)
        for r in res:
            _print(r)
        append_results(args.results, res)
        return 0
    if args.cmd == "perf-rates":
        lines, problems = perf_rates(_read(args.file) or "", args.events, args.seconds)
        print("\n".join(lines))
        for problem in problems:
            print(problem, file=sys.stderr)
        return 0
    if args.cmd == "record":
        names = list(COUNTER_CHECKS) if args.all else args.names
        append_results(args.results, [result(n, args.status, reason=args.reason) for n in names])
        return 0
    if args.cmd == "summarize":
        got = load_results(args.results)
        bad = False
        for n in COUNTER_CHECKS:
            r = got.get(n, result(n, "NOT_RUN", reason="no result (stopped early)"))
            _print(r)
            bad = bad or r["status"] == "FAIL"
        print("RESULT: FAIL" if bad else "RESULT: PASS")
        return 1 if bad else 0
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""rotation_plan check: the running daemon's self-rotation plan against the class table.

The daemon self-rotates a core or AMD uncore event set that does not fit its counters
(``perf_util_rotate``): a rotated key carries the schema option ``G=<n>``, the
``$cpu_counter_mode <effective> <requested> rotated <G>`` banner prints the core G, and the begin
lines (``x86_core_perf: cpu_counter_mode=...``, ``arm_core_perf: cpu_counter_mode=...``, the AMD
uncore ``...: fits|opened|rotated <G>`` tail) state the verdict. A set left to the kernel's
multiplexing timer instead (verdict ``opened``, or no ``G=`` where rotation is expected) is the
fallback this check exists to catch.

``correctness_rotation.tsv`` holds the expected verdict per class x requested mode. The begin line
supplies what the table keys on (``nmi_watchdog``, the counter count, the ``amd_df`` interval), and
where the table cannot derive G offline (``rotated ?``, or fewer counters than the class row) the
begin line's own verdict is used, which must still be fits or rotated and agree with the banner and
the schema. Checks:

- the banner exists and prints the table's effective mode;
- banner ``rotated <G>`` equals the expected core G and the largest ``host_cpu_hw`` schema G (no
  ``G=`` on ``host_cpu_hw`` when nothing rotates);
- the AMD uncore type's largest schema G equals its expected G (none for fits / opened);
- no other type carries ``G=``.

CLI: ``rotation_plan.py --schema SHM/schema --journal FILE [--class C | --host H] --mode M``;
exit 0 PASS, 1 FAIL, 2 NOT_RUN (no banner-bearing schema, unknown class). Python 3.7+.
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from correctness_matrix import InputError, load_classes, short_host  # noqa: E402
from lib.counter_accuracy import arch_info, parse_schema  # noqa: E402
from lib.sentinel_catalog import cpu_counter_mode_banner, cpu_counter_rotated_banner  # noqa: E402

LIB = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(LIB, "correctness_rotation.tsv")
CLASSES = os.path.join(LIB, "correctness_classes.tsv")
MODES = ("auto", "reduced", "full")
FIELDS = ("class", "mode", "family", "banner", "counters", "core", "uncore_type", "uncore")
VERDICT_RE = re.compile(r"^(fits|opened|rotated (?:\d+|\?))$")
CORE_RE = re.compile(
    r"(x86_core_perf|arm_core_perf): cpu_counter_mode=(\S+) \(requested (\S+), interval (\S+) "
    r"ms, default (\S+) ms\), (.*?), (\S+) counters(?:, nmi_watchdog=(\S+))?: "
    r"(fits|opened|rotated \d+)")
UNCORE_RE = re.compile(
    r"(amd_x86_uncore_df_[a-z0-9]+): \d+ row\(s\), \d+ counter fd\(s\) open via direct perf; "
    r"(.*?)(?:, amd_df interval (\S+) ms, default (\S+) ms)?: (?:fallback \(no amd_umc PMU\), )?"
    r"(fits|opened|rotated \d+)\s*$")


def load_table(path=TABLE):
    """{(class, mode): row} from the TSV; raises InputError on a malformed row."""
    table = {}
    with open(path) as f:
        for n, line in enumerate(f, 1):
            if not line.strip() or line.startswith("#"):
                continue
            cols = line.rstrip("\n").split("\t")
            if len(cols) != len(FIELDS):
                raise InputError("%s:%d: want %d columns" % (path, n, len(FIELDS)))
            row = dict(zip(FIELDS, cols))
            if row["mode"] not in MODES or not row["counters"].isdigit():
                raise InputError("%s:%d: bad mode or counters" % (path, n))
            for col in ("core", "uncore"):
                if row[col] != "-" and not parse_spec(row[col]):
                    raise InputError("%s:%d: bad %s spec %r" % (path, n, col, row[col]))
            if (row["class"], row["mode"]) in table:
                raise InputError("%s:%d: duplicate %s %s" % (path, n, row["class"], row["mode"]))
            table[(row["class"], row["mode"])] = row
    return table


def parse_spec(spec):
    """[(cond, verdict)] from ``COND:VERDICT;...``, or [] when any part is malformed."""
    out = []
    for part in spec.split(";"):
        cond, sep, verdict = part.partition(":")
        if not sep or not VERDICT_RE.match(verdict.strip()):
            return []
        out.append((cond.strip(), verdict.strip()))
    return out


def pick(spec, conds):
    """The verdict of the first alternative whose condition holds (``*`` always does)."""
    for cond, verdict in parse_spec(spec):
        if cond == "*" or cond in conds:
            return verdict
    return None


def groups_of(verdict):
    """G of a verdict: ``rotated <G>`` -> G, fits / opened -> 1."""
    return int(verdict.split()[1]) if verdict.startswith("rotated ") else 1


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_begin(journal):
    """The last core begin line and the last begin line per AMD uncore type in ``journal``:
    {"core": {...} or None, "uncore": {type: {...}}}."""
    core, uncore = None, {}
    for line in (journal or "").splitlines():
        m = CORE_RE.search(line)
        if m:
            core = {"reader": m.group(1), "mode": m.group(2), "requested": m.group(3),
                    "counters": int(m.group(7)) if m.group(7).isdigit() else None,
                    "watchdog": m.group(8), "verdict": m.group(9)}
            continue
        m = UNCORE_RE.search(line)
        if m:
            iv, dv = _num(m.group(3)), _num(m.group(4))
            uncore[m.group(1)] = {"raised": iv is not None and dv is not None and iv > dv,
                                  "verdict": m.group(5)}
    return {"core": core, "uncore": uncore}


def expected_plan(row, begin):
    """{"banner", "core", "uncore": {type: verdict}, "notes"} for a table row and the parsed
    begin lines; problems in "problems"."""
    notes, problems = [], []
    core_line = begin.get("core")
    conds = set()
    if core_line is not None:
        conds.add("wd0" if core_line["watchdog"] == "0" else "wd1")
    core = pick(row["core"], conds)
    if core_line is not None and core_line["counters"] is not None and \
            core_line["counters"] < int(row["counters"]):
        notes.append("%d counters per CPU (class row %s): core verdict from the begin line" % (
            core_line["counters"], row["counters"]))
        core = "rotated ?" if core_line["verdict"] != "fits" else "fits"
    if core == "rotated ?":
        if core_line is None:
            problems.append("no core begin line to take G from (table: rotated, G not derived)")
        elif not core_line["verdict"].startswith("rotated "):
            problems.append("core begin verdict %r: rotation expected (kernel multiplexing "
                            "fallback)" % core_line["verdict"])
        else:
            core = core_line["verdict"]
    if core is None:
        problems.append("table row %s %s has no core verdict for %s" % (
            row["class"], row["mode"], sorted(conds) or "an unknown watchdog"))
    uncore = {}
    if row["uncore_type"] != "-":
        line = begin.get("uncore", {}).get(row["uncore_type"])
        uncore[row["uncore_type"]] = pick(
            row["uncore"], {"raised" if line is not None and line["raised"] else "default"})
    return {"banner": row["banner"], "core": core, "uncore": uncore, "notes": notes,
            "problems": problems}


def _schema_groups(schema_text):
    """{type: largest G} over the keys whose schema entry carries ``G=<n>``."""
    out = {}
    for t, keys in parse_schema(schema_text or "").items():
        g = max([k[3] for k in keys] or [1])
        if g > 1:
            out[t] = g
    return out


def check(row, schema_text, journal):
    """(problems, notes) for one class x mode row against the live schema and journal."""
    plan = expected_plan(row, parse_begin(journal))
    problems, notes = list(plan["problems"]), list(plan["notes"])
    banner = cpu_counter_mode_banner(schema_text)
    if banner is None:
        return problems + ["no $cpu_counter_mode banner in the schema"], notes
    eff, req = banner
    g_banner = cpu_counter_rotated_banner(schema_text)
    if eff != plan["banner"]:
        problems.append("banner effective mode %s (requested %s), want %s" % (
            eff, req, plan["banner"]))
    schema_g = _schema_groups(schema_text)
    core = plan["core"]
    if core is not None and core != "rotated ?":
        want = groups_of(core)
        if g_banner != want:
            problems.append("banner rotated %d, want %d (core %s)" % (g_banner, want, core))
        got = schema_g.get("host_cpu_hw", 1)
        if got != want:
            problems.append("host_cpu_hw schema largest G=%s, want %s%s" % (
                got if got > 1 else "none", want if want > 1 else "none",
                " (kernel multiplexing fallback: no G= where rotation is expected)"
                if want > 1 and got == 1 else ""))
    for t, verdict in plan["uncore"].items():
        want = groups_of(verdict) if verdict else None
        got = schema_g.get(t, 1)
        if verdict is None:
            problems.append("%s: table has no verdict" % t)
        elif t not in parse_schema(schema_text or ""):
            problems.append("%s: type missing from the schema (expected %s)" % (t, verdict))
        elif got != want:
            problems.append("%s schema largest G=%s, want %s (%s)" % (
                t, got if got > 1 else "none", want if want > 1 else "none", verdict))
    for t, g in sorted(schema_g.items()):
        if t != "host_cpu_hw" and t not in plan["uncore"]:
            problems.append("%s carries G=%d but no rotation is expected on it" % (t, g))
    notes.append("banner %s %s rotated %d; core %s; %s" % (
        eff, req, g_banner, core, ", ".join("%s %s" % kv for kv in plan["uncore"].items())
        or "no AMD uncore fit gate"))
    return problems, notes


def resolve_class(table, host, cpuinfo, classes_tsv=CLASSES, override=None):
    """(class, how) for this node: ``override``, else the host's class in correctness_classes.tsv,
    else the first table class of the CPU family; (None, why) when none applies."""
    if override:
        return override, "given"
    _, hosts = load_classes(classes_tsv)
    cls = hosts.get(short_host(host))
    if cls:
        return cls, "host %s" % short_host(host)
    info = arch_info(cpuinfo, os.devnull)
    family = cpu_family(info)
    for (c, _), row in table.items():
        if row["family"] == family:
            return c, "family %s (host %s in no class row)" % (family, short_host(host))
    return None, "host %s in no class row and CPU family %s has none" % (short_host(host), family)


def cpu_family(info):
    """intel, zen3, zen4, zen5, grace or other from counter_accuracy.arch_info."""
    if info["class"] in ("intel", "grace"):
        return info["class"]
    if info["class"] == "amd":
        fam, model = _num(info["family"]), _num(info["model"])
        if fam == 26:
            return "zen5"
        if fam == 25 and model is not None:
            return "zen4" if 0x10 <= model <= 0x1f or 0xa0 <= model <= 0xaf else "zen3"
    return "other"


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--schema", required=True)
    p.add_argument("--journal", required=True, help="daemon journal since its last start")
    p.add_argument("--mode", required=True, choices=MODES, help="requested cpu_counter_mode")
    p.add_argument("--class", dest="cls")
    p.add_argument("--host", default=socket.gethostname())
    p.add_argument("--cpuinfo", default="/proc/cpuinfo")
    p.add_argument("--table", default=TABLE)
    p.add_argument("--classes", default=CLASSES)
    args = p.parse_args(argv)
    table = load_table(args.table)
    schema = _read(args.schema)
    if not schema or cpu_counter_mode_banner(schema) is None:
        print("rotation_plan: NOT_RUN: no $cpu_counter_mode banner in %s" % args.schema)
        return 2
    cls, how = resolve_class(table, args.host, args.cpuinfo, args.classes, args.cls)
    if cls is None or (cls, args.mode) not in table:
        print("rotation_plan: NOT_RUN: %s" % (how if cls is None else "no table row %s %s" % (
            cls, args.mode)))
        return 2
    problems, notes = check(table[(cls, args.mode)], schema, _read(args.journal) or "")
    for n in notes:
        print("NOTE rotation_plan %s" % n)
    for pr in problems:
        print("FAIL rotation_plan %s" % pr)
    print("rotation_plan: %s (class %s by %s, mode %s)" % (
        "FAIL" if problems else "PASS", cls, how, args.mode))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

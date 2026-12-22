#!/usr/bin/env python3
"""Unit tests for scripts/lib/counter_accuracy.py (the counter-accuracy layer of
rpm_debug_shm_verify.sh): payload parsing, wrap-aware deltas, the tolerance table, and the
memory / FLOP / instruction / energy verdicts on Intel, AMD and Grace payload shapes."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MONITOR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MONITOR / "scripts"))

from lib import counter_accuracy as ca  # noqa: E402

LIB = MONITOR / "scripts" / "lib" / "counter_accuracy.py"


# A window long enough for G=2 at a 30 s interval (rotation_seconds(2, 30) = 600 s).
LONG = {"interval": 30.0, "load_s": 600.0, "error": 0.05}


def snap(rows, widths=None, ts=100.0, powercap=None, mode=None, groups=None, rotated=None,
         rotation=None):
    """Snapshot dict in read_snapshot() shape; widths default to 48 for every key; ``groups``
    {type: {key: G}} marks the self-rotated keys."""
    if widths is None:
        widths = {}
        for t, devs in rows.items():
            for vals in devs.values():
                for k in vals:
                    widths.setdefault(t, {})[k] = 48
    return {"ts": ts, "wall": ts, "rows": rows, "widths": widths, "powercap": powercap, "mode": mode,
            "groups": groups or {}, "rotated": rotated, "rotation": rotation}


def by_name(results):
    return {r["name"]: r for r in results}


class ToleranceTable(unittest.TestCase):
    def test_table_matches_discovery_tolerances(self):
        self.assertEqual(ca.TOLERANCES["flops"], (0.90, 1.10))
        self.assertEqual(ca.TOLERANCES["memory"], (0.75, 1.50))
        self.assertEqual(ca.TOLERANCES["energy"], (0.95, 1.05))
        self.assertEqual(ca.TOLERANCES["instructions"], (0.95, 1.05))
        self.assertEqual(ca.GRACE_FLOPS_PER_OP_CEILING, {"dp": 4, "sp": 8, "hp": 16})

    def test_within_is_inclusive_and_rejects_none(self):
        self.assertTrue(ca.within("memory", 0.75))
        self.assertTrue(ca.within("memory", 1.5))
        self.assertFalse(ca.within("memory", 1.51))
        self.assertFalse(ca.within("energy", None))

    def test_every_window_check_is_a_counter_check(self):
        listed = [c for checks in ca.WINDOW_CHECKS.values() for c in checks]
        self.assertEqual(sorted(listed), sorted(ca.COUNTER_CHECKS))

    def test_intel_lane_weights(self):
        w = ca.INTEL_FP_WEIGHTS
        widths = ("scalar", "128b_packed", "256b_packed", "512b_packed")
        self.assertEqual([w["dp"]["fp_arith_inst_retired_%s_double" % s] for s in widths],
                         [1, 2, 4, 8])
        self.assertEqual([w["sp"]["fp_arith_inst_retired_%s_single" % s] for s in widths],
                         [1, 4, 8, 16])


class Parsing(unittest.TestCase):
    SCHEMA = (
        "$x\n!host_cpu_hw instr_retired,E,W=48 cpu_util_total_accum_us,E,W=64,R=S "
        "fp_ops_retired,E,W=64,U=FLOP\n!intel_x86_rapl pkg_energy,E,W=32,U=mJ\n"
    )

    def test_schema_widths_and_slow_flag(self):
        s = ca.parse_schema(self.SCHEMA)
        self.assertEqual(s["host_cpu_hw"][0], ("instr_retired", 48, False, 1))
        self.assertEqual(s["host_cpu_hw"][1], ("cpu_util_total_accum_us", 64, True, 1))
        self.assertEqual(s["intel_x86_rapl"], [("pkg_energy", 32, False, 1)])
        s = ca.parse_schema("!host_cpu_hw fp_ops_retired,E,W=64,U=FLOP,G=3 aperf,E,G=x\n")
        self.assertEqual(s["host_cpu_hw"], [("fp_ops_retired", 64, False, 3), ("aperf", 64, False, 1)])

    def test_cpu_counter_banner(self):
        self.assertEqual(ca.cpu_counter_banner("$cpu_counter_mode reduced auto rotated 3\n"),
                         ("reduced", 3))
        self.assertEqual(ca.cpu_counter_banner("$cpu_counter_mode full full\n"), ("full", 1))
        self.assertEqual(ca.cpu_counter_banner("$cpu_counter_mode fit auto\n"), ("reduced", 1))  # legacy-fit
        for bad in ("", "$cpu_counter_mode reduced\n", "$cpu_counter_mode a b c\n",
                    "$cpu_counter_mode a b rotated x\n"):
            self.assertEqual(ca.cpu_counter_banner(bad), (None, None), bad)

    def test_fast_rows_skip_slow_keys_and_keep_sentinels(self):
        s = ca.parse_schema(self.SCHEMA)
        body = "\n12.5 1234 hostA\nhost_cpu_hw 0 @fast 10 -2\nintel_x86_rapl 0 @fast 7\n"
        ts, rows = ca.parse_sample(body, s)
        self.assertEqual(ts, 12.5)
        self.assertEqual(rows["host_cpu_hw"]["0"], {"instr_retired": 10, "fp_ops_retired": -2})
        self.assertEqual(rows["intel_x86_rapl"]["0"], {"pkg_energy": 7})

    def test_untiered_rows_map_every_key(self):
        s = ca.parse_schema(self.SCHEMA)
        _, rows = ca.parse_sample("1.0 - h\nhost_cpu_hw 3 1 2 3\n", s)
        self.assertEqual(rows["host_cpu_hw"]["3"]["fp_ops_retired"], 3)

    def test_unknown_type_and_garbage_are_ignored(self):
        s = ca.parse_schema(self.SCHEMA)
        _, rows = ca.parse_sample("1.0 - h\nother 0 1\nhost_cpu_hw 0 @fast x 4\n", s)
        self.assertNotIn("other", rows)
        self.assertEqual(rows["host_cpu_hw"]["0"], {"fp_ops_retired": 4})

    def test_empty_body_has_no_timestamp(self):
        self.assertEqual(ca.parse_sample("\n\n", {}), (None, {}))

    def test_read_snapshot_from_shm_dir(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "schema").write_text(self.SCHEMA)
            Path(d, "fast").write_text("\n5.0 - h\nintel_x86_rapl 0 @fast 9\n")
            got = ca.read_snapshot(d)
            self.assertEqual(got["ts"], 5.0)
            self.assertEqual(got["widths"]["intel_x86_rapl"]["pkg_energy"], 32)
            self.assertIsNone(got["mode"])
            Path(d, "schema").write_text("$sentinels 4\n$cpu_counter_mode reduced auto rotated 2\n"
                                         + self.SCHEMA.replace("U=FLOP", "U=FLOP,G=2"))
            got = ca.read_snapshot(d)
            self.assertEqual((got["mode"], got["rotated"]), ("reduced", 2))
            self.assertEqual(got["groups"], {"host_cpu_hw": {"fp_ops_retired": 2}, "intel_x86_rapl": {}})
            # A capture from before the rename: its banner fit reads as reduced.
            Path(d, "schema").write_text("$sentinels 2\n$cpu_counter_mode fit auto\n" + self.SCHEMA)  # legacy-fit
            self.assertEqual(ca.read_snapshot(d)["mode"], "reduced")
            self.assertIsNone(ca.read_snapshot(os.path.join(d, "missing")))


class Deltas(unittest.TestCase):
    def test_wrap_mod_width(self):
        a = snap({"t": {"0": {"k": 2**48 - 10}}})
        b = snap({"t": {"0": {"k": 5}}})
        self.assertEqual(ca.sum_delta(a, b, "t", "k"), (15, None))

    def test_sentinel_is_a_problem_not_a_value(self):
        a = snap({"t": {"0": {"k": 1}, "1": {"k": 1}}})
        b = snap({"t": {"0": {"k": 3}, "1": {"k": -6}}})
        total, problem = ca.sum_delta(a, b, "t", "k")
        self.assertIsNone(total)
        self.assertIn("-6", problem)

    def test_missing_type_or_row(self):
        self.assertIn("no t rows", ca.sum_delta(snap({}), snap({}), "t", "k")[1])
        a = snap({"t": {"0": {"k": 1}}})
        b = snap({"t": {"0": {"k": 2}, "1": {"k": 2}}})
        self.assertIn("first snapshot", ca.sum_delta(a, b, "t", "k")[1])


def intel_mem(reads, writes, hbm_reads=0):
    return {"intel_x86_uncore_imc_spr": {
        "mbox0": {"dram_cas_reads": reads, "dram_cas_writes": writes,
                  "hbm_cas_reads": 0, "hbm_cas_writes": 0},
        "hbm0": {"dram_cas_reads": 0, "dram_cas_writes": 0,
                 "hbm_cas_reads": hbm_reads, "hbm_cas_writes": 0}}}


class Memory(unittest.TestCase):
    def test_intel_read_sums_dram_64_and_hbm_32(self):
        a, b = snap(intel_mem(0, 0)), snap(intel_mem(1000, 10, 2000))
        r = by_name(ca.check_memory(a, b, "read", 1000 * 64 + 2000 * 32))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertAlmostEqual(r["mem_read"]["ratio"], 1.0)
        self.assertEqual(r["mem_socket0"]["status"], "NOT_RUN")
        self.assertIn("every socket", r["mem_socket0"]["reason"])

    def test_intel_read_low_fails(self):
        a, b = snap(intel_mem(0, 0)), snap(intel_mem(500, 0))
        r = by_name(ca.check_memory(a, b, "read", 1000 * 64))
        self.assertEqual(r["mem_read"]["status"], "FAIL")
        self.assertAlmostEqual(r["mem_read"]["ratio"], 0.5)

    def test_intel_write(self):
        a, b = snap(intel_mem(0, 0)), snap(intel_mem(900, 1000))
        r = by_name(ca.check_memory(a, b, "write", 1000 * 64))
        self.assertEqual(r["mem_write"]["status"], "PASS")
        self.assertEqual(set(r), {"mem_write"})

    def test_amd_df_zen4_rows_split_read_and_write(self):
        """Genoa: one chan<N> row per channel (12) with read and write beats, so both kernels
        have a single-direction counter."""
        def df(rd, wr):
            return {"amd_x86_uncore_df_genoa": {
                "chan%d" % n: {"dram_data_beats": -2, "dram_read_beats": rd,
                               "dram_write_beats": wr} for n in range(12)}}
        r = by_name(ca.check_memory(snap(df(0, 0)), snap(df(100, 7)), "read", 1200 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertAlmostEqual(r["mem_read"]["ratio"], 1.0)
        self.assertNotIn("NOT_BUILT", r["mem_read"]["reason"])
        w = by_name(ca.check_memory(snap(df(0, 0)), snap(df(100, 25)), "write", 300 * 64))
        self.assertEqual(w["mem_write"]["status"], "PASS")

    def test_amd_df_milan_rows_count_all_eight_channels(self):
        """Milan: one chan<N> row per channel (8), combined read + write beats; no write split."""
        def df(v):
            return {"amd_x86_uncore_df_milan": {
                "chan%d" % n: {"dram_data_beats": v, "dram_read_beats": -2,
                               "dram_write_beats": -2} for n in range(8)}}
        r = by_name(ca.check_memory(snap(df(0)), snap(df(100)), "read", 800 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertAlmostEqual(r["mem_read"]["ratio"], 1.0)
        w = by_name(ca.check_memory(snap(df(0)), snap(df(100)), "write", 800 * 64))
        self.assertEqual(w["mem_write"]["status"], "NOT_RUN")
        self.assertIn("dram_write_beats NOT_PRESENT", w["mem_write"]["reason"])

    def test_amd_df_milan_rotated_is_judged_over_a_long_window(self):
        """Milan: the DF set rotates in 2 groups (schema G=2). A load that ran
        rotation_seconds(2, interval) is judged; a shorter one, or one whose interval was not
        measured, is NOT_RUN with the reason, never a verdict."""
        keys = ("dram_data_beats", "dram_read_beats", "dram_write_beats")

        def df(v):
            return {"amd_x86_uncore_df_milan": {
                "chan%d" % n: {"dram_data_beats": v, "dram_read_beats": -2,
                               "dram_write_beats": -2} for n in range(8)}}
        groups = {"amd_x86_uncore_df_milan": {k: 2 for k in keys}}

        def check(rotation, oracle=800 * 64):
            b = snap(df(100), groups=groups, mode="reduced", rotated=1, rotation=rotation)
            return by_name(ca.check_memory(snap(df(0)), b, "read", oracle))["mem_read"]

        r = check(LONG)
        self.assertEqual((r["status"], r["ratio"]), ("PASS", 1.0), r)
        self.assertEqual(check(LONG, oracle=2000 * 64)["status"], "FAIL")
        r = check({"interval": 30.0, "load_s": 20.0, "error": 0.05})
        self.assertEqual(r["status"], "NOT_RUN")
        self.assertIn("is self-rotated (G=2 at 30 s per collect): the load ran 20 s, a rotation "
                      "error within 0.05 needs >= 600 s", r["reason"])
        r = check({"interval": None, "load_s": 600.0, "error": 0.05})
        self.assertEqual(r["status"], "NOT_RUN")
        self.assertIn("sample interval was not measured", r["reason"])
        self.assertEqual(check(None)["status"], "NOT_RUN")

    def test_amd_umc_turin_rows_are_summed(self):
        """Turin: one chan<N> row per amd_umc_<N> (24), read / write CAS of 64 B each."""
        def umc(rd, wr):
            return {"amd_x86_uncore_df_turin": {
                "chan%d" % n: {"dram_data_beats": -2, "dram_read_beats": rd,
                               "dram_write_beats": wr} for n in range(24)}}
        r = by_name(ca.check_memory(snap(umc(0, 0)), snap(umc(50, 3)), "read", 1200 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertAlmostEqual(r["mem_read"]["ratio"], 1.0)
        w = by_name(ca.check_memory(snap(umc(0, 0)), snap(umc(50, 10)), "write", 240 * 64))
        self.assertEqual(w["mem_write"]["status"], "PASS")
        self.assertAlmostEqual(w["mem_write"]["ratio"], 1.0)

    def test_not_built_rows_are_excluded(self):
        """Rome: channels 2-7 have no verified code; their rows emit NOT_BUILT."""
        def df(v):
            return {"amd_x86_uncore_df_rome": {
                "chan%d" % n: {"dram_data_beats": v if n < 2 else -10} for n in range(8)}}
        r = by_name(ca.check_memory(snap(df(0)), snap(df(100)), "read", 200 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertIn("6 row(s) NOT_BUILT", r["mem_read"]["reason"])

    def test_runtime_sentinel_row_is_still_a_problem(self):
        """Only the structural codes drop a row: a READ_FAILED row still stops the check."""
        def df(v):
            return {"amd_x86_uncore_df_milan": {
                "chan0": {"dram_data_beats": v}, "chan1": {"dram_data_beats": -3}}}
        r = by_name(ca.check_memory(snap(df(0)), snap(df(100)), "read", 100 * 64))
        self.assertEqual(r["mem_read"]["status"], "NOT_RUN")
        self.assertIn("sentinel -3", r["mem_read"]["reason"])

    def test_not_present_hbm_on_ddr_spr_is_excluded(self):
        """SPR with DDR: the imc_spr schema carries hbm_cas_* and the monitor reports them
        NOT_PRESENT (-2) on every row, so the DDR cas keys alone decide mem_read / mem_write."""
        def spr(reads, writes):
            return {"intel_x86_uncore_imc_spr": {
                "mbox0": {"dram_cas_reads": reads, "dram_cas_writes": writes,
                          "hbm_cas_reads": -2, "hbm_cas_writes": -2}}}
        r = by_name(ca.check_memory(snap(spr(0, 0)), snap(spr(1000, 0)), "read", 1000 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertIn("NOT_PRESENT", r["mem_read"]["reason"])
        w = by_name(ca.check_memory(snap(spr(0, 0)), snap(spr(0, 1000)), "write", 1000 * 64))
        self.assertEqual(w["mem_write"]["status"], "PASS")

    def test_grace_scf_socket0_share(self):
        def scf(r0, r1):
            return {"arm_aarch64_imc": {"scf0": {"dram_cas_reads": r0, "dram_cas_writes": 0},
                                        "scf1": {"dram_cas_reads": r1, "dram_cas_writes": 0}}}
        r = by_name(ca.check_memory(snap(scf(0, 0)), snap(scf(1000, 10)), "read", 1010 * 64))
        self.assertEqual(r["mem_read"]["status"], "PASS")
        self.assertEqual(r["mem_socket0"]["status"], "PASS")
        self.assertGreater(r["mem_socket0"]["ratio"], 0.98)
        r = by_name(ca.check_memory(snap(scf(0, 0)), snap(scf(500, 500)), "read", 1000 * 64))
        self.assertEqual(r["mem_socket0"]["status"], "FAIL")

    def test_no_memory_type_and_sentinel_row_are_not_run(self):
        r = by_name(ca.check_memory(snap({}), snap({}), "read", 10))
        self.assertEqual(r["mem_read"]["status"], "NOT_RUN")
        a, b = snap(intel_mem(0, 0)), snap(intel_mem(-5, 0))
        r = by_name(ca.check_memory(a, b, "read", 10))
        self.assertEqual(r["mem_read"]["status"], "NOT_RUN")
        self.assertIn("-5", r["mem_read"]["reason"])

    def test_missing_oracle_is_not_run(self):
        a, b = snap(intel_mem(0, 0)), snap(intel_mem(10, 0))
        r = by_name(ca.check_memory(a, b, "read", None))
        self.assertEqual(r["mem_read"]["status"], "NOT_RUN")


def cpus(**per_cpu):
    return {"host_cpu_hw": {"0": dict(per_cpu), "1": dict(per_cpu)}}


class Flops(unittest.TestCase):
    def test_intel_dp_lane_weighted(self):
        keys = {k: 0 for k in list(ca.INTEL_FP_WEIGHTS["dp"]) + list(ca.INTEL_FP_WEIGHTS["sp"])}
        a = snap(cpus(**keys))
        later = dict(keys)
        later["fp_arith_inst_retired_256b_packed_double"] = 1000
        later["fp_arith_inst_retired_scalar_double"] = 100
        later["fp_arith_inst_retired_256b_packed_single"] = 7
        b = snap(cpus(**later))
        r = ca.check_flops(a, b, "dp", 2 * (4000 + 100), "intel")
        self.assertEqual((r["name"], r["status"]), ("flops_dp", "PASS"))
        self.assertAlmostEqual(r["ratio"], 1.0)
        r = ca.check_flops(a, b, "dp", 2 * 4100 * 1.25, "intel")
        self.assertEqual(r["status"], "FAIL")

    def test_intel_sentinel_is_not_run(self):
        keys = {k: 0 for k in ca.INTEL_FP_WEIGHTS["dp"]}
        bad = dict(keys, fp_arith_inst_retired_scalar_double=-2)
        r = ca.check_flops(snap(cpus(**keys)), snap(cpus(**bad)), "dp", 100, "intel")
        self.assertEqual(r["status"], "NOT_RUN")

    INTEL_FP = list(ca.INTEL_FP_WEIGHTS["dp"]) + list(ca.INTEL_FP_WEIGHTS["sp"])

    def test_intel_reduced_rotated_lanes_are_cross_checked_over_a_long_window(self):
        """Intel reduced: fp_ops_retired is always on and judged in any window; the per-width
        keys rotate (G=3), so their lane sum is cross-checked only when the load ran long
        enough, and a short window says why it skipped them."""
        zero = {k: 0 for k in self.INTEL_FP}
        lanes = dict(zero, fp_arith_inst_retired_256b_packed_double=1000,
                     fp_arith_inst_retired_scalar_double=100)
        groups = {"host_cpu_hw": {k: 3 for k in self.INTEL_FP}}
        long3 = {"interval": 30.0, "load_s": 1200.0, "error": 0.05}

        def flops(total, rotation, oracle=8200):
            a = snap(cpus(fp_ops_retired=0, **zero), mode="reduced", groups=groups, rotated=3)
            b = snap(cpus(fp_ops_retired=total, **lanes), mode="reduced", groups=groups,
                     rotated=3, rotation=rotation)
            return ca.check_flops(a, b, "dp", oracle, "intel")

        r = flops(4100, long3)
        self.assertEqual(r["status"], "PASS", r)
        self.assertIn("lane sum 8200 / total, ratio 1.0000", r["reason"])
        r = flops(6000, long3, oracle=12000)
        self.assertEqual(r["status"], "FAIL", r)
        r = flops(4100, LONG)
        self.assertEqual(r["status"], "PASS", r)
        self.assertIn("lane sum not checked", r["reason"])
        self.assertIn("needs >= 1200 s", r["reason"])
        self.assertEqual(flops(4100, LONG, oracle=8200 * 1.25)["status"], "FAIL")

    def test_rotated_total_is_judged_only_over_a_long_window(self):
        """Intel full at the default interval rotates the per-width members of fp_ops_retired
        (schema G=2 on the total)."""
        zero = {k: 0 for k in self.INTEL_FP}
        groups = {"host_cpu_hw": dict({k: 2 for k in self.INTEL_FP}, fp_ops_retired=2)}

        lanes = dict(zero, fp_arith_inst_retired_256b_packed_double=1000,
                     fp_arith_inst_retired_scalar_double=100)

        def flops(rotation):
            a = snap(cpus(fp_ops_retired=0, **zero), mode="full", groups=groups, rotated=2)
            b = snap(cpus(fp_ops_retired=4100, **lanes), mode="full", groups=groups, rotated=2,
                     rotation=rotation)
            return ca.check_flops(a, b, "dp", 8200, "intel")

        self.assertEqual(flops(LONG)["status"], "PASS")
        r = flops({"interval": 30.0, "load_s": 300.0, "error": 0.05})
        self.assertEqual(r["status"], "NOT_RUN", r)
        self.assertIn("fp_ops_retired is self-rotated (G=2 at 30 s per collect): the load ran "
                      "300 s", r["reason"])

    def test_rotated_out_end_is_still_a_sentinel(self):
        """A window end that settle could not fill keeps -14: NOT_RUN, never a value."""
        groups = {"host_cpu_hw": {"fp_ops_retired": 2}}
        a = snap(cpus(fp_ops_retired=0), groups=groups)
        b = snap(cpus(fp_ops_retired=-14), groups=groups, rotation=LONG)
        r = ca.check_flops(a, b, "dp", 100, "amd")
        self.assertEqual(r["status"], "NOT_RUN")
        self.assertIn("emitted sentinel -14", r["reason"])

    def test_intel_full_cross_checks_the_lane_sum(self):
        zero = {k: 0 for k in self.INTEL_FP}
        a = snap(cpus(fp_ops_retired=0, **zero), mode="full")
        lanes = dict(zero, fp_arith_inst_retired_256b_packed_double=1000,
                     fp_arith_inst_retired_scalar_double=100)
        b = snap(cpus(fp_ops_retired=4100, **lanes), mode="full")
        r = ca.check_flops(a, b, "dp", 8200, "intel")
        self.assertEqual(r["status"], "PASS", r)
        self.assertIn("lane sum", r["reason"])
        off = snap(cpus(fp_ops_retired=6000, **lanes), mode="full")
        r = ca.check_flops(a, off, "dp", 12000, "intel")
        self.assertEqual(r["status"], "FAIL", r)
        self.assertIn("lane sum", r["reason"])

    def test_intel_busy_total_is_not_run(self):
        zero = {k: 0 for k in self.INTEL_FP}
        a = snap(cpus(fp_ops_retired=-5, **zero), mode="full")
        b = snap(cpus(fp_ops_retired=-5, **zero), mode="full")
        self.assertEqual(ca.check_flops(a, b, "dp", 100, "intel")["status"], "NOT_RUN")

    def test_amd_zen5_rotated_split(self):
        """Zen5: the DP pair rotates (schema G=2 on amd_fp_dp_ops) beside the always-on FLOP
        total. Over a long window the split is judged; over a short one both precisions are
        judged on the total and the reason names the rotated split."""
        groups = {"host_cpu_hw": {"amd_fp_dp_ops": 2}}
        widths = {"host_cpu_hw": {"fp_ops_retired": 64, "amd_fp_dp_ops": 64}}

        def flops(precision, oracle, rotation):
            a = snap(cpus(fp_ops_retired=0, amd_fp_dp_ops=0), widths=widths, groups=groups)
            b = snap(cpus(fp_ops_retired=9000, amd_fp_dp_ops=6000), widths=widths, groups=groups,
                     rotation=rotation)
            return ca.check_flops(a, b, precision, oracle, "amd")

        r = flops("dp", 12000, LONG)
        self.assertEqual(r["status"], "PASS", r)
        self.assertIn("amd_fp_dp_ops", r["reason"])
        self.assertEqual(flops("sp", 6000, LONG)["status"], "PASS")
        r = flops("dp", 18000, {"interval": 30.0, "load_s": 20.0, "error": 0.05})
        self.assertEqual(r["status"], "PASS", r)
        self.assertIn("no precision split: host_cpu_hw amd_fp_dp_ops is self-rotated", r["reason"])

    def test_contended_total_is_not_run(self):
        """PMU_CONTENDED (-13) on fp_ops_retired: the interval has no exact count, so NOT_RUN."""
        zero = {k: 0 for k in self.INTEL_FP}
        a = snap(cpus(fp_ops_retired=0, **zero), mode="reduced")
        b = snap(cpus(fp_ops_retired=-13, **zero), mode="reduced")
        r = ca.check_flops(a, b, "dp", 100, "intel")
        self.assertEqual(r["status"], "NOT_RUN", r)

    def test_amd_zen5_split(self):
        widths = {"host_cpu_hw": {"fp_ops_retired": 64, "amd_fp_dp_ops": 64}}
        a = snap(cpus(fp_ops_retired=0, amd_fp_dp_ops=0), widths=widths)
        b = snap(cpus(fp_ops_retired=9000, amd_fp_dp_ops=6000), widths=widths)
        dp = ca.check_flops(a, b, "dp", 12000, "amd")
        sp = ca.check_flops(a, b, "sp", 6000, "amd")
        self.assertEqual((dp["status"], sp["status"]), ("PASS", "PASS"))
        self.assertIn("amd_fp_dp_ops", dp["reason"])

    def test_amd_zen3_total_only(self):
        a = snap(cpus(fp_ops_retired=0, amd_fp_dp_ops=-2))
        b = snap(cpus(fp_ops_retired=5000, amd_fp_dp_ops=-2))
        r = ca.check_flops(a, b, "sp", 10000, "amd")
        self.assertEqual(r["status"], "PASS")
        self.assertIn("no precision split", r["reason"])
        self.assertEqual(ca.check_flops(a, b, "sp", 20000, "amd")["status"], "FAIL")

    def test_grace_flops_per_op_ceiling(self):
        a = snap(cpus(arm_fp_dp_spec=0))
        b = snap(cpus(arm_fp_dp_spec=1000))
        ok = ca.check_flops(a, b, "dp", 8000, "grace")
        self.assertEqual(ok["status"], "PASS")
        self.assertAlmostEqual(ok["ratio"], 4.0)
        low = ca.check_flops(a, b, "dp", 10000, "grace")
        self.assertEqual(low["status"], "FAIL")
        self.assertIn("ceiling 4", low["reason"])
        self.assertEqual(ca.check_flops(a, a, "dp", 10000, "grace")["status"], "FAIL")

    def test_other_arch_and_missing_oracle(self):
        self.assertEqual(ca.check_flops(snap({}), snap({}), "dp", 1, "other")["status"], "NOT_RUN")
        a = snap(cpus(arm_fp_dp_spec=0))
        self.assertEqual(ca.check_flops(a, a, "dp", None, "grace")["status"], "NOT_RUN")


class Instructions(unittest.TestCase):
    A = snap(cpus(instr_retired=0, instr_retired_any=0))
    B = snap(cpus(instr_retired=5000, instr_retired_any=5000))

    def test_pass_and_fail(self):
        r = ca.check_instructions(self.A, self.B, {"output": "10000,,instructions,1,100.00,,\n"})
        self.assertEqual(r["status"], "PASS")
        r = ca.check_instructions(self.A, self.B, {"output": "# c\n12000,,instructions,1,100.00\n"})
        self.assertEqual(r["status"], "FAIL")

    def test_instr_retired_any_fallback(self):
        a = snap(cpus(instr_retired=-2, instr_retired_any=0))
        b = snap(cpus(instr_retired=-2, instr_retired_any=5000))
        r = ca.check_instructions(a, b, {"output": "10000,,instructions,1,100.00,,\n"})
        self.assertEqual(r["status"], "PASS")
        self.assertIn("instr_retired_any", r["reason"])

    def test_missing_perf_or_not_counted(self):
        self.assertEqual(ca.check_instructions(self.A, self.B, None)["status"], "NOT_RUN")
        r = ca.check_instructions(self.A, self.B, {"output": "", "error": "perf not found (x)"})
        self.assertIn("perf not found", r["reason"])
        r = ca.check_instructions(self.A, self.B, {"output": "<not counted>,,instructions,0,0,,"})
        self.assertEqual(r["status"], "NOT_RUN")

    PERF = {"output": "10000,,instructions,1,100.00,,\n"}

    def test_held_counters_are_not_run_naming_the_holder_and_the_share(self):
        # GB200 v315: nvidia-powerd held the core counters, the daemon's ran 7% of their enabled
        # time and instr_retired read 0.740 of perf -a. Intervals where they never ran add
        # nothing (NOT_SCHEDULED), so the two are not comparable: NOT_RUN, on any node.
        a = snap(cpus(instr_retired=0, pmu_enabled_time=0, pmu_running_time=0))
        b = snap(cpus(instr_retired=3700, pmu_enabled_time=1000, pmu_running_time=70))
        r = ca.check_instructions(a, b, self.PERF, holders=["nvidia-powerd(2923)"])
        self.assertEqual(r["status"], "NOT_RUN", r)
        self.assertIn("ran 7.0% of their enabled time", r["reason"])
        self.assertIn("nvidia-powerd(2923)", r["reason"])
        r = ca.check_instructions(a, b, self.PERF, holders=[])
        self.assertEqual(r["status"], "NOT_RUN", r)
        self.assertIn("no other holder found at the window start", r["reason"])

    def test_shared_counters_above_the_floor_still_compare(self):
        # The window's own perf group alone can halve the daemon's share; above the floor a
        # real miss still FAILs, and the share is on the line.
        a = snap(cpus(instr_retired=0, pmu_enabled_time=0, pmu_running_time=0))
        b = snap(cpus(instr_retired=7400, pmu_enabled_time=1000, pmu_running_time=500))
        r = ca.check_instructions(a, b, self.PERF, holders=["perf(77)"])
        self.assertEqual(r["status"], "FAIL", r)
        self.assertIn("daemon counters ran 50.0% of their enabled time", r["reason"])
        b = snap(cpus(instr_retired=5000, pmu_enabled_time=1000, pmu_running_time=500))
        self.assertEqual(ca.check_instructions(a, b, self.PERF)["status"], "PASS")
        r = ca.check_instructions(self.A, self.B, self.PERF)
        self.assertNotIn("enabled time", r["reason"])

    def test_perf_counts_per_cpu_per_interval(self):
        # c492-081 (SKX, vnfs-collector holding counters, cpu_counter_mode full): the daemon read
        # 3.033e12 instructions in both passes (equal GEMM GFLOP/s), perf -a 3.042e12 in pass 1
        # and 2.697e12 in pass 2. perf's one aggregate count is scaled by the window's total
        # enabled / running, which assumes its share was the same while the 20 s load ran as
        # over the idle rest of the window and on the loaded and the idle socket. perf runs
        # per CPU (-A) and per second (-I 1000), and the oracle sums the lines it scaled.
        self.assertEqual(ca.PERF_STAT_ARGS[:6], ("stat", "-a", "-A", "-I", "1000", "-x,"))
        out = ("# started on Tue Dec 22 23:21:30 2026\n\n"
               "1.000,CPU0,4000,,instructions,500,50.00,,\n"
               "1.000,CPU1,100,,instructions,1000,100.00,,\n"
               "2.000,CPU0,5800,,instructions,1000,100.00,,\n"
               "2.000,CPU1,100,,instructions,1000,100.00,,\n")
        r = ca.check_instructions(self.A, self.B, {"output": out})
        self.assertEqual(r["status"], "PASS", r)
        self.assertAlmostEqual(r["ratio"], 1.0)
        self.assertIn("perf -a 1e+04", r["reason"])
        self.assertIn("perf -a ran 87.5% of its enabled time", r["reason"])

    def test_perf_cpu_interval_not_counted_is_not_run(self):
        # A CPU-second where perf's counter never ran has no count to scale: the sum would miss
        # it, so the oracle is incomplete.
        out = ("1.000,CPU0,9900,,instructions,1000,100.00,,\n"
               "1.000,CPU1,<not counted>,,instructions,0,0.00,,\n")
        r = ca.check_instructions(self.A, self.B, {"output": out})
        self.assertEqual(r["status"], "NOT_RUN", r)
        self.assertIn("<not counted>", r["reason"])

    def test_perf_event_holders_skip_the_daemon(self):
        with tempfile.TemporaryDirectory() as d:
            for pid, comm, fds in ((10, "hpcperfstatsd", 3), (20, "nvidia-powerd", 2),
                                   (30, "bash", 0)):
                fd = Path(d, str(pid), "fd")
                fd.mkdir(parents=True)
                Path(d, str(pid), "comm").write_text(comm + "\n")
                for n in range(fds):
                    os.symlink("anon_inode:[perf_event]", str(fd / str(n)))
                os.symlink("/dev/null", str(fd / "99"))
            self.assertEqual(ca.perf_event_holders(d), ["nvidia-powerd(20)"])

    def test_evaluate_passes_the_window_holders(self):
        a = snap(cpus(instr_retired=0, pmu_enabled_time=0, pmu_running_time=0))
        b = snap(cpus(instr_retired=3700, pmu_enabled_time=1000, pmu_running_time=70))
        w = {"a": a, "b": b, "load": {"rc": 0, "log_tail": ""}, "perf": self.PERF,
             "holders": ["nvidia-powerd(2923)"]}
        r = ca.evaluate_window(w, "gemm-instr", "grace")[0]
        self.assertEqual(r["status"], "NOT_RUN", r)
        self.assertIn("nvidia-powerd(2923)", r["reason"])

    def test_no_pmu_daemon_is_not_run(self):
        a = snap(cpus(instr_retired=-2, instr_retired_any=-2))
        r = ca.check_instructions(a, a, {"output": "10000,,instructions,1,100.00,,\n"})
        self.assertEqual(r["status"], "NOT_RUN")

    def test_perf_holder_stays_out_of_the_long_rotated_flop_window(self):
        # perf stat -a instructions takes a general counter. Held for a whole rotated FLOP window
        # (Intel reduced G 3: 1200 s; Zen5 G 2: 600 s, both past pmu_contention_window x 30 s),
        # it makes the daemon's contention gate publish PMU_CONTENDED on the FLOP totals it
        # judges, and re-plan its groups. So instructions has its own window, which never
        # lengthens for rotated FLOP keys (instr_retired is always on).
        self.assertNotIn("instructions", ca.WINDOW_CHECKS["gemm-dp"])
        self.assertEqual(ca.WINDOW_CHECKS["gemm-instr"], ("instructions",))
        sn = {"groups": {"host_cpu_hw": {"fp_arith_inst_retired_scalar_double": 3,
                                         "fp_ops_retired": 2}}}
        self.assertEqual(ca.window_groups(sn, "gemm-dp"), 3)
        self.assertEqual(ca.window_groups(sn, "gemm-instr"), 1)
        w = {"a": self.A, "b": self.B, "load": {"rc": 0, "log_tail": ""},
             "perf": {"output": "10000,,instructions,1,100.00,,\n"}}
        res = ca.evaluate_window(w, "gemm-instr", "intel")
        self.assertEqual([(r["name"], r["status"]) for r in res], [("instructions", "PASS")])


def rapl(pkg, dram=None, vendor="intel"):
    row = {"pkg_energy": pkg}
    if dram is not None:
        row["dram_energy"] = dram
    t = "%s_x86_rapl" % vendor
    return {t: {"0": dict(row), "1": dict(row)}}, {t: {k: 32 for k in row}}


def zones(pkg_uj, dram_uj=None, max_uj=1000000000):
    z = {}
    for n in (0, 1):
        z["intel-rapl:%d" % n] = {"name": "package-%d" % n, "energy_uj": pkg_uj, "max_uj": max_uj}
        if dram_uj is not None:
            z["intel-rapl:%d:0" % n] = {"name": "dram", "energy_uj": dram_uj, "max_uj": max_uj}
    return z


class Energy(unittest.TestCase):
    def test_wrap_on_both_sides_passes(self):
        # Daemon: 1500 / 300 mJ per socket across the 2^32 wrap; powercap: 1.5 / 0.3 J per
        # zone across max_energy_range_uj (range is max + 1).
        rows_a, w = rapl(2**32 - 500, 2**32 - 100)
        rows_b, _ = rapl(1000, 200)
        a = snap(rows_a, w, powercap=zones(999999000, 999999900))
        b = snap(rows_b, w, powercap=zones(1498999, 299899))
        r = by_name(ca.check_energy(a, b))
        self.assertEqual(r["energy_pkg"]["status"], "PASS", r)
        self.assertAlmostEqual(r["energy_pkg"]["ratio"], 1.0)
        self.assertEqual(r["energy_dram"]["status"], "PASS", r)

    # Stampede3 SPR c512-122 2026-12-22, 1200 s gemm-dp window: about 419 kJ per package zone
    # against max_energy_range_uj 262143328849 wrapped twice between the window ends; one-wrap
    # correction read 3.141e+11 uJ for the daemon's 8.384e+08 mJ (ratio 2.6693); ICX c460-220,
    # same range: 1.156e+11 uJ for 6.399e+08 mJ (ratio 5.5338).
    SPR_MAX_UJ = 262143328849
    PER_ZONE_UJ = 419200000000

    def long_window(self, reads_every=None):
        mx, start = self.SPR_MAX_UJ, self.SPR_MAX_UJ - 1000000000
        rows_a, w = rapl(0)
        rows_b, _ = rapl(self.PER_ZONE_UJ // 1000)
        a = snap(rows_a, w, ts=0.0, powercap=zones(start, max_uj=mx))
        b = snap(rows_b, w, ts=1200.0,
                 powercap=zones((start + self.PER_ZONE_UJ) % (mx + 1), max_uj=mx))
        if reads_every:
            b["powercap_reads"] = [
                {"t": t, "zones": zones((start + self.PER_ZONE_UJ * t // 1200) % (mx + 1),
                                        max_uj=mx)}
                for t in range(reads_every, 1200, reads_every)]
        return a, b

    def test_zone_wrapping_twice_is_chained_through_the_window_reads(self):
        r = by_name(ca.check_energy(*self.long_window(reads_every=5)))
        self.assertEqual(r["energy_pkg"]["status"], "PASS", r)
        self.assertAlmostEqual(r["energy_pkg"]["ratio"], 1.0)

    def test_reads_too_sparse_to_rule_out_a_second_wrap_are_not_run(self):
        r = by_name(ca.check_energy(*self.long_window()))
        self.assertEqual(r["energy_pkg"]["status"], "NOT_RUN", r)
        self.assertIn("wrap more than once", r["energy_pkg"]["reason"])
        r = by_name(ca.check_energy(*self.long_window(reads_every=400)))
        self.assertEqual(r["energy_pkg"]["status"], "NOT_RUN", r)

    def test_mismatch_fails(self):
        rows_a, w = rapl(0, 0)
        rows_b, _ = rapl(1000, 100)
        a = snap(rows_a, w, powercap=zones(0, 0))
        b = snap(rows_b, w, powercap=zones(1100000, 100000))
        r = by_name(ca.check_energy(a, b))
        self.assertEqual(r["energy_pkg"]["status"], "FAIL")
        self.assertEqual(r["energy_dram"]["status"], "PASS")

    def test_amd_has_no_dram(self):
        rows_a, w = rapl(0, vendor="amd")
        rows_b, _ = rapl(1000, vendor="amd")
        a = snap(rows_a, w, powercap=zones(0))
        b = snap(rows_b, w, powercap=zones(1000000))
        r = by_name(ca.check_energy(a, b))
        self.assertEqual(r["energy_pkg"]["status"], "PASS")
        self.assertEqual(r["energy_dram"]["status"], "NOT_RUN")

    def test_missing_sources_are_not_run(self):
        rows_a, w = rapl(0, 0)
        r = by_name(ca.check_energy(snap(rows_a, w), snap(rows_a, w)))
        self.assertEqual(r["energy_pkg"]["status"], "NOT_RUN")
        self.assertIn("powercap", r["energy_pkg"]["reason"])
        r = by_name(ca.check_energy(snap({}, powercap=zones(0)), snap({}, powercap=zones(1))))
        self.assertIn("RAPL", r["energy_pkg"]["reason"])

    def test_read_powercap_tree(self):
        with tempfile.TemporaryDirectory() as d:
            def zone(name, label, uj, mx="1000"):
                p = Path(d, name)
                p.mkdir()
                (p / "name").write_text(label + "\n")
                (p / "energy_uj").write_text(str(uj) + "\n")
                (p / "max_energy_range_uj").write_text(mx + "\n")
            zone("intel-rapl:0", "package-0", 10)
            zone("intel-rapl:0:0", "dram", 3)
            zone("intel-rapl-mmio:0", "package-0", 999)
            zone("intel-rapl:1", "psys", 5)
            got = ca.read_powercap(d)
            self.assertEqual(sorted(got), ["intel-rapl:0", "intel-rapl:0:0", "intel-rapl:1"])
            self.assertEqual(got["intel-rapl:0"],
                             {"name": "package-0", "energy_uj": 10, "max_uj": 1000})
            self.assertIsNone(ca.read_powercap(os.path.join(d, "none")))


class Window(unittest.TestCase):
    def test_evaluate_missing_window_is_not_run(self):
        res = ca.evaluate_window(None, "gemm-dp", "intel")
        self.assertEqual([r["name"] for r in res], list(ca.WINDOW_CHECKS["gemm-dp"]))
        self.assertTrue(all(r["status"] == "NOT_RUN" for r in res))

    def test_evaluate_stale_daemon_fails(self):
        w = {"error": "fast payload did not advance within 5 s", "error_status": "FAIL"}
        res = ca.evaluate_window(w, "memory-write", "intel")
        self.assertEqual(res[0]["status"], "FAIL")

    def test_evaluate_without_oracle_keeps_energy(self):
        rows_a, wd = rapl(0, 0)
        rows_b, _ = rapl(1000, 100)
        w = {"a": snap(rows_a, wd, powercap=zones(0, 0)),
             "b": snap(rows_b, wd, powercap=zones(1000000, 100000)),
             "load": {"rc": 2, "timed_out": False, "log_tail": "canary_gemm_load: bad\n"},
             "perf": None}
        r = by_name(ca.evaluate_window(w, "gemm-dp", "intel"))
        self.assertEqual(r["flops_dp"]["status"], "NOT_RUN")
        self.assertIn("total_flops", r["flops_dp"]["reason"])
        self.assertEqual(r["energy_pkg"]["status"], "PASS")

    def test_oracle_parsing(self):
        self.assertEqual(ca.oracle_from_log(
            "read_load done total_bytes_read=4096 passes=2 elapsed=1s", "memory-read"), 4096)
        self.assertEqual(ca.oracle_from_log(
            "write_load done total_bytes_written=77 passes=1 elapsed=1s", "memory-write"), 77)
        self.assertEqual(ca.oracle_from_log(
            "gemm_load dp done total_flops=2147483648 elapsed=1s", "gemm-sp"), 2147483648)
        self.assertIsNone(ca.oracle_from_log("nothing", "gemm-dp"))

    def test_wait_new_snapshot_is_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "schema").write_text("!t k,E\n")
            Path(d, "fast").write_text("\n1.0 - h\nt 0 @fast 1\n")
            self.assertIsNone(ca.wait_new_snapshot(d, 0.5, poll=0.1))


class Rotation(unittest.TestCase):
    """Window sizing and the window-end settle for self-rotated keys."""

    SCHEMA = ("$cpu_counter_mode reduced auto rotated 2\n"
              "!host_cpu_hw instr_retired,E,W=48 fp_ops_retired,E,W=64 "
              "fp_arith_inst_retired_scalar_double,E,W=48,G=3\n"
              "!amd_x86_uncore_df_milan dram_data_beats,E,W=48,G=2\n")

    def test_rotation_seconds_follow_the_error_model(self):
        self.assertEqual(ca.rotation_seconds(2, 30.0), 600)
        self.assertEqual(ca.rotation_seconds(3, 30.0), 1200)
        self.assertEqual(ca.rotation_seconds(4, 30.0, 0.10), 900)
        self.assertEqual(ca.rotation_seconds(2, 1.0, 0.25), 4)

    def test_window_groups_per_kind(self):
        s = ca.parse_schema(self.SCHEMA)
        groups = {t: {k: g for k, _, _, g in keys if g > 1} for t, keys in s.items()}
        sn = {"groups": groups}
        self.assertEqual(ca.window_groups(sn, "gemm-dp"), 3)
        self.assertEqual(ca.window_groups(sn, "memory-read"), 2)
        self.assertEqual(ca.window_groups({"groups": {}}, "gemm-sp"), 1)
        # A rotated key no window judges does not lengthen it.
        self.assertEqual(ca.window_groups({"groups": {"host_cpu_hw": {"arm_int8_ops": 2}}},
                                          "gemm-dp"), 1)

    def _shm(self, d, samples):
        """Fake mirrors: ``samples`` (mirror, ts, cpu value, df value) land one by one, 0.3 s
        apart, from a background writer."""
        shm = Path(d, "shm")
        shm.mkdir()
        (shm / "schema").write_text(self.SCHEMA)
        first = samples[0]
        (shm / first[0]).write_text("\n%s - h\nhost_cpu_hw 0 @%s 7 1 %s\n"
                                    "amd_x86_uncore_df_milan chan0 @%s %s\n"
                                    % (first[1], first[0], first[2], first[0], first[3]))
        script = "".join("sleep 0.3; printf '\\n%s - h\\nhost_cpu_hw 0 @%s 7 1 %s\\n"
                         "amd_x86_uncore_df_milan chan0 @%s %s\\n' > %s/%s.tmp; "
                         "mv %s/%s.tmp %s/%s; " % (ts, m, c, m, f, shm, m, shm, m, shm, m)
                         for m, ts, c, f in samples[1:])
        return shm, subprocess.Popen(["sh", "-c", script])

    def test_snapshot_reads_the_newest_mirror(self):
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 1.0, 5, 9)])
            w.wait(timeout=10)
            Path(shm, "full").write_text("\n2.0 - h\nhost_cpu_hw 0 @full 7 1 6\n"
                                         "amd_x86_uncore_df_milan chan0 @full 10\n")
            got = ca.read_snapshot(str(shm))
            self.assertEqual(got["ts"], 2.0)
            self.assertEqual(got["rows"]["host_cpu_hw"]["0"]["fp_arith_inst_retired_scalar_double"], 6)

    def test_settle_fills_rotated_out_cells_from_the_next_collects(self):
        """The window end takes a rotated-out key from the next collect that counted it (from
        either mirror), at most G - 1 collects later; keep_last bases on the latest snapshot."""
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 1.0, -14, -14), ("full", 2.0, -14, 40),
                                   ("fast", 3.0, 55, -14)])
            first = ca.read_snapshot(str(shm))
            got = ca.settle(first, str(shm), 5)
            w.wait(timeout=10)
            self.assertEqual(got["ts"], 1.0)
            self.assertEqual(got["rows"]["host_cpu_hw"]["0"]["fp_arith_inst_retired_scalar_double"], 55)
            self.assertEqual(got["rows"]["amd_x86_uncore_df_milan"]["chan0"]["dram_data_beats"], 40)
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 1.0, 30, -14), ("full", 2.0, -14, 41)])
            got = ca.settle(ca.read_snapshot(str(shm)), str(shm), 5, keep_last=True)
            w.wait(timeout=10)
            self.assertEqual(got["ts"], 2.0)
            self.assertEqual(got["rows"]["host_cpu_hw"]["0"]["fp_arith_inst_retired_scalar_double"], 30)
            self.assertEqual(got["rows"]["amd_x86_uncore_df_milan"]["chan0"]["dram_data_beats"], 41)

    def test_settle_is_bounded_by_g_minus_one_collects(self):
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 1.0, -14, 1)] + [("fast", 1.0 + n, -14, 1)
                                                             for n in range(1, 5)])
            got = ca.settle(ca.read_snapshot(str(shm)), str(shm), 5)
            w.kill()
            self.assertEqual(got["rows"]["host_cpu_hw"]["0"]["fp_arith_inst_retired_scalar_double"], -14)

    def test_load_seconds_sizes_the_window_from_g_and_the_interval(self):
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 10.0, 1, 1)] + [(m, 10.0 + n, 1, 1)
                                   for n, m in ((1, "full"), (2, "fast"), (3, "full"))])
            got = ca.load_seconds(str(shm), "gemm-dp", 20, 5, error=0.25)
            w.wait(timeout=10)
            self.assertEqual(got, "20 1 3")  # rotation_seconds(3, 1, 0.25) = 8 < 20
            got = ca.load_seconds(str(shm), "gemm-dp", 2, 5, error=0.25)
            self.assertEqual(got, "2 - 3")  # the daemon stopped: interval unknown
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("fast", 10.0, 1, 1)] + [("fast", 10.0 + n, 1, 1)
                                                            for n in range(1, 4)])
            self.assertEqual(ca.load_seconds(str(shm), "memory-read", 2, 5, error=0.25), "4 1 2")
            w.wait(timeout=10)
        with tempfile.TemporaryDirectory() as d:
            shm = Path(d)
            (shm / "schema").write_text("!host_cpu_hw instr_retired,E,W=48\n")
            (shm / "fast").write_text("\n1.0 - h\nhost_cpu_hw 0 @fast 7\n")
            self.assertEqual(ca.load_seconds(str(shm), "gemm-dp", 20, 1), "20 - 1")

    def test_load_seconds_waits_for_the_mirrors_a_restart_removed(self):
        """Right after a daemon restart fast / full are gone until its first ticks; the plan
        reads G from the first sample then, never sizing a rotated window as G 1 (v315 Milan
        c313-031: mem_read NOT_RUN "sample interval was not measured" after mux_timer)."""
        with tempfile.TemporaryDirectory() as d:
            shm, w = self._shm(d, [("full", 10.0, 1, 1)] + [("fast", 10.0 + n, 1, 1)
                                                            for n in range(1, 6)])
            Path(shm, "full").unlink()
            got = ca.load_seconds(str(shm), "memory-read", 2, 5, error=0.25)
            w.wait(timeout=10)
            self.assertEqual(got, "4 1 2")


class Arch(unittest.TestCase):
    def arch(self, text, pmu="skylake"):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "cpuinfo").write_text(text)
            Path(d, "pmu").write_text(pmu + "\n")
            return ca.arch_info(os.path.join(d, "cpuinfo"), os.path.join(d, "pmu"))

    def test_classes(self):
        intel = self.arch("vendor_id\t: GenuineIntel\ncpu family\t: 6\nmodel\t\t: 143\n",
                          "sapphire_rapids")
        self.assertEqual(intel, {"class": "intel", "vendor": "GenuineIntel", "family": "6",
                                 "model": "143", "pmu_name": "sapphire_rapids"})
        amd = self.arch("vendor_id : AuthenticAMD\ncpu family : 26\nmodel : 2\n")
        self.assertEqual(amd["class"], "amd")
        grace = self.arch("processor : 0\nCPU implementer : 0x41\nCPU part : 0xd4f\n")
        self.assertEqual((grace["class"], grace["family"], grace["model"]),
                         ("grace", "0x41", "0xd4f"))
        self.assertEqual(self.arch("CPU implementer : 0x41\nCPU part : 0xd0c\n")["class"], "other")
        self.assertEqual(ca.arch_info("/nonexistent", "/nonexistent")["class"], "other")

    def test_socket0_cpus(self):
        with tempfile.TemporaryDirectory() as d:
            for cpu, pkg, online in ((0, 0, None), (1, 0, "1"), (2, 1, "1"), (3, 0, "1"),
                                     (5, 0, "0")):
                top = Path(d, "cpu%d" % cpu, "topology")
                top.mkdir(parents=True)
                (top / "physical_package_id").write_text("%d\n" % pkg)
                if online is not None:
                    Path(d, "cpu%d" % cpu, "online").write_text(online + "\n")
            Path(d, "cpufreq").mkdir()
            self.assertEqual(ca.socket0_cpus(d), ("0-1,3", 3))
            self.assertEqual(ca.socket0_cpus(os.path.join(d, "none")), ("", 0))


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(LIB)] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def test_record_and_summarize(self):
        with tempfile.TemporaryDirectory() as d:
            res = os.path.join(d, "r.tsv")
            p = self.run_cli("record", "--results", res, "--status", "SKIP",
                             "--reason", "COUNTER_CHECK=0", "--all")
            self.assertEqual(p.returncode, 0, p.stdout)
            lines = Path(res).read_text().splitlines()
            self.assertEqual([ln.split("\t")[0] for ln in lines], list(ca.COUNTER_CHECKS))
            p = self.run_cli("summarize", "--results", res)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertIn("RESULT: PASS", p.stdout)
            with open(res, "a") as f:
                f.write("flops_dp\tFAIL\t0.5000\tlow\n")
            p = self.run_cli("summarize", "--results", res)
            self.assertEqual(p.returncode, 1)
            self.assertIn("RESULT: FAIL", p.stdout)

    def test_perf_rates_sums_each_event_per_cpu_per_second(self):
        """canary_counter_check.sh's perf oracles share _perf_count: per event, the sum of every
        per-CPU per-interval count perf scaled, divided by the window; perf's running share; the
        unit perf applied; a CPU-second perf never counted makes that event NA, named."""
        with tempfile.TemporaryDirectory() as d:
            perf = Path(d, "perf")
            perf.write_text(
                "1.000,CPU0,3000,,instructions,500,50.00,,\n"
                "1.000,CPU1,1000,,instructions,1000,100.00,,\n"
                "1.000,CPU0,40,,armv8_pmuv3_0/event=0x801c/,500,50.00,,\n"
                "1.000,CPU1,<not counted>,,armv8_pmuv3_0/event=0x801c/,0,0.00,,\n"
                "1.000,CPU0,6,MiB,nvidia_scf_pmu_0/cmem_wr_total_bytes/,1000,100.00,,\n"
                "1.000,CPU72,2,MiB,nvidia_scf_pmu_1/cmem_wr_total_bytes/,1000,100.00,,\n"
                "2.000,CPU0,4000,,instructions,1000,100.00,,\n"
                "2.000,CPU1,2000,,instructions,1000,100.00,,\n")
            p = subprocess.run(
                [sys.executable, str(LIB), "perf-rates", "--seconds", "2", "--file", str(perf),
                 "instructions", "armv8_pmuv3_0/event=0x801c/", "cmem_wr_total_bytes",
                 "cmem_rd_data"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines(),
                         ["5000 87.50 -", "NA NA -", "4 100.00 MiB", "NA NA -"])
        self.assertIn("perf armv8_pmuv3_0/event=0x801c/: <not counted>", p.stderr)
        self.assertIn("perf printed no cmem_rd_data line", p.stderr)

    def test_window_runs_command_between_snapshots(self):
        with tempfile.TemporaryDirectory() as d:
            shm = Path(d, "shm")
            shm.mkdir()
            (shm / "schema").write_text("!t k,E\n")
            (shm / "fast").write_text("\n1.0 - h\nt 0 @fast 1\n")
            # The fake daemon advances once before the window's first snapshot (1.5) and the
            # "load" makes it advance again after the load ended (3.0).
            load = Path(d, "load.sh")
            load.write_text(
                "#!/bin/sh\nprintf '\\n2.0 - h\\nt 0 @fast 5\\n' > %s/fast\n"
                "echo 'read_load done total_bytes_read=64 passes=1 elapsed=1s'\n"
                "(sleep 1; printf '\\n3.0 - h\\nt 0 @fast 9\\n' > %s/fast) &\n" % (shm, shm))
            load.chmod(0o755)
            out = os.path.join(d, "w.json")
            writer = subprocess.Popen(
                ["sh", "-c", "sleep 0.5; printf '\\n1.5 - h\\nt 0 @fast 2\\n' > %s/fast" % shm])
            p = self.run_cli("window", "--shm", str(shm), "--out", out, "--wait-max", "5",
                             "--load-timeout", "10", "--log", os.path.join(d, "load.log"),
                             "--", str(load))
            writer.wait(timeout=10)
            self.assertEqual(p.returncode, 0, p.stdout)
            w = json.loads(Path(out).read_text())
            self.assertEqual(w["a"]["ts"], 1.5)
            self.assertEqual(w["b"]["ts"], 3.0)
            self.assertEqual(w["load"]["rc"], 0)
            self.assertIn("total_bytes_read=64", w["load"]["log_tail"])
            self.assertIsNone(w["perf"])
            self.assertGreaterEqual(w["load"]["seconds"], 0)
            self.assertIsNone(w["interval"])

    def test_window_reads_powercap_during_the_load(self):
        """The load window chains powercap reads taken every --powercap-poll seconds, so a zone
        cannot wrap twice between two reads of a long load."""
        with tempfile.TemporaryDirectory() as d:
            shm = Path(d, "shm")
            shm.mkdir()
            (shm / "schema").write_text("!t k,E\n")
            (shm / "fast").write_text("\n1.0 - h\nt 0 @fast 1\n")
            zone = Path(d, "powercap", "intel-rapl:0")
            zone.mkdir(parents=True)
            (zone / "name").write_text("package-0\n")
            (zone / "energy_uj").write_text("5\n")
            (zone / "max_energy_range_uj").write_text("1000\n")
            load = Path(d, "load.sh")
            load.write_text("#!/bin/sh\nprintf '\\n2.0 - h\\nt 0 @fast 5\\n' > %s/fast\nsleep 2\n"
                            "(sleep 0.5; printf '\\n3.0 - h\\nt 0 @fast 9\\n' > %s/fast) &\n"
                            % (shm, shm))
            load.chmod(0o755)
            out = os.path.join(d, "w.json")
            writer = subprocess.Popen(
                ["sh", "-c", "sleep 0.5; printf '\\n1.5 - h\\nt 0 @fast 2\\n' > %s/fast" % shm])
            p = self.run_cli("window", "--shm", str(shm), "--out", out, "--wait-max", "5",
                             "--load-timeout", "10", "--log", os.path.join(d, "load.log"),
                             "--powercap", str(Path(d, "powercap")), "--powercap-poll", "0.5",
                             "--", str(load))
            writer.wait(timeout=10)
            self.assertEqual(p.returncode, 0, p.stdout)
            w = json.loads(Path(out).read_text())
            reads = w["powercap_reads"]
            self.assertGreaterEqual(len(reads), 2, reads)
            self.assertEqual(reads[0]["zones"]["intel-rapl:0"]["energy_uj"], 5)
            self.assertLessEqual(w["a"]["wall"], reads[0]["t"])
            self.assertLessEqual(reads[-1]["t"], w["b"]["wall"])

    def test_evaluate_passes_the_window_rotation_to_the_checks(self):
        """evaluate judges a rotated key with the window's measured interval and load length."""
        groups = {"host_cpu_hw": {"fp_ops_retired": 2}}
        w = {"a": snap(cpus(fp_ops_retired=0), groups=groups),
             "b": snap(cpus(fp_ops_retired=5000), groups=groups),
             "load": {"rc": 0, "seconds": 600.0,
                      "log_tail": "gemm_load dp done total_flops=10000 elapsed=600s"},
             "perf": None, "error": None, "interval": 30.0, "rotation_error": 0.05}
        got = by_name(ca.evaluate_window(w, "gemm-sp", "amd"))
        self.assertEqual(got["flops_sp"]["status"], "PASS", got)
        w["load"]["seconds"] = 100.0
        got = by_name(ca.evaluate_window(w, "gemm-sp", "amd"))
        self.assertEqual(got["flops_sp"]["status"], "NOT_RUN", got)
        self.assertIn("the load ran 100 s", got["flops_sp"]["reason"])

    def test_window_stale_daemon_fails_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            shm = Path(d, "shm")
            shm.mkdir()
            (shm / "schema").write_text("!t k,E\n")
            (shm / "fast").write_text("\n1.0 - h\nt 0 @fast 1\n")
            out = os.path.join(d, "w.json")
            p = self.run_cli("window", "--shm", str(shm), "--out", out, "--wait-max", "1",
                             "--load-timeout", "5", "--log", os.path.join(d, "l"), "--", "true")
            self.assertEqual(p.returncode, 3)
            w = json.loads(Path(out).read_text())
            self.assertEqual(w["error_status"], "FAIL")


if __name__ == "__main__":
    unittest.main()

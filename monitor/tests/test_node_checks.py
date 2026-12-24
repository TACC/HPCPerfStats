#!/usr/bin/env python3
"""Unit tests for the node checks of rpm_debug_shm_verify.sh that parse daemon output offline:
journal_check (scripts/lib/journal_check.py), opa_pma (scripts/lib/opa_pma_check.py) and the
DRAM oracle verdict (scripts/lib/dram_oracle.py). Fixtures are literal daemon log lines and shm
payloads; no node, perf or root is needed."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

MONITOR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MONITOR / "scripts"))

from lib import journal_check as jc  # noqa: E402

CORE = ("x86_core_perf: cpu_counter_mode=reduced (requested auto, interval 1 ms, default 1 ms), "
        "8 general slots needed, 8 counters, nmi_watchdog=1: rotated 3\n")
CONFIG = ("Config: server=b port=5672 sample_freq=30.0s send_freq=300.0s buffer=0 (48.00h) "
          "enable_slow_tier=1 sample_freq_slow=60.0s cpu_counter_mode=auto "
          "pmu_contention=10/0.90/600s; probe nvidia=no amd=no intel=no ib=yes opa=no\n")
CONF = "sample_freq 30\nsample_freq_slow 60\ncpu_counter_mode auto\n"


def run(journal: str, conf: str = CONF, cls: str = "spr", mode: str = "auto", holders: str = "",
        debug: bool = False, coverage: tuple[int, int] | None = None) -> list[str]:
    """journal_check problems for the given journal text and conf text."""
    return jc.check(journal, jc.parse_conf(conf), cls, mode, holders, debug,
                    coverage=coverage)[0]


class ConfigLine(unittest.TestCase):
    def test_release_config_line_matches_the_conf(self) -> None:
        self.assertEqual(run(CONFIG + CORE), [])

    def test_mode_or_contention_mismatch_fails(self) -> None:
        bad = CONFIG.replace("cpu_counter_mode=auto", "cpu_counter_mode=full")
        self.assertEqual(run(bad + CORE), ["Config line cpu_counter_mode=full, conf says auto"])
        bad = CONFIG.replace("10/0.90/600s", "10/0.90/60s")
        self.assertEqual(run(bad + CORE), ["Config line pmu_contention=10/0.90/60s, conf in force "
                                           "gives 10/0.90/600s"])

    def test_short_contention_conf_and_hold_floor(self) -> None:
        conf = CONF + "pmu_contention_window 2\npmu_contention_hold 60\n"
        line = CONFIG.replace("10/0.90/600s", "2/0.90/60s")
        self.assertEqual(run(line + CORE, conf), [])
        # A hold below sample_freq_slow is raised to max(600, sample_freq_slow).
        conf = CONF + "pmu_contention_hold 30\n"
        self.assertEqual(run(CONFIG + CORE, conf), [])

    def test_release_without_config_line_fails_and_debug_reads_setting_lines(self) -> None:
        self.assertEqual(run(CORE), ["no Config line in the journal of this daemon run"])
        conf = CONF + "pmu_contention_window 2\n"
        dbg = ("hpcperfstatsd: Setting cpu_counter_mode to auto based on file /etc/x.conf\n"
               "hpcperfstatsd: Setting pmu_contention_window to 2 based on file /etc/x.conf\n")
        self.assertEqual(run(dbg + CORE, conf, debug=True), [])
        self.assertEqual(run(dbg.replace("window to 2", "window to 10") + CORE, conf, debug=True),
                         ["Setting pmu_contention_window to 10, conf says 2"])
        self.assertEqual(run(CORE, conf, debug=True),
                         ["no 'Setting cpu_counter_mode' line for the conf key",
                          "no 'Setting pmu_contention_window' line for the conf key"])


class BeginVerdicts(unittest.TestCase):
    def test_core_verdict_must_match_the_rotation_table(self) -> None:
        self.assertEqual(run(CONFIG + CORE.replace(": rotated 3", ": opened")),
                         ["x86_core_perf begin verdict opened, class table wants rotated 3"])
        self.assertEqual(run(CONFIG), ["no core begin line (x86_core_perf / arm_core_perf)"])

    def test_amd_uncore_verdict(self) -> None:
        core = CORE.replace("8 general slots needed, 8 counters", "4 general slots needed, "
                            "6 counters").replace(": rotated 3", ": fits")
        df = ("amd_x86_uncore_df_milan: 8 row(s), 16 counter fd(s) open via direct perf; amd_df 8 "
              "events per CPU, 4 counters, mode auto, amd_df interval 1 ms, default 1 ms: %s\n")
        self.assertEqual(run(CONFIG + core + df % "rotated 2", cls="milan-cpu"), [])
        self.assertEqual(run(CONFIG + core + df % "opened", cls="milan-cpu"),
                         ["amd_x86_uncore_df_milan begin verdict opened, class table wants rotated 2"])
        self.assertEqual(run(CONFIG + core, cls="milan-cpu"),
                         ["no amd_x86_uncore_df_milan begin line"])


class ForbiddenLines(unittest.TestCase):
    def test_each_forbidden_line_fails(self) -> None:
        for line in ("perf_util_rotate: cpu 3: enable of perf group 1 failed (Device busy); its next "
                     "read is a re-seed",
                     "x86_uncore: amd_df events cannot be split into groups of 4; its rows emit "
                     "READ_FAILED",
                     "x86_core_perf: 9 general slots cannot be split into perf groups that fit 2 "
                     "free counters; the kernel multiplexes them",
                     "x86_uncore: amd_umc_3 rotation groups could not be set up (out of memory); its "
                     "rows emit READ_FAILED"):
            problems = run(CONFIG + CORE + line + "\n")
            self.assertEqual(len(problems), 1, (line, problems))
            self.assertTrue(problems[0].startswith("forbidden line:"), problems)

    def test_contention_warn_fails_only_without_a_holder(self) -> None:
        warn = ("x86_core_perf: PMU counters shared on 4 of 64 CPUs (running 50% of solo over 10 "
                "collects); possible holders: vtune(77)\n")
        self.assertEqual(len(run(CONFIG + CORE + warn)), 1)
        self.assertEqual(run(CONFIG + CORE + warn, holders="vtune(77)"), [])

    def test_socket_coverage_warn_is_a_note_only_when_the_cpumask_really_is_short(self) -> None:
        warn = ("x86_uncore: amd_umc_<N> cpumask names 1 CPU(s) on a 2-socket node; its rows count "
                "only those sockets\n")
        core = CORE.replace("8 general slots needed, 8 counters", "4 general slots needed, "
                            "6 counters").replace(": rotated 3", ": fits")
        umc = ("amd_x86_uncore_df_genoa: 12 row(s), 24 counter fd(s) open via direct perf; "
               "amd_umc_<N> 2 events per CPU, 4 counters: fits\n")
        journal = CONFIG + core + umc + warn
        self.assertEqual(run(journal, cls="genoa", coverage=(1, 2)), [])
        self.assertEqual(len(run(journal, cls="genoa", coverage=(2, 2))), 1)
        self.assertEqual(len(run(journal, cls="genoa")), 1)


class RunSlice(unittest.TestCase):
    def test_journal_since_the_last_daemon_start(self) -> None:
        text = "x\n-- Boot --\nold\nStarted hpcperfstats.service - HPCPerfStats\nnew\n"
        self.assertEqual(jc.last_run(text), "new\n")
        self.assertEqual(jc.last_run("only\n"), "only\n")

    def test_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            j, c = Path(td) / "j", Path(td) / "c"
            c.write_text(CONF, encoding="utf-8")
            j.write_text(CONFIG + CORE, encoding="utf-8")
            args = ["--journal", str(j), "--conf", str(c), "--mode", "auto", "--class", "spr"]
            self.assertEqual(jc.main(args), 0)
            j.write_text(CONFIG, encoding="utf-8")
            self.assertEqual(jc.main(args), 1)
            j.write_text("", encoding="utf-8")
            self.assertEqual(jc.main(args), 2)


START = "systemd[1]: Started hpcperfstats.service - Job-level Monitoring Service.\n"
HOURLY = ("hpcperfstatsd: hourly status: buffered=0/20 processed=120 sent=120 resent=0 "
          "rmq_fail_delta connect=0 queue=0 publish=0 (total connect=0 queue=0 publish=0) "
          "ring_resend_fail_delta=0 ib_mad_fail_delta=0 nvidia_zero_delta=0 "
          "opa_mad_fail_delta=%d pmu_contention_enter_delta=0 (total ring_resend=0 ib_mad=0 "
          "nvidia_zero=0 opa_mad=0 pmu_contention_enter=0) spooled=0 spool_bytes=0 "
          "spool_dropped=0 spool_fallback=0 spool_bad=0\n")
RCONF = "sample_freq 30\nsample_freq_slow 600\ncpu_counter_mode reduced\n"
RCONFIG = CONFIG.replace("cpu_counter_mode=auto", "cpu_counter_mode=reduced")
RCORE = CORE.replace("requested auto", "requested reduced")


def release(journal: str, conf: str = RCONF, cls: str = "spr") -> tuple[list[str], list[str]]:
    """journal_check release-mode (problems, notes) over a multi-run journal."""
    return jc.check_release(journal, jc.parse_conf(conf), cls, jc.conf_mode(jc.parse_conf(conf)))


class ReleaseJournal(unittest.TestCase):
    """The post-run's check over the 20 h release journal: one daemon run per harness leg, some
    legs with host_cpu_hw disabled (no begin line)."""

    LEGS = (START + RCONFIG + RCORE + HOURLY % 0 + START + RCONFIG + START + RCONFIG + RCORE
            + HOURLY % 0)

    def test_every_leg_passes_and_legs_without_the_collector_are_skipped(self) -> None:
        self.assertEqual(release(self.LEGS), ([], []))

    def test_a_config_or_verdict_mismatch_in_any_leg_fails(self) -> None:
        bad = self.LEGS.replace(RCONFIG, RCONFIG.replace("10/0.90/600s", "2/0.90/600s"), 1)
        self.assertEqual(release(bad)[0], ["Config line pmu_contention=2/0.90/600s, conf in force "
                                           "gives 10/0.90/600s"])
        bad = self.LEGS[::-1].replace(RCORE[::-1], RCORE.replace(": rotated 3", ": opened")[::-1],
                                      1)[::-1]
        self.assertEqual(release(bad)[0],
                         ["x86_core_perf begin verdict opened, class table wants rotated 3"])

    def test_no_config_no_core_line_or_no_hourly_line_fails(self) -> None:
        self.assertEqual(release(START + RCORE + HOURLY % 0)[0],
                         ["no Config line in the window"])
        self.assertEqual(release(START + RCONFIG + HOURLY % 0)[0],
                         ["no core begin line (x86_core_perf / arm_core_perf) in any daemon run"])
        self.assertEqual(release(START + RCONFIG + RCORE)[0],
                         ["no hourly status line in the window"])

    def test_opa_mad_failures_in_an_hourly_line_fail(self) -> None:
        self.assertEqual(release(self.LEGS + HOURLY % 3)[0],
                         ["hourly opa_mad_fail_delta above 0: 3"])

    def test_contention_warn_is_judged_by_the_holders_it_names(self) -> None:
        warn = ("x86_core_perf: PMU counters shared on 2 of 2 CPUs (running 62%% of solo over 10 "
                "collects); possible holders: %s; cpu_counter_mode reduced: FLOP keys publish "
                "PMU_CONTENDED on contended CPUs\n")
        problems, notes = release(self.LEGS + warn % "perf (4 perf fds)")
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("perf (4 perf fds)", notes[0])
        problems, _ = release(self.LEGS + warn % "none found")
        self.assertEqual(len(problems), 1)
        self.assertIn("with no other perf_event holder", problems[0])

    def test_forbidden_lines_fail_in_any_leg(self) -> None:
        bad = self.LEGS.replace(START, START + "arm_core_perf: perf_util_rotate: ioctl failed\n", 1)
        self.assertEqual(len(release(bad)[0]), 1)

    def test_cli_all_runs_takes_the_mode_from_the_conf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            j, c = Path(td) / "j", Path(td) / "c"
            j.write_text(self.LEGS, encoding="utf-8")
            c.write_text(RCONF, encoding="utf-8")
            argv = ["--all-runs", "--journal", str(j), "--conf", str(c), "--class", "spr",
                    "--pmu-devices", td, "--sys-cpu", td]
            self.assertEqual(jc.main(argv), 0)
            j.write_text(self.LEGS + HOURLY % 1, encoding="utf-8")
            self.assertEqual(jc.main(argv), 1)


SPOOL_HOURLY = (HOURLY % 0).replace("spool_bad=0\n", "spool_bad=0 spool_left_s=172800\n")
TRAILER = ("hpcperfstatsd: spool %spool v=1 t=1766484000.250000 left_s=172800 bind=records "
           "unsent_records=10 cap_records=5760 spool_bytes=0 guard_bytes=2147483648 "
           "disk_avail_bytes=900000000000 rate_records_per_s=0.033333 rate_bytes_per_s=120 "
           "dropped=0 fallback=0\n")


class SpoolReport(unittest.TestCase):
    """spool_left_s= on every hourly status line and no rmq_confirm_timeout warning, judged only
    when the installed daemon has the spool report (spool_left_s= in its binary or journal)."""

    def findings(self, journal: str, built: bool = True) -> tuple[list[str], list[str]]:
        return jc.spool_report_findings(journal, built)

    def test_every_hourly_line_with_spool_left_s_passes(self) -> None:
        problems, notes = self.findings(START + SPOOL_HOURLY + SPOOL_HOURLY)
        self.assertEqual(problems, [])
        self.assertEqual(notes, ["spool report: 2 hourly line(s) with spool_left_s="])

    def test_an_hourly_line_without_spool_left_s_fails_on_a_feature_build(self) -> None:
        problems, _ = self.findings(SPOOL_HOURLY + HOURLY % 0)
        self.assertEqual(len(problems), 1)
        self.assertIn("hourly status line without spool_left_s=<int>", problems[0])
        bad = SPOOL_HOURLY.replace("spool_left_s=172800", "spool_left_s=-4")
        self.assertIn("without spool_left_s=<int>", self.findings(bad)[0][0])
        bad = SPOOL_HOURLY.replace("spool_left_s=172800", "spool_left_s=1.5")
        self.assertIn("without spool_left_s=<int>", self.findings(bad)[0][0])

    def test_no_hourly_line_in_the_window_is_not_run(self) -> None:
        problems, notes = self.findings(START + CONFIG + TRAILER)
        self.assertEqual(problems, [])
        self.assertEqual(notes, ["spool report: NOT_RUN for spool_left_s= (no hourly status line "
                                 "in the window)"])

    def test_rmq_confirm_timeout_warning_fails(self) -> None:
        for warn in ("hpcperfstatsd: ignoring invalid rmq_confirm_timeout `abc` in file "
                     "/etc/hpcperfstats/hpcperfstats.conf\n",
                     "hpcperfstatsd: WARN unknown key rmq_confirm_timeout\n"):
            problems, _ = self.findings(SPOOL_HOURLY + warn)
            self.assertEqual(len(problems), 1, warn)
            self.assertIn("rmq_confirm_timeout warning", problems[0])
        ok = "hpcperfstatsd: Setting rmq_confirm_timeout to 60 based on file /etc/x.conf\n"
        self.assertEqual(self.findings(SPOOL_HOURLY + ok)[0], [])

    def test_older_build_is_not_run_and_never_fails(self) -> None:
        problems, notes = self.findings(START + HOURLY % 0, built=False)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("spool report: NOT_RUN", notes[0])

    def test_feature_detection_reads_the_binary_or_the_journal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            new, old = Path(td) / "new", Path(td) / "old"
            # The marker straddles the read chunk boundary.
            new.write_bytes(b"\x00" * (jc.SCAN_CHUNK - 5) + b"spool_bad=%lu spool_left_s=%lld")
            old.write_bytes(b"\x00" * 100 + b"spool_bad=%lu\n")
            self.assertTrue(jc.spool_report_built(str(new), ""))
            self.assertFalse(jc.spool_report_built(str(old), HOURLY % 0))
            self.assertFalse(jc.spool_report_built(str(Path(td) / "missing"), ""))
            self.assertTrue(jc.spool_report_built(str(old), SPOOL_HOURLY))
            self.assertTrue(jc.spool_report_built(str(old), TRAILER))

    def test_cli_all_runs_fails_a_feature_build_without_the_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            j, c, b = Path(td) / "j", Path(td) / "c", Path(td) / "hpcperfstatsd"
            c.write_text(RCONF, encoding="utf-8")
            b.write_bytes(b"spool_left_s=%lld")
            legs = ReleaseJournal.LEGS
            argv = ["--all-runs", "--journal", str(j), "--conf", str(c), "--class", "spr",
                    "--pmu-devices", td, "--sys-cpu", td, "--daemon-binary", str(b)]
            j.write_text(legs, encoding="utf-8")
            self.assertEqual(jc.main(argv), 1)
            j.write_text(legs.replace(HOURLY % 0, SPOOL_HOURLY), encoding="utf-8")
            self.assertEqual(jc.main(argv), 0)
            b.write_bytes(b"older daemon")
            j.write_text(legs, encoding="utf-8")
            self.assertEqual(jc.main(argv), 0)


# Release first-fail lines of src/stats_buffer_rmq.c (rmq_note_send_failure appends the count).
BLOCKED = "RMQ broker blocks publishers (connection.blocked); sends skipped"
NACKED = "RMQ broker nacked a publish; resending unacked messages"
CONFIRM = "RMQ confirm timeout; reconnecting and resending unacked messages"


class RmqFirstFail(unittest.TestCase):
    """The broker's blocked / nack / confirm-timeout first-fail lines are a NOTE with their
    count and first timestamp on a spool-report build, never a failure: a site broker in a
    resource alarm blocks publishers by design."""

    def test_lines_in_the_window_are_notes_with_counts_and_first_time(self) -> None:
        journal = (SPOOL_HOURLY
                   + "Dec 24 10:00:01 c1 hpcperfstatsd[7]: hpcperfstatsd: %s (count=1)\n" % BLOCKED
                   + "Dec 24 11:30:00 c1 hpcperfstatsd[7]: hpcperfstatsd: %s (count=40)\n"
                   % BLOCKED
                   + "2026-12-24T10:05:00+0000 c1 hpcperfstatsd[7]: hpcperfstatsd: %s (count=3)\n"
                   % NACKED
                   + "hpcperfstatsd: %s (count=2)\n" % CONFIRM)
        problems, notes = jc.spool_report_findings(journal, True)
        self.assertEqual(problems, [])
        self.assertIn("spool report: 1 hourly line(s) with spool_left_s=", notes)
        self.assertIn("rmq first-fail (information only): %s: 2 line(s), count up to 40, first "
                      "at Dec 24 10:00:01" % BLOCKED, notes)
        self.assertIn("rmq first-fail (information only): %s: 1 line(s), count up to 3, first "
                      "at 2026-12-24T10:05:00+0000" % NACKED, notes)
        self.assertIn("rmq first-fail (information only): %s: 1 line(s), count up to 2, first "
                      "at an unknown time (no timestamp in the journal)" % CONFIRM, notes)

    def test_notes_also_without_an_hourly_line_and_beside_a_failure(self) -> None:
        line = "hpcperfstatsd: %s (count=5)\n" % NACKED
        problems, notes = jc.spool_report_findings(START + line, True)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 2)
        self.assertIn("count up to 5", notes[1])
        problems, notes = jc.spool_report_findings(HOURLY % 0 + line, True)
        self.assertEqual(len(problems), 1)
        self.assertEqual(len(notes), 1)
        self.assertIn(NACKED, notes[0])

    def test_absent_lines_give_no_note(self) -> None:
        connect = "hpcperfstatsd: RMQ connect/attach failed (count=1)\n"
        _, notes = jc.spool_report_findings(SPOOL_HOURLY + connect, True)
        self.assertEqual(notes, ["spool report: 1 hourly line(s) with spool_left_s="])

    def test_older_build_reports_nothing(self) -> None:
        problems, notes = jc.spool_report_findings(
            HOURLY % 0 + "hpcperfstatsd: %s (count=1)\n" % BLOCKED, False)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)
        self.assertNotIn(BLOCKED, notes[0])

    def test_cli_verdict_and_exit_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            j, c, b = Path(td) / "j", Path(td) / "c", Path(td) / "hpcperfstatsd"
            c.write_text(RCONF, encoding="utf-8")
            b.write_bytes(b"spool_left_s=%lld")
            legs = ReleaseJournal.LEGS.replace(HOURLY % 0, SPOOL_HOURLY)
            argv = ["--all-runs", "--journal", str(j), "--conf", str(c), "--class", "spr",
                    "--pmu-devices", td, "--sys-cpu", td, "--daemon-binary", str(b)]
            j.write_text(legs + "hpcperfstatsd: %s (count=9)\n" % BLOCKED, encoding="utf-8")
            self.assertEqual(jc.main(argv), 0)

    def test_messages_match_the_daemon_source(self) -> None:
        src = (MONITOR / "src" / "stats_buffer_rmq.c").read_text(encoding="utf-8")
        self.assertEqual(jc.RMQ_FIRST_FAIL, (BLOCKED, NACKED, CONFIRM))
        for msg in jc.RMQ_FIRST_FAIL:
            self.assertIn('"%s"' % msg, src)
        self.assertIn('ERROR("%s (count=%lu)\\n", msg, count);', src)


OPA_SCHEMA = ("$sentinels 4\n!host_opa port_xmit_data,E port_rcv_data,E port_xmit_pkts,E "
              "port_rcv_pkts,E port_xmit_wait,E\n")
LATCH = ("host_opa hfi1_0/1: classic sysfs data counters unusable; reading the STL PMA over "
         "libibumad (umad0)\n")
# Captured shape of `opapmaquery -o getdatacounters` (opa-basic-tools): data in flits, packets.
OPAPMAQUERY_OUT = """Port 1 Data Counters
    Xmit Data                    1 MB (150 Flits)
    Rcv Data                     2 MB (250 Flits)
    Xmit Pkts                    15
    Rcv Pkts                     25
"""


class OpaPma(unittest.TestCase):
    def setUp(self) -> None:
        from lib import opa_pma_check as op

        self.op = op
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "shm").mkdir()
        (self.root / "shm" / "schema").write_text(OPA_SCHEMA, encoding="utf-8")
        self.sample(100, 200, 10, 20)

    def tearDown(self) -> None:
        self.td.cleanup()

    def sample(self, xd: int, rd: int, xp: int, rp: int, ts: int = 1000) -> None:
        (self.root / "shm" / "full").write_text(
            "\n%d.000000 - h\nhost_opa hfi1_0/1 @full %d %d %d %d 0\n" % (ts, xd, rd, xp, rp),
            encoding="utf-8")

    def port(self, classic: bool) -> None:
        d = self.root / "sys" / "class" / "infiniband" / "hfi1_0" / "ports" / "1" / "counters"
        d.mkdir(parents=True, exist_ok=True)
        if classic:
            for k in ("port_xmit_data", "port_rcv_data"):
                (d / k).write_text("5\n", encoding="utf-8")

    def test_parse_opapmaquery_takes_flits_and_packets(self) -> None:
        self.assertEqual(self.op.parse_opapmaquery(OPAPMAQUERY_OUT), {
            "port_xmit_data": 150, "port_rcv_data": 250, "port_xmit_pkts": 15, "port_rcv_pkts": 25})
        self.assertEqual(self.op.parse_opapmaquery("garbage"), {})

    def test_bracket(self) -> None:
        a = {"port_xmit_data": 100, "port_rcv_data": 200, "port_xmit_pkts": 10, "port_rcv_pkts": 20}
        b = {"port_xmit_data": 300, "port_rcv_data": 300, "port_xmit_pkts": 30, "port_rcv_pkts": 30}
        q = self.op.parse_opapmaquery(OPAPMAQUERY_OUT)
        self.assertEqual(self.op.bracket("hfi1_0/1", a, q, b), [])
        b["port_rcv_data"] = 240
        self.assertEqual(self.op.bracket("hfi1_0/1", a, q, b),
                         ["hfi1_0/1 port_rcv_data: opapmaquery 250 outside the daemon samples [200, 240]"])
        a["port_xmit_pkts"] = -3
        self.assertIn("hfi1_0/1 port_xmit_pkts: daemon sample is sentinel -3 (READ_FAILED), "
                      "not a value", self.op.bracket("hfi1_0/1", a, q, b))

    def test_opa100_port_passes_without_the_latch_and_fails_with_it(self) -> None:
        self.port(classic=True)
        args = ["--shm", str(self.root / "shm"), "--sys-root", str(self.root / "sys")]
        j = self.root / "j"
        j.write_text("hourly status: opa_mad_fail_delta=0 x\n", encoding="utf-8")
        self.assertEqual(self.op.main(args + ["--journal", str(j)]), 0)
        j.write_text(LATCH, encoding="utf-8")
        self.assertEqual(self.op.main(args + ["--journal", str(j)]), 1)

    def test_cn5000_needs_the_latch_and_no_mad_failures(self) -> None:
        self.port(classic=False)
        j = self.root / "j"
        args = ["--shm", str(self.root / "shm"), "--sys-root", str(self.root / "sys"),
                "--journal", str(j), "--opapmaquery", str(self.root / "missing")]
        j.write_text("", encoding="utf-8")
        self.assertEqual(self.op.main(args), 1)
        j.write_text(LATCH + "hourly status: opa_mad_fail_delta=3 x\n", encoding="utf-8")
        self.assertEqual(self.op.main(args), 1)
        j.write_text(LATCH, encoding="utf-8")
        self.assertEqual(self.op.main(args), 2)

    def test_cn5000_bracket_against_a_fake_opapmaquery(self) -> None:
        import threading

        self.port(classic=False)
        j = self.root / "j"
        j.write_text(LATCH, encoding="utf-8")
        tool = self.root / "opapmaquery"
        tool.write_text("#!/bin/sh\necho \"$*\" >%s/args\ncat <<'EOF'\n%sEOF\n" % (
            self.root, OPAPMAQUERY_OUT), encoding="utf-8")
        tool.chmod(0o755)
        ticks = [(1001, 120, 220, 12, 22), (1002, 400, 400, 40, 40)]

        def writer() -> None:
            import time
            for t in ticks:
                time.sleep(0.6)
                self.sample(t[1], t[2], t[3], t[4], ts=t[0])

        th = threading.Thread(target=writer)
        th.start()
        rc = self.op.main(["--shm", str(self.root / "shm"), "--sys-root", str(self.root / "sys"),
                           "--journal", str(j), "--opapmaquery", str(tool), "--wait-max", "5"])
        th.join()
        self.assertEqual(rc, 0)
        self.assertEqual((self.root / "args").read_text().split(), ["-o", "getdatacounters", "-h", "1",
                                                                   "-p", "1", "-n", "0x2"])

    def test_cn5000_stalled_samples_name_the_wait_and_the_mirror_ages(self) -> None:
        """c512-122 (CN5000) 2026-12-22 printed only 'daemon samples did not advance within
        150 s': neither which wait (before or after the opapmaquery read) nor whether the daemon,
        a header-only collect (schema) or the reader stalled. The FAIL line now says both."""
        self.port(classic=False)
        j = self.root / "j"
        j.write_text(LATCH, encoding="utf-8")
        tool = self.root / "opapmaquery"
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(0o755)
        status, lines = self.op.check(str(self.root / "shm"), LATCH, str(self.root / "sys"),
                                      str(tool), 0.3)
        self.assertEqual(status, "FAIL")
        self.assertRegex(lines[-1], r"^FAIL daemon samples did not advance within 0.3 s before "
                                    r"the opapmaquery read \(mirror ages: fast missing, full \d+ s "
                                    r"old, schema \d+ s old\)$")

    def test_no_host_opa_is_not_run(self) -> None:
        (self.root / "shm" / "schema").write_text("$sentinels 4\n!host_cpu k,E\n", encoding="utf-8")
        j = self.root / "j"
        j.write_text("", encoding="utf-8")
        self.assertEqual(self.op.main(["--shm", str(self.root / "shm"), "--journal", str(j)]), 2)


class DramOracle(unittest.TestCase):
    def setUp(self) -> None:
        from lib import dram_oracle as do

        self.do = do
        self.td = tempfile.TemporaryDirectory()
        self.dev = Path(self.td.name)

    def tearDown(self) -> None:
        self.td.cleanup()

    def pmu(self, name: str) -> None:
        (self.dev / name).mkdir()

    def test_umc_events_split_read_and_write_per_pmu(self) -> None:
        for n in (0, 1):
            self.pmu("amd_umc_%d" % n)
        plan = self.do.plan(str(self.dev), "amd_x86_uncore_df_turin")
        self.assertEqual(plan["kinds"], {"read": "dram_read_beats", "write": "dram_write_beats"})
        self.assertEqual(sorted(plan["events"]["read"]), ["amd_umc_0/event=0xa,rdwrmask=1/",
                                                         "amd_umc_1/event=0xa,rdwrmask=1/"])
        self.assertEqual(plan["events"]["write"][0], "amd_umc_0/event=0xa,rdwrmask=2/")

    def test_milan_df_channels_combine_read_and_write(self) -> None:
        self.pmu("amd_df")
        plan = self.do.plan(str(self.dev), "amd_x86_uncore_df_milan")
        self.assertEqual(plan["kinds"], {"data": "dram_data_beats"})
        self.assertEqual(len(plan["events"]["data"]), 8)
        self.assertEqual(plan["events"]["data"][1], "amd_df/event=0x47,umask=0x38/")

    def test_zen5_df_fallback_and_no_amd_pmu(self) -> None:
        self.pmu("amd_df")
        plan = self.do.plan(str(self.dev), "amd_x86_uncore_df_genoa")
        self.assertEqual(plan["events"]["read"][11], "amd_df/event=0x2df,umask=0xffe/")
        self.assertEqual(plan["events"]["write"][0], "amd_df/event=0x1f,umask=0xfff/")
        self.assertIsNone(self.do.plan(str(self.dev / "none"), "amd_x86_uncore_df_genoa"))
        self.assertIsNone(self.do.plan(str(self.dev), None))

    def test_perf_sums_per_kind(self) -> None:
        self.pmu("amd_umc_0")
        self.pmu("amd_umc_1")
        plan = self.do.plan(str(self.dev), "amd_x86_uncore_df_turin")
        text = ("100,,amd_umc_0/event=0xa,rdwrmask=1/,1000,100.00,,\n"
                "150,,amd_umc_1/event=0xa,rdwrmask=1/,1000,100.00,,\n"
                "7,,amd_umc_0/event=0xa,rdwrmask=2/,1000,100.00,,\n"
                "<not counted>,,amd_umc_1/event=0xa,rdwrmask=2/,0,0.00,,\n")
        got = self.do.perf_counts(text, plan)
        self.assertEqual(got["read"], 250)
        self.assertIsNone(got["write"])

    def test_verdict_within_two_percent(self) -> None:
        self.assertEqual(self.do.verdict("read", 1.015e9, 1.0e9, 0.02)[0], "PASS")
        status, line = self.do.verdict("read", 1.03e9, 1.0e9, 0.02)
        self.assertEqual(status, "FAIL")
        self.assertIn("1.030", line)
        self.assertEqual(self.do.verdict("write", None, 1.0e9, 0.02)[0], "NOT_RUN")
        self.assertEqual(self.do.verdict("write", 5.0, 0.0, 0.02)[0], "NOT_RUN")

    def test_limit_per_source_umc_two_percent_df_five(self) -> None:
        self.pmu("amd_umc_0")
        self.pmu("amd_df")
        turin = self.do.plan(str(self.dev), "amd_x86_uncore_df_turin")
        milan = self.do.plan(str(self.dev), "amd_x86_uncore_df_milan")
        self.assertEqual(self.do.limit_for(turin, None), 0.02)
        self.assertEqual(self.do.limit_for(milan, None), 0.05)
        (self.dev / "amd_umc_0").rmdir()
        genoa_df = self.do.plan(str(self.dev), "amd_x86_uncore_df_genoa")
        self.assertEqual(self.do.limit_for(genoa_df, None), 0.05)
        self.assertEqual(self.do.limit_for(milan, 0.03), 0.03)

    def test_window_sized_for_rotated_rows(self) -> None:
        self.assertEqual(self.do.window_seconds(60, 1, 30.0), 60)
        # The rotation window stays at the 2% bound under the 5% DF limit; the extra tolerance
        # covers perf's own multiplexing.
        self.assertEqual(self.do.window_seconds(60, 2, 30.0), 1500)

    def test_cli_not_run_without_an_amd_dram_pmu(self) -> None:
        shm = self.dev / "shm"
        shm.mkdir()
        (shm / "schema").write_text("!host_cpu_hw k,E\n", encoding="utf-8")
        self.assertEqual(self.do.main(["--shm", str(shm), "--pmu-devices", str(self.dev)]), 2)


if __name__ == "__main__":
    unittest.main()

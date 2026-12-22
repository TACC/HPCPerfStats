#!/usr/bin/env python3
"""scripts/campaign_verify_node.sh on a fake checkout with stub commands on PATH.

The script replaces two operator paste blocks (pastes over 4 KB lose lines on cluster nodes,
c313-031 2026-11-23). These tests lock its gates, the GPU branches, the second cpu_counter_mode
pass per arch (x86_64 full, aarch64 and gb200 reduced), the guarded debug RPM erase in a visit and
the package removal of a standalone run. Python 3.6 compatible (run by `make check` on EL8 nodes).
"""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "campaign_verify_node.sh"
GENOA = "AMD EPYC 9684X 96-Core Processor"
MILAN = "AMD EPYC 7763 64-Core Processor"
GB_ROW = "{10, 0, 128, {128, 256, 512, 8192, 128}}"

STUBS = {
    "hostname": '[ "$1" = -f ] && echo c317-001.ls6.example || echo c317-001',
    "git": ('echo "git $*" >>"$CALLS"; '
            '[ "$1" = rev-parse ] && echo "${HEAD_SHA:-abc1234def}"; true'),
    "lscpu": ('case "$1" in -p=*) printf "# CPU,SOCKET\\n0,0\\n1,0\\n2,1\\n";; '
              '*) printf "Model name:  %s\\nSocket(s): 2\\n" "$CPU_MODEL";; esac'),
    "nvidia-smi": ('if [ "$1" = -L ]; then i=0; while [ "$i" -lt "${NGPU:-0}" ]; do '
                   'echo "GPU $i: NVIDIA A100"; i=$((i + 1)); done; else echo "0, A100"; fi'),
    # A (re)start: the new daemon writes its first full a moment after systemctl returned (the
    # previous daemon's full stays until then, Type=simple).
    "systemctl": ('echo "systemctl $*" >>"$CALLS"; [ "$1" = is-active ] && echo active; '
                  'case "$1" in start|restart) (/bin/sleep 0.2; printf "%s 1 c317-001\\n'
                  'nvidia_gpu 0 @full 5 7 9\\n" "$(date +%s.%N)" >"$HPCS_DEBUG_SHM/full.n"; '
                  '/bin/mv "$HPCS_DEBUG_SHM/full.n" "$HPCS_DEBUG_SHM/full") & ;; esac; true'),
    # Installed until an `rpm -e`; `rpm -q` then exits 1 like rpm does.
    "rpm": ('echo "rpm $*" >>"$CALLS"; case "$1" in -e) touch "$CALLS.erased";; '
            '-q) [ -e "$CALLS.erased" ] && { echo "package hpcperfstatsd is not installed"; '
            'exit 1; };; esac; echo hpcperfstatsd-3.1-1.el8.x86_64'),
    "timeout": 'shift; exec "$@"',
    # LATE_SRC: the daemon restart left `fast` missing; it reappears at the 3rd sleep.
    "sleep": ('echo "sleep $*" >>"$CALLS"; if [ -n "${LATE_SRC:-}" ]; then '
              'n=$(grep -c "^sleep" "$CALLS"); [ "$n" -ge 3 ] && '
              'cp "$LATE_SRC" "$HPCS_DEBUG_SHM/fast"; fi; true'),
    "perf": 'echo "perf $*" >>"$CALLS"; echo "7,,amd_df/event=0x1f,umask=0xffe/"',
    "taskset": "true",
    "dcgmi": 'echo "dcgmi $*"',
    "cmake": "true",
    "dcgmproftester13": 'echo "tester $*" >>"$CALLS"; exit "${TESTER_RC:-0}"',
    "uname": 'echo "${UNAME_M:-x86_64}"',
}
TREE_SCRIPTS = {
    "site_conf.sh": 'echo "site_conf $*" >>"$CALLS"; exit "${GUARD_RC:-0}"',
    "prepare_rpmbuild_ls6.sh": ('echo "prep ls6 $* fleet=$HPCS_BUNDLE_FLEET '
                                'allow=${HPCS_ALLOW_DEFAULT_BROKER:-}" >>"$CALLS"; '
                                'exit "${PREP_RC:-0}"'),
    "prepare_rpmbuild_stampede3.sh": ('echo "prep stampede3 $* fleet=$HPCS_BUNDLE_FLEET" '
                                      '>>"$CALLS"; exit "${PREP_RC:-0}"'),
    "prepare_rpmbuild_dirs.sh": ('echo "prep dirs $* fleet=${HPCS_BUNDLE_FLEET:-}" >>"$CALLS"; '
                                 'exit "${PREP_RC:-0}"'),
    "prepare_rpmbuild_horizon.sh": ('echo "prep horizon $* fleet=$HPCS_BUNDLE_FLEET" >>"$CALLS"; '
                                    'exit "${PREP_RC:-0}"'),
    "rpm_debug_shm_verify.sh": (
        'echo "verify RPM_BUILD=$RPM_BUILD checks=${PERF_RAW_FLOPS_CHECK-on}'
        '${SCF_PERF_CHECK-on}${PMU_SHARING_CHECK-on}${FP_SLICES_CHECK-on} '
        'skip=${SKIP_INSTALL:-0} rd=${REPORT_DIR##*/} '
        'mode=$(grep -c "^cpu_counter_mode " "$HPCS_ETC_CONF") '
        'pkg=${PACKAGED_CONF:-} full=$(cut -d" " -f1 "$HPCS_DEBUG_SHM/full" | head -n 1)" '
        '>>"$CALLS"; '
        'if [ -n "${SKIP_INSTALL:-}" ] && [ -n "${KILL_FULL:-}" ]; then kill -TERM "$PPID"; fi; '
        'if [ -n "${SKIP_INSTALL:-}" ]; then exit "${FULL_RC:-0}"; fi; '
        'if [ -n "${WRITE_JSON:-}" ]; then mkdir -p "$REPORT_DIR"; '
        'printf \'%s\' "$WRITE_JSON" >"$REPORT_DIR/correctness_c317-001_x.json"; '
        # Whole-second mtime: a report written in the same second as the start marker
        # (i618-141 make check 2026-12-06) must still be picked up.
        'touch -d "@$(date +%s)" "$REPORT_DIR/correctness_c317-001_x.json"; fi; '
        'exit "${VERIFY_RC:-0}"'),
    "canary_gemm_load.sh": "true",
}
SPOOL = ('echo "spool conf=$HPCS_DAEMON_CONF" >>"$CALLS"; echo "conf restored"; '
         'echo "${SPOOL_VERDICT:-PASS spool_drain: segments=2 drained in 0.4 s}"; '
         'exit "${SPOOL_RC:-0}"')
# Real tools the script and the stubs use; PATH holds only these and the stubs, so a host
# dcgmproftester / nvidia-smi / perf never leaks in.
BASE_TOOLS = ("bash", "awk", "cat", "chmod", "cp", "cut", "date", "dirname", "echo", "env", "find",
              "grep", "head", "ln", "ls", "mkdir", "paste", "python3", "rm", "rmdir", "sed", "sort",
              "tail", "touch", "tr", "uniq", "wc", "xargs")
JSON = ('{"overall": "PASS", "counts": {"PASS": 1}, "capability_slug": "x86perf", '
        '"checks": [{"status": "PASS", "name": "memory_bw", "ratio": 1.0, "reason": null}]}')


def _exe(path, body):
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class CampaignVerifyNode(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.mon = self.tmp / "w" / "monitor"
        scripts = self.mon / "scripts"
        (scripts / "fleet").mkdir(parents=True)
        shutil.copy(str(SCRIPT), str(scripts / SCRIPT.name))
        (scripts / "lib").mkdir()
        shutil.copy(str(SCRIPT.parent / "lib" / "node_check_common.sh"), str(scripts / "lib"))
        for name, body in TREE_SCRIPTS.items():
            _exe(scripts / name, body)
        (self.mon / "measurement" / "bin").mkdir(parents=True)
        (self.mon / "measurement" / "lib").mkdir()
        shutil.copy(str(SCRIPT.parents[1] / "measurement" / "lib" / "remove_package.sh"),
                    str(self.mon / "measurement" / "lib"))
        _exe(self.mon / "measurement" / "bin" / "spool_drain_check.sh", SPOOL)
        for marker in ("stampede3", "ls6", "horizon"):
            (scripts / "fleet" / (marker + ".force")).touch()
        src = self.mon / "src"
        src.mkdir()
        (src / "hpcperfstats.conf").write_text(
            "server stats.example\nqueue ls6\nport 5672\nuser guest\npassword secret\n"
            "sample_freq 600\n")
        (self.mon / "hpcperfstats.spec").write_text("Name: hpcperfstats\n")
        (src / "job_shared_emit.c").write_text("void job_gpu_assign_job_set(void);\n")
        (src / "amd_x86_uncore_df.c").write_text("/* genoa uses x86_uncore_profile_umc */\n")
        (src / "nvidia_gpu_estimate.c").write_text("  " + GB_ROW + ",\n")
        stubs = self.tmp / "stubs"
        stubs.mkdir()
        for name, body in STUBS.items():
            _exe(stubs / name, body)
        sysbin = self.tmp / "sysbin"
        sysbin.mkdir()
        for tool in BASE_TOOLS:
            os.symlink(shutil.which(tool), str(sysbin / tool))
        shm = self.tmp / "shm"
        shm.mkdir()
        (shm / "schema").write_text("$cpu_counter_mode reduced auto\n"
                                    "!nvidia_gpu sm_active,E fp64,E,R=S power,E\n")
        (self.tmp / "pmu" / "cpu").mkdir(parents=True)
        self.mux = self.tmp / "pmu" / "cpu" / "perf_event_mux_interval_ms"
        self.mux.write_text("1\n")
        (shm / "fast").write_text("100.0 1 c317-001\nnvidia_gpu 0 @fast 5 9\n")
        (shm / "full").write_text("100.0 1 c317-001\nnvidia_gpu 0 @full 5 7 9\n")
        for d in ("bak", "tmp"):
            (self.tmp / d).mkdir()
        self.etc_conf = self.tmp / "hpcperfstats.conf"
        self.etc_conf.write_text("sample_freq 30\nsample_freq_slow 60\n")
        # What remove_monitor_package deletes: the package's conf dir and sysconfig, and the
        # broker keys a full visit's overhead run reads after the verify.
        self.etc_dir = self.tmp / "etc_hpcperfstats"
        self.etc_dir.mkdir()
        for name in ("hpcperfstats.conf", "hpcperfstats.conf.rpmsave"):
            (self.etc_dir / name).write_text("server x\n")
        self.sysconfig = self.tmp / "sysconfig_hpcperfstatsd"
        for path in (self.sysconfig, Path(str(self.sysconfig) + ".rpmsave")):
            path.write_text("HPCPERFSTATS_OPTS=\n")
        self.broker = self.tmp / "hps_campaign" / "broker.conf"
        self.broker.parent.mkdir()
        self.broker.write_text("server x\n")
        # The debug daemon's unsent spool, which the removal deletes and a visit keeps.
        self.dump_dir = self.tmp / "var_lib_hps" / "dump"
        self.dump_dir.mkdir(parents=True)
        (self.dump_dir / "spool-1.sfs").write_text("x\n")

    def tearDown(self):
        shutil.rmtree(str(self.tmp))

    def run_node(self, node="ls6", cpu=MILAN, **env):
        full = {"PATH": "{}:{}".format(self.tmp / "stubs", self.tmp / "sysbin"),
                "HOME": str(self.tmp), "CALLS": str(self.tmp / "calls"), "CPU_MODEL": cpu,
                "HPCS_CONF_BAK_DIR": str(self.tmp / "bak"), "HPCS_TMP": str(self.tmp / "tmp"),
                "HPCS_DEBUG_SHM": str(self.tmp / "shm"),
                "HPCS_PMU_DEVICES": str(self.tmp / "pmu"),
                "HPCS_CMAKE_ROOT": str(self.tmp / "cmake"),
                "HPCS_ETC_CONF": str(self.tmp / "hpcperfstats.conf"),
                "HPCS_ETC_DIR": str(self.etc_dir), "HPCS_SYSCONFIG": str(self.sysconfig),
                "HPCS_DUMP_DIR": str(self.dump_dir),
                # As campaign_joint_node.sh runs it; the standalone tests clear it.
                "HPCS_VISIT_REMOVES": "1"}
        full.update(env)
        args = ["bash", str(self.mon / "scripts" / SCRIPT.name)] + ([node] if node else [])
        res = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             universal_newlines=True, env=full, cwd=str(self.tmp),
                             timeout=60, check=False)
        path = self.tmp / "calls"
        self.calls = path.read_text() if path.exists() else ""
        return res

    def assert_erased(self, res):
        self.assertIn("== erasing debug RPM", res.stdout, res.stdout + res.stderr)
        self.assertIn("systemctl stop hpcperfstats", self.calls)
        self.assertIn("rpm -e hpcperfstatsd", self.calls)

    def assert_confs_kept(self):
        self.assertTrue((self.etc_dir / "hpcperfstats.conf.rpmsave").exists())
        self.assertTrue(self.sysconfig.exists())
        self.assertTrue(self.broker.exists())
        self.assertTrue(self.dump_dir.exists())

    def assert_removed(self, res):
        self.assertIn("== removed hpcperfstatsd and {} (rpm -q: not installed)".format(
            self.etc_dir), res.stdout, res.stdout + res.stderr)
        self.assertIn("systemctl stop hpcperfstats", self.calls)
        self.assertIn("rpm -e hpcperfstatsd", self.calls)
        self.assertFalse(self.etc_dir.exists())
        self.assertEqual(sorted(p.name for p in self.tmp.glob("sysconfig_hpcperfstatsd*")), [])
        self.assertFalse(self.broker.exists())
        self.assertFalse(self.dump_dir.parent.exists())
        self.assertNotIn("KEEP", res.stdout)

    def assert_kept(self, res, keep_line):
        self.assertIn(keep_line, res.stdout, res.stdout + res.stderr)
        self.assertNotIn("erasing", res.stdout)
        self.assertNotIn("rpm -e", self.calls)
        self.assertNotIn("systemctl stop", self.calls)
        self.assertIn("rpm -q hpcperfstatsd", self.calls)

    def test_unknown_or_missing_node_type_is_a_usage_error(self):
        for node in ("", "frontera"):
            res = self.run_node(node=node)
            self.assertEqual(res.returncode, 2)
            self.assertIn("usage:", res.stderr)
            self.assertEqual(self.calls, "")

    def test_milan_without_gpu_verifies_and_erases(self):
        res = self.run_node()
        out = res.stdout
        self.assertIn("in {}\n".format(self.mon), out)
        self.assertIn("site keys: server queue port user password", out)
        self.assertNotIn("secret", out + res.stderr)
        site = self.mon / "site" / "hpcperfstats.site.conf"
        self.assertEqual(stat.S_IMODE(site.stat().st_mode), 0o600)
        self.assertNotIn("sample_freq", site.read_text())
        self.assertEqual(len(list((self.tmp / "bak").glob("hps-conf.bak.*"))), 1)
        fleet = self.mon / "scripts" / "fleet"
        self.assertEqual(sorted(p.name for p in fleet.iterdir()), ["ls6.force"])
        self.assertIn("git checkout -- src/hpcperfstats.conf hpcperfstats.spec\n"
                      "git pull --ff-only", self.calls)
        self.assertIn("genoa=0", out)
        self.assertIn("== checkout ok\n", out)
        self.assertNotIn("== 2a.", out)
        self.assertNotIn("perf ", self.calls)
        self.assertIn("prep ls6 --debug-build fleet=ls6 allow=\n", self.calls)
        self.assertIn("verify RPM_BUILD=1 checks=onononon", self.calls)
        self.assertIn("== prep rc=0", out)
        self.assertIn("== verify rc=0", out)
        self.assertIn("no GPU: GPU step skipped", out)
        self.assertNotIn("tester ", self.calls)
        self.assert_erased(res)
        self.assertTrue((self.tmp / "tmp" / "hps-cc-c317-001" / "verify.log").exists())

    def test_milan_does_not_need_the_genoa_commit(self):
        (self.mon / "src" / "amd_x86_uncore_df.c").write_text("/* zen3 only */\n")
        self.assert_erased(self.run_node())

    def test_genoa_dram_oracle_runs_inside_the_verify(self):
        # The DRAM oracle (perf on the daemon's amd_umc_<N> / amd_df events against its chan
        # rows) needs the debug daemon running, so it is the verify's dram_oracle check
        # (tests/test_node_checks.py); this script runs no perf of its own.
        res = self.run_node(cpu=GENOA)
        self.assertIn("genoa=1", res.stdout)
        self.assertNotIn("== 2a.", res.stdout)
        self.assertNotIn("perf ", self.calls)
        self.assert_erased(res)

    def test_genoa_gate_stops_without_the_df_commit(self):
        (self.mon / "src" / "amd_x86_uncore_df.c").write_text("/* zen3 only */\n")
        res = self.run_node(cpu=GENOA)
        self.assertIn("== STOP: checkout too old (Genoa needs its commit)", res.stdout)
        self.assertNotIn("prep ", self.calls)
        self.assertNotIn("site_conf", self.calls)
        self.assertIn("NOTE localhost broker: no DB rows", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=x gpu=x mode2=0")

    def test_missing_shared_emit_commit_stops_both_node_types(self):
        (self.mon / "src" / "job_shared_emit.c").write_text("/* old */\n")
        res = self.run_node()
        self.assertIn("== STOP: checkout too old", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=x gpu=x mode2=0")
        res = self.run_node(node="gb200")
        self.assertIn("== STOP: GB200 peak change not pulled yet", res.stdout)
        self.assertNotIn("prep ", self.calls)

    def test_gpu_present_runs_four_loads_and_erases(self):
        res = self.run_node(NGPU="2")
        out = res.stdout
        self.assertIn("gpus=2", out)
        self.assertIn("== idle\n@fast ts 100.0\ndev 0 sm_active=5\n", out)
        self.assertIn("@full ts 100.0\ndev 0 sm_active=5 fp64=7\n", out)
        loads = [ln.split("-t ")[1].split()[0] for ln in self.calls.splitlines()
                 if ln.startswith("tester --no-dcgm-validation")]
        self.assertEqual(loads, ["1006", "1007", "1008", "1004"])
        self.assertEqual(out.count("tester rc=0"), 4)
        self.assertIn("== idle after", out)
        self.assert_erased(res)

    def test_snap_waits_for_a_mirror_the_restart_removed(self):
        # c122-018 2026-11-24: right after the verify, fast was missing for 89 s (the daemon
        # unlinks it at startup) and the first snap read failed.
        late = self.tmp / "late_fast"
        (self.tmp / "shm" / "fast").rename(late)
        res = self.run_node(NGPU="1", LATE_SRC=str(late))
        self.assertIn("== idle\n@fast ts 100.0\ndev 0 sm_active=5\n", res.stdout,
                      res.stdout + res.stderr)
        self.assertNotIn("shm/fast", res.stderr)
        self.assertEqual(self.calls.count("sleep 1\n"), 3)

    def test_snap_gives_up_on_a_missing_mirror_after_60_polls(self):
        (self.tmp / "shm" / "fast").unlink()
        res = self.run_node(NGPU="1")
        self.assertIn("== idle after", res.stdout)
        self.assertIn("shm/fast", res.stderr)
        polls = self.calls.count("sleep 1\n")
        self.assertTrue(polls > 0 and polls % 60 == 0, polls)
        self.assert_erased(res)

    def test_gpu_present_without_tester_keeps_the_rpm(self):
        (self.tmp / "stubs" / "dcgmproftester13").unlink()
        res = self.run_node(NGPU="1")
        self.assertIn("STOP no dcgmproftester", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0 gpu=x mode2=0")

    def test_gpu_present_without_debug_shm_keeps_the_rpm(self):
        (self.tmp / "shm" / "schema").unlink()
        res = self.run_node(NGPU="1")
        self.assertIn("STOP no debug shm", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0 gpu=x mode2=0")

    def test_failed_verify_keeps_the_rpm(self):
        res = self.run_node(VERIFY_RC="1")
        self.assertIn("== verify rc=1", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=1 gpu=0 mode2=0")

    def test_failed_prepare_skips_verify_and_keeps_the_rpm(self):
        res = self.run_node(PREP_RC="1")
        self.assertIn("== prep rc=1", res.stdout)
        self.assertNotIn("verify RPM_BUILD", self.calls)
        self.assertNotIn("== 3.", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=x gpu=x mode2=0")

    def test_failed_fleet_guard_allows_the_default_broker(self):
        res = self.run_node(GUARD_RC="1")
        self.assertIn("NOTE localhost broker: no DB rows", res.stdout)
        self.assertIn("prep ls6 --debug-build fleet=ls6 allow=1", self.calls)

    def test_correctness_json_is_summarized(self):
        res = self.run_node(WRITE_JSON=JSON)
        self.assertIn("PASS {'PASS': 1} x86perf", res.stdout)
        self.assertIn("PASS     memory_bw        1.000", res.stdout)

    def test_gb200_verifies_with_checks_off_then_tensor_load(self):
        res = self.run_node(node="gb200")
        out = res.stdout
        self.assertIn("== checkout ok (GB200 peaks)", out)
        self.assertNotIn("genoa=", out)
        fleet = self.mon / "scripts" / "fleet"
        self.assertEqual(sorted(p.name for p in fleet.iterdir()), ["horizon.force"])
        self.assertIn("prep horizon --debug-build fleet=horizon", self.calls)
        self.assertIn("verify RPM_BUILD=1 checks=0000", self.calls)
        self.assertIn("tester --no-dcgm-validation -t 1004 -d 120", self.calls)
        self.assertIn("tester rc=0", out)
        self.assertIn("== 4. cleanup (only if verify, tester and second mode rc=0)", out)
        self.assert_erased(res)

    def test_gb200_without_the_peak_row_stops(self):
        (self.mon / "src" / "nvidia_gpu_estimate.c").write_text("  {9, 0, 128},\n")
        res = self.run_node(node="gb200")
        self.assertIn("== STOP: GB200 peak change not pulled yet", res.stdout)
        self.assertNotIn("prep ", self.calls)
        self.assert_kept(res, "== KEEP debug RPM: verify=x tester=x mode2=0")

    def test_gb200_failed_tester_keeps_the_rpm(self):
        res = self.run_node(node="gb200", TESTER_RC="3")
        self.assertIn("tester rc=3", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0 tester=3 mode2=0")

    def test_stampede3_profile_keeps_its_marker_and_skips_the_df_step_on_turin(self):
        res = self.run_node(node="stampede3", cpu="AMD EPYC 9555 64-Core Processor")
        out = res.stdout
        fleet = self.mon / "scripts" / "fleet"
        self.assertEqual(sorted(p.name for p in fleet.iterdir()), ["stampede3.force"])
        self.assertIn("prep stampede3 --debug-build fleet=stampede3", self.calls)
        self.assertNotIn("== 2a.", out)
        self.assertNotIn("perf ", self.calls)
        self.assertIn("no GPU: GPU step skipped", out)
        self.assert_erased(res)

    def test_vista_profile_removes_every_marker_and_uses_the_default_prepare(self):
        res = self.run_node(node="vista", cpu="Neoverse-V2", UNAME_M="aarch64")
        fleet = self.mon / "scripts" / "fleet"
        self.assertEqual(list(fleet.iterdir()), [])
        self.assertIn("prep dirs --debug-build fleet=\n", self.calls)
        self.assert_erased(res)

    def test_pvc_without_nvidia_runs_the_xpum_stress_step(self):
        _exe(self.tmp / "stubs" / "xpumcli", 'echo "xpumcli $*" >>"$CALLS"; echo "Device ID: 0"')
        (self.tmp / "shm" / "schema").write_text(
            "$cpu_counter_mode reduced auto\n"
            "!intel_gpu gpu_util,E compute_engine_util,E,R=S power,E\n")
        (self.tmp / "shm" / "fast").write_text("100.0 1 c317-001\nintel_gpu 0 @fast 7 9\n")
        res = self.run_node(node="stampede3")
        out = res.stdout
        self.assertIn("== 3. PVC field response", out, out + res.stderr)
        self.assertIn("xpumcli diag -d 0 --stress --stresstime 1", self.calls)
        self.assertIn("dev 0 gpu_util=7", out)
        self.assertIn("stress rc=0", out)
        self.assert_erased(res)

    def test_full_mode_pass_reverifies_with_the_conf_line_and_restores_it(self):
        before = self.etc_conf.read_text()
        res = self.run_node(CPU_COUNTER_MODE="full")
        out = res.stdout
        verifies = [ln for ln in self.calls.splitlines() if ln.startswith("verify ")]
        self.assertEqual(len(verifies), 2, self.calls)
        self.assertIn("skip=0 rd=monitor mode=0", verifies[0])
        self.assertIn("skip=1 rd=cpu_counter_mode_full mode=1", verifies[1])
        # The second pass starts on the restarted daemon's own full, never on the previous
        # daemon's mirror that the restart leaves in place until the new daemon unlinks it.
        self.assertNotIn("full=100.0", verifies[1])
        self.assertIn("== 2b. cpu_counter_mode full verify rc=0", out)
        self.assertEqual(self.etc_conf.read_text(), before)
        self.assertGreaterEqual(self.calls.count("systemctl restart hpcperfstats"), 2)
        self.assert_erased(res)

    def test_failed_full_mode_pass_keeps_the_rpm_and_restores_the_conf(self):
        before = self.etc_conf.read_text()
        res = self.run_node(CPU_COUNTER_MODE="full", FULL_RC="1")
        self.assertEqual(self.etc_conf.read_text(), before)
        self.assert_kept(res, "== KEEP debug RPM: verify=0 gpu=x mode2=1")

    def test_full_mode_on_aarch64_is_skipped(self):
        res = self.run_node(node="vista", cpu="Neoverse-V2", UNAME_M="aarch64",
                            CPU_COUNTER_MODE="full")
        self.assertIn("cpu_counter_mode full: the aarch64 second pass is reduced, skipped",
                      res.stdout)
        self.assertEqual(self.calls.count("verify "), 1)
        self.assert_erased(res)

    def test_aarch64_second_pass_runs_reduced_and_restores_the_conf(self):
        # The packaged aarch64 conf is full, so the Grace second pass is reduced.
        before = self.etc_conf.read_text()
        for mode in ("reduced", "other"):
            if (self.tmp / "calls").exists():
                (self.tmp / "calls").unlink()
            res = self.run_node(node="vista", cpu="Neoverse-V2", UNAME_M="aarch64",
                                CPU_COUNTER_MODE=mode)
            verifies = [ln for ln in self.calls.splitlines() if ln.startswith("verify ")]
            self.assertIn("skip=1 rd=cpu_counter_mode_reduced mode=1", verifies[-1], mode)
            self.assertIn("== 2b. cpu_counter_mode reduced verify rc=0", res.stdout)
            self.assertEqual(self.etc_conf.read_text(), before)
            self.assert_erased(res)
        res = self.run_node(CPU_COUNTER_MODE="other")
        self.assertIn("== 2b. cpu_counter_mode full verify rc=0", res.stdout)

    def test_gb200_runs_the_mode_pair_with_its_checks_off(self):
        before = self.etc_conf.read_text()
        res = self.run_node(node="gb200", UNAME_M="aarch64", CPU_COUNTER_MODE="reduced")
        verifies = [ln for ln in self.calls.splitlines() if ln.startswith("verify ")]
        self.assertEqual(len(verifies), 2, self.calls)
        self.assertIn("checks=0000 skip=1 rd=cpu_counter_mode_reduced mode=1", verifies[1])
        self.assertLess(self.calls.index("tester --no-dcgm-validation -t 1004"),
                        self.calls.index("skip=1"))
        self.assertEqual(self.etc_conf.read_text(), before)
        self.assert_erased(res)
        (self.tmp / "calls").unlink()
        res = self.run_node(node="gb200", UNAME_M="aarch64", CPU_COUNTER_MODE="reduced",
                            FULL_RC="2")
        self.assert_kept(res, "== KEEP debug RPM: verify=0 tester=0 mode2=2")

    def test_auto_mode_resolving_to_reduced_is_confirmed(self):
        res = self.run_node()
        self.assertIn("== auto mode: reduced auto (mux 1 ms, tick ", res.stdout)
        # The tick is the CLOCK_MONOTONIC_COARSE resolution the daemon compares (Python's time
        # module has no name for that clock: every v315 node printed "tick ?").
        self.assertRegex(res.stdout, r"tick [0-9.]+ ms\)")
        self.assert_erased(res)

    def test_auto_mode_reduced_with_rotation_groups_is_confirmed(self):
        # The banner of a self-rotating daemon ends `rotated <G>`.
        (self.tmp / "shm" / "schema").write_text("$cpu_counter_mode reduced auto rotated 3\n")
        res = self.run_node()
        self.assertIn("== auto mode: reduced auto rotated 3 (mux 1 ms", res.stdout)
        self.assertNotIn("STOP auto did not pick", res.stdout)
        self.assert_erased(res)

    def test_auto_mode_full_with_rotation_groups_keeps_the_rpm(self):
        (self.tmp / "shm" / "schema").write_text("$cpu_counter_mode full auto rotated 1\n")
        self.mux.write_text("16\n")
        res = self.run_node()
        self.assertIn("STOP auto did not pick reduced", res.stdout)
        self.assert_kept(res, "auto=1")

    def test_auto_mode_legacy_fit_banner_counts_as_reduced(self):
        (self.tmp / "shm" / "schema").write_text("$cpu_counter_mode fit auto\n")  # legacy-fit
        res = self.run_node()
        self.assertNotIn("STOP auto did not pick", res.stdout)
        self.assert_erased(res)

    def test_auto_mode_resolving_to_full_keeps_the_rpm(self):
        # A raised mux interval makes auto pick full; the campaign needs reduced on every node.
        (self.tmp / "shm" / "schema").write_text("$cpu_counter_mode full auto\n")
        self.mux.write_text("16\n")
        res = self.run_node()
        self.assertIn("== auto mode: full auto (mux 16 ms", res.stdout)
        self.assertIn("STOP auto did not pick reduced", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0 gpu=0 mode2=0 auto=1")

    def test_auto_mode_without_a_banner_keeps_the_rpm(self):
        (self.tmp / "shm" / "schema").write_text("!nvidia_gpu sm_active,E\n")
        res = self.run_node()
        self.assertIn("== auto mode: none", res.stdout)
        self.assert_kept(res, "auto=1")

    def test_auto_mode_check_is_x86_only(self):
        res = self.run_node(node="vista", cpu="Neoverse-V2", UNAME_M="aarch64")
        self.assertNotIn("== auto mode", res.stdout)
        self.assert_erased(res)

    def test_full_mode_pass_is_skipped_after_a_failed_verify(self):
        res = self.run_node(CPU_COUNTER_MODE="full", VERIFY_RC="1")
        self.assertEqual(self.calls.count("verify "), 1, self.calls)
        self.assertNotIn("== 2b.", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=1")

    def test_full_mode_pass_killed_midway_restores_the_conf_and_restarts(self):
        # A dropped session or a kill during the full pass must not leave the unit running
        # with "cpu_counter_mode full" loaded.
        before = self.etc_conf.read_text()
        self.run_node(CPU_COUNTER_MODE="full", KILL_FULL="1")
        self.assertEqual(self.etc_conf.read_text(), before)
        tail = self.calls[self.calls.index("skip=1"):]
        self.assertIn("systemctl restart hpcperfstats", tail, self.calls)

    def test_commit_pin_mismatch_stops_before_the_build(self):
        res = self.run_node(HPCS_COMMIT="fff9999")
        self.assertIn("STOP: HEAD abc1234def is not HPCS_COMMIT fff9999", res.stdout)
        self.assertNotIn("prep ", self.calls)
        self.assert_kept(res, "== KEEP debug RPM: verify=x")

    def test_commit_pin_prefix_match_runs(self):
        res = self.run_node(HPCS_COMMIT="abc1234")
        self.assertIn("== commit abc1234def", res.stdout)
        self.assert_erased(res)

    def test_commit_pin_checks_out_the_pin_instead_of_pulling(self):
        # Every node builds the pinned commit, whatever master moved to since.
        self.run_node(HPCS_COMMIT="abc1234")
        self.assertIn("git fetch -q origin\ngit checkout -q --detach abc1234\n", self.calls)
        self.assertNotIn("git pull", self.calls)

    def test_passed_erase_deadline_keeps_the_rpm(self):
        # The joint visit passes the last moment the erase still leaves time for the overhead run.
        res = self.run_node(HPCS_ERASE_DEADLINE="1")
        self.assertIn("STOP: allocation too short for the overhead run", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0")

    def test_passed_erase_deadline_names_the_step_the_visit_runs_next(self):
        # A verification-only visit installs the release RPM after the erase, not the overhead
        # run; the joint visit passes that step's name.
        res = self.run_node(HPCS_ERASE_DEADLINE="1", HPCS_NEXT_STEP="release install")
        self.assertIn("STOP: allocation too short for the release install", res.stdout)
        self.assertNotIn("overhead run", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0")

    def cc(self, name):
        path = self.tmp / "tmp" / "hps-cc-c317-001" / name
        return path.read_text() if path.exists() else None

    def test_verify_only_runs_the_spool_step_against_the_debug_daemon_before_the_erase(self):
        # The spool code is the same in the debug and the release build, so the verification-only
        # visit checks it on the installed debug daemon instead of a release window.
        res = self.run_node(HPCS_VERIFY_ONLY="1")
        self.assert_erased(res)
        self.assertIn("spool conf={}\n".format(self.etc_conf), self.calls)
        self.assertLess(self.calls.index("spool conf="), self.calls.index("rpm -e hpcperfstatsd"))
        self.assertIn("== spool drain rc=0 PASS spool_drain: segments=2", res.stdout)
        self.assertIn("PASS spool_drain: segments=2", self.cc("spool_drain.txt"))
        self.assertEqual(self.cc("spool_drain.rc"), "0\n")
        self.assertEqual(self.cc("correctness.rc"), "0\n")

    def test_verify_only_failed_spool_step_is_recorded_and_the_rpm_is_still_erased(self):
        # The spool step is judged by the visit verdict; the release RPM replaces the debug one
        # either way.
        res = self.run_node(HPCS_VERIFY_ONLY="1", SPOOL_RC="1",
                            SPOOL_VERDICT="FAIL spool_drain: no spool segment")
        self.assert_erased(res)
        self.assertIn("== spool drain rc=1 FAIL spool_drain: no spool segment", res.stdout)
        self.assertEqual(self.cc("spool_drain.rc"), "1\n")
        self.assertEqual(self.cc("correctness.rc"), "0\n")

    def test_verify_only_spool_check_0_skips_the_spool_step(self):
        res = self.run_node(HPCS_VERIFY_ONLY="1", SPOOL_CHECK="0")
        self.assert_erased(res)
        self.assertNotIn("spool conf=", self.calls)
        self.assertIn("== spool drain skipped (SPOOL_CHECK=0)", res.stdout)
        self.assertEqual(self.cc("spool_drain.rc"), "skipped\n")

    def test_verify_only_failed_verify_runs_no_spool_step_and_records_the_failure(self):
        stale = self.tmp / "tmp" / "hps-cc-c317-001"
        stale.mkdir(parents=True)
        (stale / "spool_drain.rc").write_text("0\n")
        (stale / "passes").write_text("pass 1 99 min, pass 2 99 min\n")
        res = self.run_node(HPCS_VERIFY_ONLY="1", VERIFY_RC="1")
        self.assert_kept(res, "== KEEP debug RPM: verify=1")
        self.assertNotIn("spool conf=", self.calls)
        self.assertEqual(self.cc("correctness.rc"), "1\n")
        # A spool verdict of an earlier visit must not be packed as this visit's.
        self.assertIsNone(self.cc("spool_drain.rc"))

    def test_verify_only_erase_deadline_is_checked_after_the_spool_step(self):
        # The deadline guards the erase moment: the spool step runs before it.
        res = self.run_node(HPCS_VERIFY_ONLY="1", HPCS_ERASE_DEADLINE="1",
                            HPCS_NEXT_STEP="release install")
        self.assertIn("spool conf=", self.calls)
        self.assertIn("STOP: allocation too short for the release install", res.stdout)
        self.assert_kept(res, "== KEEP debug RPM: verify=0")

    def test_each_correctness_pass_prints_its_elapsed_minutes(self):
        res = self.run_node(CPU_COUNTER_MODE="other")
        self.assert_erased(res)
        self.assertRegex(res.stdout, r"\n== pass 1 elapsed \d+ min\n")
        self.assertRegex(res.stdout, r"\n== pass 2 \(cpu_counter_mode full\) elapsed \d+ min\n")

    def test_verify_only_records_the_pass_minutes_for_the_verdict(self):
        self.run_node(HPCS_VERIFY_ONLY="1", CPU_COUNTER_MODE="other")
        self.assertEqual(self.cc("passes"), "pass 1 0 min, pass 2 0 min\n")

    def test_verify_only_failed_first_pass_records_only_that_pass(self):
        self.run_node(HPCS_VERIFY_ONLY="1", CPU_COUNTER_MODE="other", VERIFY_RC="1")
        self.assertEqual(self.cc("passes"), "pass 1 0 min\n")

    def test_full_visit_runs_no_spool_step_and_writes_no_visit_files(self):
        res = self.run_node()
        self.assert_erased(res)
        self.assertNotIn("spool", self.calls + res.stdout)
        self.assertIsNone(self.cc("correctness.rc"))
        self.assertIsNone(self.cc("spool_drain.rc"))
        self.assertIsNone(self.cc("passes"))

    def test_visit_pass_erases_only_the_rpm_for_the_overhead_run(self):
        # The full visit's overhead run reads the broker keys after the erase; the visit's
        # post-run removes the package and every conf.
        res = self.run_node()
        self.assert_erased(res)
        self.assertNotIn("== removed", res.stdout)
        self.assert_confs_kept()

    def test_visit_failure_keeps_the_rpm_and_confs_for_the_visit_to_pack_and_remove(self):
        res = self.run_node(VERIFY_RC="1")
        self.assert_kept(res, "== KEEP debug RPM: verify=1 gpu=0 mode2=0")
        self.assertNotIn("== removed", res.stdout)
        self.assert_confs_kept()

    def test_standalone_failed_verify_removes_the_package_and_every_conf(self):
        res = self.run_node(VERIFY_RC="1", HPCS_VISIT_REMOVES="")
        self.assertIn("== FAIL: verify=1 gpu=0 mode2=0", res.stdout)
        self.assertNotIn("erasing", res.stdout)
        self.assert_removed(res)
        self.assertIn("package hpcperfstatsd is not installed", res.stdout)

    def test_standalone_failed_gb200_tester_removes_the_package(self):
        res = self.run_node(node="gb200", TESTER_RC="3", HPCS_VISIT_REMOVES="")
        self.assertIn("== FAIL: verify=0 tester=3 mode2=0", res.stdout)
        self.assert_removed(res)

    def test_standalone_pass_removes_the_package_and_every_conf(self):
        res = self.run_node(HPCS_VISIT_REMOVES="")
        self.assertIn("== erasing debug RPM", res.stdout)
        self.assert_removed(res)
        self.assertEqual(self.calls.count("rpm -e"), 1, self.calls)

    def test_standalone_passed_erase_deadline_still_removes(self):
        # The deadline guards the visit's next step; a standalone run has none to protect.
        res = self.run_node(HPCS_ERASE_DEADLINE="1", HPCS_VISIT_REMOVES="")
        self.assertIn("STOP: allocation too short for the overhead run", res.stdout)
        self.assertIn("== FAIL: verify=0 gpu=0 mode2=0", res.stdout)
        self.assert_removed(res)

    def test_standalone_stop_before_the_install_removes_nothing(self):
        for env in ({"PREP_RC": "1"}, {"HPCS_COMMIT": "fff9999"}):
            res = self.run_node(HPCS_VISIT_REMOVES="", **env)
            self.assertIn("== FAIL: verify=x", res.stdout)
            self.assertNotIn("rpm -e", self.calls)
            self.assertNotIn("systemctl stop", self.calls)
            self.assertNotIn("== removed", res.stdout)
            self.assert_confs_kept()

    def test_standalone_killed_second_pass_restores_the_conf_then_removes(self):
        before = self.etc_conf.read_text()
        res = self.run_node(CPU_COUNTER_MODE="full", KILL_FULL="1", HPCS_VISIT_REMOVES="")
        self.assertEqual(self.etc_conf.read_text(), before)
        tail = self.calls[self.calls.index("skip=1"):]
        self.assertLess(tail.index("systemctl restart hpcperfstats"),
                        tail.index("rpm -e hpcperfstatsd"), self.calls)
        self.assert_removed(res)

    def test_script_is_executable_and_parses(self):
        self.assertTrue(os.access(str(SCRIPT), os.X_OK))
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


if __name__ == "__main__":
    unittest.main()

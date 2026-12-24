#!/usr/bin/env python3
"""scripts/campaign_pin_gate.sh on a fake git repo with stub prepare scripts and rpm tools.

The gate builds a campaign pin the way the node's verify and overhead run build it, before the
pin goes to an operator (a glued EXTRA_DIST entry passed make check but broke make dist in the
debug RPM prep on every node, 2026-12-21). These tests lock its steps, its last line, the
offline source cache, the content checks the visits rely on, and that it leaves no build tree
and no scripts/fleet/*.force behind. Python 3.6 compatible (run by `make check` on EL8 nodes).
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "campaign_pin_gate.sh"

PREP = (
    '#!/usr/bin/env bash\n'
    'cd "$(dirname "$0")/.."\n'
    'echo "prep {name} $* cache=${{HPC_BUNDLE_SRC_CACHE:-}} '
    'site=$(tr "\\n" " " <site/hpcperfstats.site.conf)" >>"$CALLS"\n'
    '{marker}'
    'mkdir -p rpmbuild/SPECS rpmbuild/SOURCES\n'
    ': >rpmbuild/SPECS/hpcperfstats.spec\n'
    ': >rpmbuild/SOURCES/hpcperfstats-3.1.tar.gz\n'
    'exit "${{PREP_RC:-0}}"\n'
)
JOINT = (
    '#!/usr/bin/env bash\n'
    'main() {\n'
    '  case "${1:-}" in stampede3) ;; *) echo "usage: $0 cluster" >&2; return 2 ;; esac\n'
    '  export HPCS_CAMPAIGN=v315 HPCS_RELEASE="${HPCS_RELEASE:-5.v315}"\n'
    '}\n'
    'main "$@"\n'
)
VERIFY = '#!/usr/bin/env bash\necho "usage: $0 ls6|stampede3" >&2\nexit 2\n'
PLAIN = '#!/usr/bin/env bash\ntrue\n'
SENTINEL = (
    '#!/usr/bin/env bash\n'
    'echo "sentinel $*" >>"$CALLS"\n'
    'case "${1:-}" in -h | --help) echo "Usage:"; echo "  contention_sentinel_job.sh"; exit 0 ;; '
    'esac\n'
    'echo "contention_sentinel_job: not inside a Slurm job" >&2\n'
    'exit 2\n'
)
SENTINEL_REL = "measurement/bin/contention_sentinel_job.sh"

STUBS = {
    "shellcheck": 'echo "shellcheck $*" >>"$CALLS"; exit "${SHELLCHECK_RC:-0}"',
    "uname": 'echo x86_64',
    "rpmbuild": (
        'echo "rpmbuild $*" >>"$CALLS"; top=; rel=5; dbg=0\n'
        'while [ $# -gt 0 ]; do\n'
        '  if [ "$1" = --define ]; then case "$2" in\n'
        '    "_topdir "*) top=${2#_topdir } ;; "hpc_release "*) rel=${2#hpc_release } ;;\n'
        '    "hpc_debug_build 1") dbg=1 ;; esac; shift; fi; shift\n'
        'done\n'
        '[ "$dbg" = 1 ] && [ -n "${RPMBUILD_DEBUG_RC:-}" ] && exit "$RPMBUILD_DEBUG_RC"\n'
        'rel=${RPM_REL:-$rel}; d="$top/RPMS/x86_64"; mkdir -p "$d" "$top/build-info"\n'
        'echo "debug=$dbg" >"$d/hpcperfstatsd-3.1-$rel.el9.x86_64.rpm"\n'
        'echo x >"$d/hpcperfstatsd-debuginfo-3.1-$rel.el9.x86_64.rpm"\n'
        'b=false; [ "$dbg" = 1 ] && b=true\n'
        'printf \'{"debug": %s, "cpu_backend": "x86"}\\n\' "$b" '
        '>"$top/build-info/monitor-build-capabilities.json"\n'
        'if [ "$dbg" = 1 ]; then mkdir -p "$top/debug-verify"; '
        'cp "$top/build-info/monitor-build-capabilities.json" "$top/debug-verify/"; fi\n'
        'exit 0'),
    "rpm": (
        'case "$1" in\n'
        '  -qlp) printf "%s\\n" /usr/sbin/hpcperfstatsd /etc/hpcperfstats/hpcperfstats.conf '
        '/etc/sysconfig/hpcperfstatsd /usr/lib/systemd/system/hpcperfstats.service '
        '| grep -vxF "${RPM_DROP:-none}" ;;\n'
        '  -qp) for f; do :; done; b=${f##*/}; r=${b#hpcperfstatsd-3.1-}; '
        'printf "%s" "${r%.x86_64.rpm}" ;;\n'
        'esac'),
    "rpm2cpio": 'cat "$1"',
    "cpio": (
        'in=$(cat); [ -n "${CONF_EMPTY:-}" ] && exit 0\n'
        'slow=600; case "$in" in *debug=1*) slow=60 ;; esac\n'
        'printf "server %s\\nsample_freq_slow %s\\n" "${CONF_SERVER:-pin-gate.invalid}" "$slow"'),
}


def write(path, text, mode=0o755):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


class PinGateTest(unittest.TestCase):
    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("git not installed")
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        mon = self.repo / "monitor"
        write(mon / "scripts" / "campaign_pin_gate.sh", GATE.read_text())
        for name in ("dirs", "stampede3", "ls6", "horizon"):
            marker = "" if name == "dirs" else ": >scripts/fleet/{}.force\n".format(name)
            write(mon / "scripts" / "prepare_rpmbuild_{}.sh".format(name),
                  PREP.format(name=name, marker=marker))
        write(mon / "scripts" / "fleet" / "README", "markers\n", 0o644)
        write(mon / "scripts" / "build_static_bundle.sh", "# HPC_BUNDLE_SRC_CACHE\n")
        write(mon / "measurement" / "bin" / "campaign_joint_node.sh", JOINT)
        write(mon / "scripts" / "campaign_verify_node.sh", VERIFY)
        write(mon / SENTINEL_REL, SENTINEL)
        for rel in ("measurement/bin/campaign_node_run.sh", "measurement/bin/campaign_post_node.sh",
                    "measurement/lib/visit_end.sh", "scripts/rpm_debug_shm_verify.sh"):
            write(mon / rel, PLAIN)
        write(self.repo / ".shellcheckrc", "external-sources=true\n", 0o644)
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "pin")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.bin = self.tmp / "bin"
        for name, body in STUBS.items():
            write(self.bin / name, "#!/usr/bin/env bash\n" + body + "\n")
        self.calls = self.tmp / "calls"
        self.cache = self.tmp / "cache"
        self.cache.mkdir()

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        return subprocess.run(["git", "-C", str(self.repo)] + list(args), env=env, check=True,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout

    def gate(self, *args, **env):
        full = dict(os.environ, PATH="{}:{}".format(self.bin, os.environ["PATH"]),
                    CALLS=str(self.calls))
        full.update(env)
        cmd = ["bash", str(self.repo / "monitor" / "scripts" / "campaign_pin_gate.sh"),
               "--src-cache", str(self.cache)] + list(args)
        proc = subprocess.run(cmd, env=full, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True)
        return proc.returncode, proc.stdout

    def lines(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assert_clean(self):
        runs = self.repo / "test_runs" / "pin_gate"
        self.assertEqual(list(runs.glob("*/tree")), [], "build tree left behind")
        self.assertEqual(list((self.repo / "monitor" / "scripts" / "fleet").glob("*.force")), [])

    def test_pass_builds_debug_then_release_from_the_cluster_prepare(self):
        rc, out = self.gate("stampede3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines()[-1], "PIN GATE PASS " + self.sha)
        calls = self.lines()
        prep = [c for c in calls if c.startswith("prep ")]
        self.assertEqual(len(prep), 1, calls)
        self.assertIn("prep stampede3 --debug-build cache={}".format(self.cache), prep[0])
        self.assertIn("site=server pin-gate.invalid", prep[0])
        builds = [c for c in calls if c.startswith("rpmbuild ")]
        self.assertEqual(len(builds), 2, calls)
        self.assertIn("hpc_debug_build 1", builds[0])
        self.assertNotIn("hpc_debug_build", builds[1])
        for b in builds:
            self.assertIn("hpc_release 5.v315", b)
        checked = " ".join(c for c in calls if c.startswith("shellcheck "))
        for script in ("campaign_joint_node.sh", "campaign_verify_node.sh",
                       "visit_end.sh", "prepare_rpmbuild_stampede3.sh",
                       "contention_sentinel_job.sh"):
            self.assertIn(script, checked)
        self.assertIn("sentinel --help", calls)
        self.assertIn("== debug RPM ok", out)
        self.assertIn("== release RPM ok", out)
        logs = list((self.repo / "test_runs" / "pin_gate").glob("*/prepare.log"))
        self.assertEqual(len(logs), 1)
        self.assert_clean()

    def test_release_option_reaches_both_rpmbuilds(self):
        rc, out = self.gate("--release", "7.v316", "ls6")
        self.assertEqual(rc, 0, out)
        builds = [c for c in self.lines() if c.startswith("rpmbuild ")]
        self.assertTrue(all("hpc_release 7.v316" in b for b in builds), builds)
        self.assertTrue(any(c.startswith("prep ls6 ") for c in self.lines()))
        self.assert_clean()

    def test_vista_uses_the_plain_prepare_and_horizon_notes_the_arch_gap(self):
        rc, out = self.gate("vista")
        self.assertEqual(rc, 0, out)
        self.assertTrue(any(c.startswith("prep dirs ") for c in self.lines()))
        self.assertIn("aarch64", out)
        rc, out = self.gate("horizon")
        self.assertEqual(rc, 0, out)
        self.assertTrue(any(c.startswith("prep horizon ") for c in self.lines()))
        self.assert_clean()

    def test_prepare_failure_stops_before_rpmbuild(self):
        rc, out = self.gate("stampede3", PREP_RC="2")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: prepare (make dist)")
        self.assertFalse(any(c.startswith("rpmbuild ") for c in self.lines()))
        self.assert_clean()

    def test_debug_rpmbuild_failure(self):
        rc, out = self.gate("stampede3", RPMBUILD_DEBUG_RC="1")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: debug rpmbuild")
        self.assert_clean()

    def test_release_mismatch_fails(self):
        rc, out = self.gate("stampede3", RPM_REL="5")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: debug RPM Release 5.el9 is not 5.v315")

    def test_missing_payload_file_fails(self):
        rc, out = self.gate("stampede3", RPM_DROP="/etc/sysconfig/hpcperfstatsd")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: debug RPM lacks /etc/sysconfig/hpcperfstatsd")

    def test_unreadable_packaged_conf_fails(self):
        rc, out = self.gate("stampede3", CONF_EMPTY="1")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: debug RPM packaged conf (PACKAGED_CONF)")

    def test_site_overlay_missing_fails(self):
        rc, out = self.gate("stampede3", CONF_SERVER="localhost")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: debug RPM site conf overlay")

    def test_shellcheck_failure(self):
        rc, out = self.gate("stampede3", SHELLCHECK_RC="1")
        self.assertNotEqual(rc, 0)
        self.assertTrue(out.splitlines()[-1].startswith("PIN GATE FAIL: shellcheck "), out)
        self.assertFalse(any(c.startswith("prep ") for c in self.lines()))
        self.assert_clean()

    def test_committed_fleet_marker_fails(self):
        write(self.repo / "monitor" / "scripts" / "fleet" / "ls6.force", "", 0o644)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "marker")
        sha = self.git("rev-parse", "HEAD").strip()
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: committed fleet marker scripts/fleet/ls6.force")
        self.assertIn(sha[:12], out)

    def test_gates_the_named_commit_not_the_working_tree(self):
        first = self.sha
        script = self.repo / "monitor" / "scripts" / "campaign_verify_node.sh"
        write(script, PLAIN)
        self.git("commit", "-q", "-am", "verify without usage")
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: usage smoke campaign_verify_node.sh")
        write(script, "broken (\n")
        rc, out = self.gate("--commit", first[:8], "stampede3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines()[-1], "PIN GATE PASS " + first)

    def test_sentinel_job_without_help_usage_fails_the_usage_smoke(self):
        write(self.repo / "monitor" / SENTINEL_REL,
              '#!/usr/bin/env bash\necho "contention_sentinel_job: unknown $1" >&2\nexit 2\n')
        self.git("commit", "-q", "-am", "sentinel without --help")
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: usage smoke contention_sentinel_job.sh")
        self.assertFalse(any(c.startswith("prep ") for c in self.lines()))
        self.assert_clean()

    def test_sentinel_job_syntax_error_fails(self):
        write(self.repo / "monitor" / SENTINEL_REL, "#!/usr/bin/env bash\nif then (\n")
        self.git("commit", "-q", "-am", "broken sentinel")
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: bash -n " + SENTINEL_REL)
        self.assert_clean()

    def test_commit_without_the_sentinel_job_fails_like_any_listed_script(self):
        self.git("rm", "-q", "monitor/" + SENTINEL_REL)
        self.git("commit", "-q", "-m", "predates the sentinel job")
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: missing " + SENTINEL_REL)
        self.assert_clean()

    def test_commit_without_the_offline_cache_fails_before_prepare(self):
        write(self.repo / "monitor" / "scripts" / "build_static_bundle.sh", "# downloads\n")
        self.git("commit", "-q", "-am", "old bundle")
        rc, out = self.gate("stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1],
                         "PIN GATE FAIL: commit predates HPC_BUNDLE_SRC_CACHE (no offline build)")
        self.assertFalse(any(c.startswith("prep ") for c in self.lines()))
        self.assert_clean()

    def test_untracked_checkout_marker_is_left_alone(self):
        marker = self.repo / "monitor" / "scripts" / "fleet" / "ls6.force"
        write(marker, "", 0o644)
        rc, out = self.gate("stampede3")
        self.assertEqual(rc, 0, out)
        self.assertTrue(marker.exists())
        self.assertFalse((self.repo / "monitor" / "scripts" / "fleet" / "stampede3.force").exists())

    def test_usage(self):
        rc, out = self.gate()
        self.assertEqual(rc, 2)
        self.assertIn("usage:", out)
        rc, out = self.gate("--commit", "nope", "stampede3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.splitlines()[-1], "PIN GATE FAIL: commit nope")


if __name__ == "__main__":
    unittest.main()

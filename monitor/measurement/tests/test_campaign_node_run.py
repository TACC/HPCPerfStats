"""bin/campaign_node_run.sh on a fake node: every gate refuses before the build/launch.

c313-031 2026-11-23: the same steps pasted as a 6 KB block lost lines in the tty buffer while
a command ran; c573-002 the same day launched past a failing `make check`. The script runs the
gates as one file; these tests drive it with stub commands on PATH.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import stat
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "campaign_node_run.sh"

STUBS = {
    "hostname": "echo c313-031",
    "pkill": "exit 1",
    "pgrep": '[ "$1" = -af ] && echo "123 overhead_profile.py"; [ "$1" = -af ]',
    "squeue": 'echo "${SQ-47:00:00}"',
    "make": ('case "$*" in *check*) echo "# TOTAL: 152"; '
             '[ -z "${LEAK:-}" ] || (setsid /bin/sleep 31 >/dev/null 2>&1 &); '
             '[ -z "${CF:-}" ] || { echo "FAIL: test_x"; exit 2; };; esac'),
    "rpmbuild": ('echo "$*" > rpmbuild.args; mkdir -p rpmbuild/RPMS/x86_64; '
                 "cd rpmbuild/RPMS/x86_64; "
                 "touch hpcperfstatsd-3.1-1.el8.x86_64.rpm "
                 "hpcperfstatsd-debuginfo-3.1-1.el8.x86_64.rpm"),
    "rpmspec": ('[ -z "${NOSPEC:-}" ] || exit 1; rel=3; prev=; for a; do '
                '[ "$prev" = --define ] && case "$a" in "hpc_release "*) rel=${a#hpc_release };; '
                'esac; prev=$a; done; echo "3.1-$rel.el8"'),
    "rpm": ('case "$1" in --eval) echo .el8;; -qp) echo 3.1-1.el8;; '
            '-Uvh) echo "rpm $*" >>"$HOME/calls"; exit "${UVH_RC:-0}";; *) '
            '[ -n "${INSTV:-}" ] && echo "$INSTV" && exit 0; '
            'echo "package hpcperfstatsd is not installed"; exit 1;; esac'),
    "systemctl": ('echo "systemctl $*" >>"$HOME/calls"; case "$*" in '
                  '"is-active xpum") echo "${XPUM:-inactive}";; '
                  '"is-active -q hpcperfstats") [ -n "${UNIT_ACTIVE:-}" ]; exit;; '
                  '"is-enabled -q hpcperfstats") [ -n "${UNIT_ENABLED:-}" ]; exit;; esac; true'),
    "journalctl": 'echo "journalctl $*" >>"$HOME/calls"',
    "lspci": "true",
    "uname": 'echo "${ARCH:-x86_64}"',
    "setsid": '"$@"',
    "timeout": 'shift 2; "$@"',
    "sleep": '[ "$1" = 1 ] && echo "sleep 1" >>"$HOME/calls"; true',
    "gcc": "true", "autoreconf": "true", "cmake": "true",
}
PREPARE = """#!/bin/bash
echo "ALLOW=$HPCS_ALLOW_DEFAULT_BROKER"
mkdir -p rpmbuild/SOURCES rpmbuild/SPECS rpmbuild/build-info
touch rpmbuild/SOURCES/hpcperfstats-3.1.tar.gz
echo '{"configure":{"cpu_backend":"'"${PREP_BACKEND:-x86}"'"}}' \
  > rpmbuild/build-info/monitor-build-capabilities.json
"""
# measurement/lib/visit_end.sh as the node runner uses it (the real one: test_visit_end.py).
VISIT_END = """
keep_release() { echo "keep $1" >>"$HOME/calls"; echo "== release installed: X active"; \
  return "${KEEP_RC:-0}"; }
release_fail() { echo "== release FAIL: $1; rpm-q"; }
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def node(tmp_path: Path) -> Path:
    """A fake monitor checkout (site conf points at localhost, as on LS6) plus stub commands."""
    mon = tmp_path / "w" / "monitor"
    (mon / "measurement" / "bin").mkdir(parents=True)
    (mon / "scripts" / "fleet").mkdir(parents=True)
    shutil.copy(SCRIPT, mon / "measurement" / "bin" / SCRIPT.name)
    (mon / "measurement" / "lib").mkdir()
    (mon / "measurement" / "lib" / "visit_end.sh").write_text(VISIT_END)
    shutil.copy(SCRIPT.parents[2] / "scripts" / "site_conf.sh", mon / "scripts" / "site_conf.sh")
    (mon / "src").mkdir()
    (mon / "src" / "hpcperfstats.conf").write_text("server localhost\nqueue default\n")
    _exe(mon / "measurement" / "bin" / "run_overhead_profile.sh",
         '#!/bin/bash\necho "harness $* py=$HPCPERFSTATS_PYTHON"\n')
    (mon / "scripts" / "fleet" / "ls6.force").touch()
    _exe(mon / "scripts" / "build_static_bundle.sh",
         '#!/bin/bash\n[ -z "${BF:-}" ] || { echo "configure: error: C compiler cannot '
         'create executables"; exit 77; }\n')
    _exe(mon / "scripts" / "prepare_rpmbuild_ls6.sh", PREPARE)
    (mon / "site").mkdir()
    (mon / "site" / "hpcperfstats.site.conf").write_text(
        "server localhost\nqueue default\nuser guest\npassword guest\n")
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "hpcperfstats.conf").write_text(
        "server stats.ls6.example\nqueue ls6\nuser guest\npassword secret\n")
    (etc / "scaling_governor").write_text("performance\n")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, body in STUBS.items():
        _exe(stubs / name, f"#!/bin/bash\n{body}\n")
    (tmp_path / "home").mkdir()
    return tmp_path


def _run(node: Path, cluster: str = "ls6", *, check: bool = False, verify: bool = False,
         **env: str) -> subprocess.CompletedProcess:
    full = {"PATH": f"{node / 'stubs'}:/usr/bin:/bin", "HOME": str(node / "home"),
            "HPCS_ETC_CONF": str(node / "etc" / "hpcperfstats.conf"),
            "HPCS_SYSCONFIG": str(node / "etc" / "sysconfig"),
            "HPCS_DROPIN_DIR": str(node / "etc" / "dropins"),
            "HPCS_CPUFREQ": str(node / "etc" / "scaling_governor"), **env}
    script = node / "w" / "monitor" / "measurement" / "bin" / SCRIPT.name
    args = ["bash", str(script), *(["--check"] if check else []),
            *(["--verify-only"] if verify else []), cluster]
    return subprocess.run(args, capture_output=True, text=True,
                          env=full, timeout=60, check=False)


def _log(node: Path, wait: float = 5.0, campaign: str = "v315") -> str:
    """The fake harness's log. It runs detached, so a launch may still be writing it."""
    path = node / "w" / "test_runs" / "overhead" / f"{campaign}_c313-031.log"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not (path.exists() and path.read_text()):
        time.sleep(0.05)
    return path.read_text() if path.exists() else ""


def test_success_builds_and_launches_with_the_campaign_conf(node: Path) -> None:
    res = _run(node)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "broker=stats.ls6.example queue=ls6" in res.stdout
    assert "password REDACTED" in res.stdout and "secret" not in res.stdout
    conf = (node / "home" / "hps_campaign" / "measure.conf").read_text().splitlines()
    assert conf == ["server stats.ls6.example", "queue ls6", "port 5672", "user guest",
                    "password secret", "buffer_hours 6", "sample_freq 30",
                    "sample_freq_slow 600", "send_freq 300", "enable_slow_tier 1",
                    "cpu_counter_mode reduced"]
    harness = _log(node)
    for arg in ("--leg-seconds 1800", "--settle-seconds 60", "--fwq-seconds 300",
                "--blocks 3", "--max-hours 20", "--governors performance",
                "hpcperfstatsd-3.1-1.el8.x86_64.rpm"):
        assert arg in harness
    assert "debuginfo" not in harness
    assert not (node / "w" / "monitor" / "scripts" / "fleet" / "ls6.force").exists()
    prep = (node / "w" / "test_runs" / "overhead" / "c313-031_31_prepare.log").read_text()
    assert "ALLOW=1" in prep


def test_grace_campaign_conf_keeps_the_full_event_set(node: Path) -> None:
    """Grace campaign runs keep the 9-event full set; x86 runs the reduced set (one conf per arch)."""
    res = _run(node, ARCH="aarch64", PREP_BACKEND="arm")
    assert res.returncode == 0, res.stdout + res.stderr
    conf = (node / "home" / "hps_campaign" / "measure.conf").read_text().splitlines()
    assert conf[-1] == "cpu_counter_mode full"
    assert conf[:-1] == ["server stats.ls6.example", "queue ls6", "port 5672", "user guest",
                         "password secret", "buffer_hours 6", "sample_freq 30",
                         "sample_freq_slow 600", "send_freq 300", "enable_slow_tier 1"]


@pytest.mark.parametrize("env, reason", [
    ({"CF": "1"}, "make check failed"),
    ({"INSTV": "3.1-5.v315.el8"}, "sorts >= 3.1-5.v315.el8"),
    ({"NOSPEC": "1"}, "cannot read Version-Release from hpcperfstats.spec"),
    ({"SQ": "10:00:00"}, "need >= 17 h left"),
    ({"SQ": ""}, "need >= 17 h left"),
    ({"XPUM": "active"}, "xpum.service active"),
    ({"ARCH": "aarch64"}, "not cpu_backend arm"),
])
def test_each_gate_stops_without_launching(node: Path, env: dict, reason: str) -> None:
    res = _run(node, **env)
    assert res.returncode == 1
    assert "STOP: " in res.stdout and reason in res.stdout, res.stdout
    # c122-018: an empty squeue line crashed awk (field -1) and left the seconds empty.
    assert "fatal" not in res.stderr and "integer expression" not in res.stderr, res.stderr
    assert "NOT launched" in res.stdout
    assert _log(node, wait=0.5) == ""


@pytest.mark.parametrize("left, secs", [
    ("23:10:00", 83400), ("1-00:00:00", 86400), ("12:05", 725), ("45", 45), ("", 0),
    ("UNLIMITED", 0),
])
def test_allocation_left_parses_every_squeue_form(node: Path, left: str, secs: int) -> None:
    res = _run(node, SQ=left)
    assert f"({secs} s)" in res.stdout, res.stdout


def test_alloc_left_override_when_squeue_cannot_see_the_job(node: Path) -> None:
    res = _run(node, SQ="", HPCS_ALLOC_LEFT="40:00:00")
    assert res.returncode == 0 and "(144000 s)" in res.stdout, res.stdout
    assert "--max-hours 20" in _log(node)


def test_failed_check_never_builds_the_rpm(node: Path) -> None:
    res = _run(node, CF="1")
    assert not (node / "w" / "monitor" / "rpmbuild").exists()
    # check-local failures print no FAIL: line (c313-031), so the log's end is shown: the
    # TOTAL line appears once from the summary grep and again in the tail.
    assert res.stdout.count("# TOTAL: 152") == 2, res.stdout


def test_older_installed_package_is_fine(node: Path) -> None:
    assert _run(node, INSTV="3.0-15").returncode == 0


def test_default_build_is_the_campaign_release(node: Path) -> None:
    """Without HPCS_RELEASE the build is the campaign's 5.v315, like the joint visit, so a node
    on the fleet's 3.1-5 takes it."""
    res = _run(node, INSTV="3.1-5.el8")
    assert res.returncode == 0, res.stdout
    assert "will build=3.1-5.v315.el8" in res.stdout
    assert "--define hpc_release 5.v315" in (
        node / "w" / "monitor" / "rpmbuild.args").read_text()


def test_empty_hpcs_release_builds_the_spec_release(node: Path) -> None:
    res = _run(node, INSTV="3.1-2.el8", HPCS_RELEASE="")
    assert res.returncode == 0, res.stdout
    assert "will build=3.1-3.el8" in res.stdout
    assert "hpc_release" not in (node / "w" / "monitor" / "rpmbuild.args").read_text()


def test_overhead_run_stops_an_hour_before_the_allocation_end(node: Path) -> None:
    # 47 h left: the post-run (rotation check, spool drain, journal check, pack) gets 60 min.
    res = _run(node)
    assert res.returncode == 0, res.stdout
    assert "stops by %d s" % (47 * 3600 - 3600) in res.stdout


@pytest.mark.parametrize("arch,groups", [
    ("x86_64", ("filesystem", "x86_perf", "ib_mad", "dcgm_gpu")),
    ("aarch64", ("filesystem", "arm_cpu", "perf_event", "dcgm_gpu", "hwmon_power", "ib_mad"))])
def test_min_hours_cover_the_largest_plan_and_the_reserve(arch: str, groups: tuple) -> None:
    """MIN_HOURS less the post-run reserve fits the harness plan of the arch's largest driver
    group set, so the timeout never cuts a run that passed the gate."""
    sys.path.insert(0, str(SCRIPT.parents[1]))
    from lib.schedule import build_schedule

    text = SCRIPT.read_text()
    min_h = int(re.search(r"^\s*%s\) BACKEND=\w+ MIN_HOURS=(\d+)" % arch, text, re.M).group(1))
    reserve = int(re.search(r"^RESERVE_S=(\d+)$", text, re.M).group(1))
    plan = build_schedule(groups, blocks=3, leg_seconds=1800, settle_seconds=60,
                          fwq_seconds=300, max_hours=20, cadence_sweep=[60],
                          profile_collectors=True, governors=("performance",), allow_fit=False)
    assert min_h * 3600 - reserve >= plan["projected_seconds"], (arch, plan["projected_seconds"])


def test_hpcs_release_reaches_the_gate_and_the_release_rpmbuild(node: Path) -> None:
    res = _run(node, INSTV="3.1-5.el8", HPCS_RELEASE="7.custom")
    assert res.returncode == 0, res.stdout
    assert "will build=3.1-7.custom.el8" in res.stdout
    assert "--define hpc_release 7.custom" in (
        node / "w" / "monitor" / "rpmbuild.args").read_text()


def test_check_mode_passes_and_changes_nothing(node: Path) -> None:
    pk = node / "stubs" / "pkill"
    _exe(pk, f'#!/bin/bash\ntouch {node / "pkill.called"}\nexit 1\n')
    res = _run(node, check=True)
    assert res.returncode == 0, res.stdout
    assert res.stdout.splitlines()[-1] == "CHECK OK"
    assert "bundle rc=" not in res.stdout and "NOT launched" not in res.stdout
    assert not (node / "pkill.called").exists()
    assert not (node / "w" / "monitor" / "rpmbuild").exists()
    assert (node / "w" / "monitor" / "scripts" / "fleet" / "ls6.force").exists()
    assert _log(node, wait=0.5) == ""


def test_grace_campaign_conf_keeps_the_full_event_set(node: Path) -> None:
    """Grace campaign runs keep the 9-event full set; x86 runs the reduced set (one conf per arch)."""
    res = _run(node, ARCH="aarch64", PREP_BACKEND="arm")
    assert res.returncode == 0, res.stdout + res.stderr
    conf = (node / "home" / "hps_campaign" / "measure.conf").read_text().splitlines()
    assert conf[-1] == "cpu_counter_mode full"
    assert conf[:-1] == ["server stats.ls6.example", "queue ls6", "port 5672", "user guest",
                         "password secret", "buffer_hours 6", "sample_freq 30",
                         "sample_freq_slow 600", "send_freq 300", "enable_slow_tier 1"]


@pytest.mark.parametrize("env, reason", [
    ({"SQ": "10:00:00"}, "need >= 17 h left"),
    ({"INSTV": "3.1-5.v315.el8"}, "sorts >= 3.1-5.v315.el8"),
    ({"XPUM": "active"}, "xpum.service active"),
])
def test_check_mode_fails_on_any_gate(node: Path, env: dict, reason: str) -> None:
    res = _run(node, check=True, **env)
    assert res.returncode == 1
    assert "STOP: " in res.stdout and reason in res.stdout, res.stdout
    assert "CHECK OK" not in res.stdout and "bundle rc=" not in res.stdout


def test_localhost_everywhere_stops(node: Path) -> None:
    (node / "etc" / "hpcperfstats.conf").write_text(
        "server localhost\nqueue ls6\nuser guest\npassword guest\n")
    res = _run(node)
    assert "broker is localhost" in res.stdout and res.returncode == 1


def test_sysconfig_leftover_stops_but_comments_pass(node: Path) -> None:
    sc = node / "etc" / "sysconfig"
    sc.write_text("# comment\n\n   # indented\n")
    assert _run(node).returncode == 0
    sc.write_text("# comment\nHPCPERFSTATS_DISABLE_TYPES=host_ib\n")
    res = _run(node)
    assert "has settings" in res.stdout and res.returncode == 1


def test_default_campaign_is_v315(node: Path) -> None:
    res = _run(node)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "launched out=measurement/results/v315_c313-031_" in res.stdout


def test_campaign_name_prefixes_the_run_dir_and_log(node: Path) -> None:
    res = _run(node, HPCS_CAMPAIGN="pcm1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "launched out=measurement/results/pcm1_c313-031_" in res.stdout
    assert "--out measurement/results/pcm1_c313-031_" in _log(node, campaign="pcm1")


def test_bad_campaign_name_is_a_usage_error(node: Path) -> None:
    res = _run(node, HPCS_CAMPAIGN="../x")
    assert res.returncode == 2 and "HPCS_CAMPAIGN" in res.stderr
    assert not (node / "w" / "test_runs" / "overhead" / "c313-031_31_prepare.log").exists()


def test_unknown_cluster_is_a_usage_error(node: Path) -> None:
    res = _run(node, cluster="frontera")
    assert res.returncode == 2 and "usage:" in res.stderr


def test_script_is_executable_and_parses() -> None:
    assert os.access(SCRIPT, os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_no_cpufreq_stops_before_the_build(node: Path) -> None:
    """c313-031: the harness refused --governors performance only after a 30 min build."""
    (node / "etc" / "scaling_governor").unlink()
    res = _run(node)
    assert res.returncode == 1 and "HPCS_GOVERNORS=none" in res.stdout, res.stdout
    assert not (node / "w" / "monitor" / "rpmbuild").exists()


def test_governors_none_reaches_the_harness(node: Path) -> None:
    (node / "etc" / "scaling_governor").unlink()
    res = _run(node, HPCS_GOVERNORS="none")
    assert res.returncode == 0, res.stdout
    assert "--governors none" in _log(node)


def test_failed_bundle_stops_before_make_check(node: Path) -> None:
    """c460-220: bundle rc=77 went on to make check, which failed on a missing .build-static."""
    res = _run(node, BF="1")
    assert res.returncode == 1, res.stdout
    assert "static bundle build failed" in res.stdout
    assert "C compiler cannot create executables" in res.stdout
    assert "check rc=" not in res.stdout
    assert not (node / "w" / "monitor" / "rpmbuild").exists()


def test_second_copy_refuses_while_one_runs(node: Path) -> None:
    """c460-220: two copies built the same ../.build tree and deleted each other's files."""
    lock = node / "home" / "hps_campaign" / "campaign.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        res = _run(node)
        assert res.returncode == 1 and "another campaign_node_run.sh" in res.stdout
        assert "bundle rc=" not in res.stdout
    assert _run(node).returncode == 0


def test_build_children_do_not_keep_the_lock(node: Path) -> None:
    """c317-016 2026-11-24: a helper started by make check outlived the stopped script, kept the
    inherited lock fd, and refused every relaunch."""
    res = _run(node, LEAK="1")
    assert res.returncode == 0, res.stdout
    lock = node / "home" / "hps_campaign" / "campaign.lock"
    try:
        with lock.open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)   # raises if a leaked child holds it
    finally:
        subprocess.run(["pkill", "-f", "[/]bin/sleep 31"], check=False)


def _calls(node: Path) -> list:
    path = node / "home" / "calls"
    return path.read_text().splitlines() if path.exists() else []


SITE_CONF = "server stats.ls6.example\nqueue ls6\nuser guest\npassword secret\n"


def _site_broker(node: Path) -> None:
    (node / "w" / "monitor" / "site" / "hpcperfstats.site.conf").write_text(SITE_CONF)


def test_verify_only_builds_the_release_rpm_with_the_site_conf_and_keeps_it(node: Path) -> None:
    # User decision 2026-12-22: after the verify erased the debug RPM, an LS6 / Vista / Horizon
    # node keeps hpcperfstats on the release RPM, built with the checkout's site overlay (the
    # prepare's fleet guard is not waived) and installed with its packaged conf.
    _site_broker(node)
    res = _run(node, verify=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.splitlines()[-1] == "== release installed: X active"
    prep = (node / "w" / "test_runs" / "overhead" / "c313-031_31_prepare.log").read_text()
    assert "ALLOW=0" in prep
    assert "--define hpc_release 5.v315" in (node / "w" / "monitor" / "rpmbuild.args").read_text()
    assert "keep {}".format(node / "w" / "monitor") in _calls(node)
    # No campaign conf, no harness, no broker keys of the runner's.
    assert not (node / "home" / "hps_campaign" / "measure.conf").exists()
    assert "broker=" not in res.stdout
    assert _log(node, wait=0.5) == ""


def test_verify_only_replaces_a_kept_debug_rpm_of_the_same_release(node: Path) -> None:
    # User decision 2026-12-22 ("Install release anyway"): after a failed verify the debug RPM
    # (same Version-Release) is still installed; the release step replaces it instead of
    # refusing it as a package that sorts at or above the build.
    _site_broker(node)
    res = _run(node, verify=True, INSTV="3.1-5.v315.el8")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "sorts >=" not in res.stdout
    assert res.stdout.splitlines()[-1] == "== release installed: X active"
    assert _run(node, check=True, verify=True, INSTV="3.1-5.v315.el8").returncode == 1


def test_verify_only_failed_build_ends_with_a_release_fail_line(node: Path) -> None:
    _site_broker(node)
    res = _run(node, verify=True, BF="1")
    assert res.returncode == 1
    assert res.stdout.splitlines()[-1] == (
        "== release FAIL: static bundle build failed ({}/c313-031_31_bundle.log); rpm-q".format(node / "w" / "monitor" / "../test_runs/overhead"))
    assert not any(c.startswith("keep ") for c in _calls(node))


def test_verify_only_install_failure_is_the_exit(node: Path) -> None:
    _site_broker(node)
    res = _run(node, verify=True, KEEP_RC="1")
    assert res.returncode == 1


def test_stampede3_verify_only_installs_nothing(node: Path) -> None:
    # A Stampede3 node is handed back by hand after the verify; the runner only gates it.
    res = _run(node, "stampede3", verify=True)
    assert res.returncode == 2 and "usage:" in res.stderr, res.stdout + res.stderr
    assert "Stampede3" in res.stderr
    assert not (node / "w" / "monitor" / "rpmbuild").exists()
    assert _calls(node) == []


def test_verify_only_check_refuses_a_localhost_site_broker_off_stampede3(node: Path) -> None:
    # The release RPM the visit leaves installed would send to localhost: refuse before the
    # debug RPM is built (LS6 c318-006 2026-12-22 had no site conf).
    res = _run(node, check=True, verify=True)
    assert res.returncode == 1
    assert "STOP: no site broker" in res.stdout, res.stdout
    assert "CHECK OK" not in res.stdout
    res = _run(node, "stampede3", check=True, verify=True)
    assert res.returncode == 0, res.stdout
    _site_broker(node)
    assert _run(node, check=True, verify=True).returncode == 0


def test_every_mode_records_the_cluster_for_the_post_run(node: Path) -> None:
    _run(node, check=True)
    assert (node / "home" / "hps_campaign" / "cluster").read_text() == "ls6\n"


@pytest.mark.parametrize("left", ["0:10:00", ""])
def test_verify_only_check_needs_no_allocation_of_its_own(node: Path, left: str) -> None:
    # The joint gate covers the verify, the release build and install and the pack.
    _site_broker(node)
    res = _run(node, check=True, verify=True, SQ=left)
    assert res.returncode == 0, res.stdout
    assert res.stdout.splitlines()[-1] == "CHECK OK"


def test_verify_only_min_hours_is_0() -> None:
    text = SCRIPT.read_text()
    assert int(re.search(r"\|\| MIN_HOURS=(\d+)$", text, re.M).group(1)) == 0
    assert "MONITOR_RELEASE_HOURLY_SEC" not in text and "WINDOW_SLACK_S" not in text


def test_verify_only_check_needs_no_broker_keys(node: Path) -> None:
    # The node has no conf (removed by hand before the visit); the release RPM carries the site
    # conf, so the runner reads no broker keys.
    _site_broker(node)
    (node / "etc" / "hpcperfstats.conf").unlink()
    res = _run(node, check=True, verify=True)
    assert res.returncode == 0, res.stdout
    assert "broker=" not in res.stdout and "STOP" not in res.stdout
    assert not (node / "home" / "hps_campaign" / "broker.conf").exists()


def test_check_keeps_the_node_broker_keys_for_the_run_after_the_debug_erase(node: Path) -> None:
    # LS6: the site file says localhost, so the broker is the node's conf, which the verify
    # replaces with the debug RPM's conf and the debug erase removes.
    res = _run(node, check=True)
    assert res.returncode == 0, res.stdout
    keys = node / "home" / "hps_campaign" / "broker.conf"
    assert keys.read_text() == SITE_CONF
    assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    (node / "etc" / "hpcperfstats.conf").unlink()
    res = _run(node)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "broker=stats.ls6.example queue=ls6 from {}".format(keys) in res.stdout
    conf = (node / "home" / "hps_campaign" / "measure.conf").read_text().splitlines()
    assert conf[:5] == ["server stats.ls6.example", "queue ls6", "port 5672", "user guest",
                        "password secret"]


def test_no_node_conf_and_no_kept_keys_stops(node: Path) -> None:
    (node / "etc" / "hpcperfstats.conf").unlink()
    res = _run(node, check=True)
    assert res.returncode == 1
    assert "STOP: no server in {}".format(node / "home" / "hps_campaign" / "broker.conf") \
        in res.stdout

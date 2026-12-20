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


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def node(tmp_path: Path) -> Path:
    """A fake monitor checkout (site conf points at localhost, as on LS6) plus stub commands."""
    mon = tmp_path / "w" / "monitor"
    (mon / "measurement" / "bin").mkdir(parents=True)
    shutil.copy(SCRIPT, mon / "measurement" / "bin" / SCRIPT.name)
    (mon / "measurement" / "lib").mkdir()
    shutil.copy(SCRIPT.parents[1] / "lib" / "pre_visit.sh", mon / "measurement" / "lib")
    _exe(mon / "measurement" / "bin" / "run_overhead_profile.sh",
         '#!/bin/bash\necho "harness $* py=$HPCPERFSTATS_PYTHON"\n')
    (mon / "scripts" / "fleet").mkdir(parents=True)
    (mon / "scripts" / "fleet" / "ls6.force").touch()
    _exe(mon / "scripts" / "build_static_bundle.sh",
         '#!/bin/bash\n[ -z "${BF:-}" ] || { echo "configure: error: C compiler cannot '
         'create executables"; exit 77; }\n')
    _exe(mon / "scripts" / "prepare_rpmbuild_ls6.sh", PREPARE)
    _exe(mon / "measurement" / "bin" / "campaign_post_node.sh",
         '#!/bin/bash\necho "post $* camp=$HPCS_CAMPAIGN unit=$HPCS_UNIT_STATE" >>"$HOME/calls"\n'
         'cp "$HPCS_ETC_CONF" "$HOME/conf_during_post" 2>/dev/null\necho "post ran"\n'
         '[ -z "${POST_VERDICT:-}" ] || echo "== verify-only verdict: $POST_VERDICT"\n'
         'exit "${POST_RC:-0}"\n')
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


@pytest.mark.parametrize("left, ok", [("0:59:00", False), ("1:00:00", True)])
def test_verify_only_check_needs_1_hour(node: Path, left: str, ok: bool) -> None:
    res = _run(node, check=True, verify=True, SQ=left)
    assert (res.returncode == 0) is ok, res.stdout
    assert ("CHECK OK" in res.stdout) is ok
    if not ok:
        assert "STOP: need >= 1 h left" in res.stdout


def test_verify_only_min_hours_cover_the_release_build_install_and_pack() -> None:
    """Release build (7-14 min on the v31fit nodes; 30 min budgeted), then the RPM install, the
    conf and unit restore and the pack (10 min budgeted). No release window and no hourly wait."""
    text = SCRIPT.read_text()
    min_h = int(re.search(r"\|\| MIN_HOURS=(\d+)$", text, re.M).group(1))
    assert min_h * 3600 >= 1800 + 600, min_h
    assert "MONITOR_RELEASE_HOURLY_SEC" not in text and "WINDOW_SLACK_S" not in text


def test_verify_only_installs_the_release_rpm_then_packs_without_running_it(node: Path) -> None:
    res = _run(node, verify=True)
    assert res.returncode == 0, res.stdout + res.stderr
    calls = _calls(node)
    order = ["rpm -Uvh --replacepkgs rpmbuild/RPMS/x86_64/hpcperfstatsd-3.1-1.el8.x86_64.rpm",
             "post --verify-only camp=v315 unit=disable stop (post-erase record, no pre-visit "
             "record)", "systemctl disable hpcperfstats", "systemctl stop hpcperfstats"]
    at = [calls.index(c) for c in order]
    assert at == sorted(at), calls
    # No campaign conf, no daemon run and no journal wait: the spool step ran on the debug daemon.
    assert "systemctl start hpcperfstats" not in calls, calls
    assert "systemctl daemon-reload" not in calls, calls
    assert not any(c.startswith("journalctl ") for c in calls), calls
    assert not (node / "home" / "hps_campaign" / "measure.conf").exists()
    assert (node / "home" / "conf_during_post").read_text() == SITE_CONF
    assert _log(node, wait=0.5) == ""
    # End state as the full visit leaves it: the release RPM, the site conf back, the unit in
    # its state from before the install (here inactive and disabled).
    assert (node / "etc" / "hpcperfstats.conf").read_text() == SITE_CONF
    assert calls[-1] == "systemctl stop hpcperfstats", calls
    # The post step makes the visit's run directory; the node runner makes none.
    assert not list((node / "w" / "monitor" / "measurement" / "results").glob("v315_verify_*"))


PRE_CONF = "server prod.example\nqueue ls6\nuser guest\npassword pre\n"


def test_verify_only_broker_keys_come_from_the_pre_visit_conf_after_the_erase(node: Path) -> None:
    # LS6: the site file says localhost, so the broker is the node's conf, which the debug RPM
    # erase removed; without the pre-visit copy the runner stopped before the release install.
    camp = node / "home" / "hps_campaign"
    camp.mkdir(parents=True)
    (camp / "pre_visit.conf").write_text(PRE_CONF)
    (node / "etc" / "hpcperfstats.conf").unlink()
    res = _run(node, check=True, verify=True)
    assert res.returncode == 0, res.stdout
    assert "broker=prod.example queue=ls6 from {}".format(camp / "pre_visit.conf") in res.stdout


@pytest.mark.parametrize("unit, tail", [
    ("enable restart", ["systemctl enable hpcperfstats", "systemctl restart hpcperfstats"]),
    ("disable stop", ["systemctl disable hpcperfstats", "systemctl stop hpcperfstats"])])
def test_verify_only_restores_the_pre_visit_unit_state_and_conf(node: Path, unit: str,
                                                                tail: list) -> None:
    # The joint visit recorded them before the debug RPM install; the debug erase left no conf
    # and a disabled, stopped unit, which is not the node's own state.
    camp = node / "home" / "hps_campaign"
    camp.mkdir(parents=True)
    (camp / "pre_visit_unit").write_text(unit + "\n")
    (camp / "pre_visit.conf").write_text(PRE_CONF)
    (node / "etc" / "hpcperfstats.conf").unlink()
    res = _run(node, verify=True)
    assert res.returncode == 0, res.stdout + res.stderr
    calls = _calls(node)
    assert calls[-2:] == tail, calls
    assert "post --verify-only camp=v315 unit=%s (pre-visit record)" % unit in calls
    assert (node / "etc" / "hpcperfstats.conf").read_text() == PRE_CONF
    assert not (camp / "pre_visit_unit").exists() and not (camp / "pre_visit.conf").exists()
    assert "== end state: " in res.stdout and "unit %s" % unit.split()[1] in res.stdout


def test_verify_only_pre_visit_record_wins_over_a_post_erase_conf(node: Path) -> None:
    camp = node / "home" / "hps_campaign"
    camp.mkdir(parents=True)
    (camp / "pre_visit_unit").write_text("enable restart\n")
    (camp / "pre_visit.conf").write_text("server prod.example\n")
    res = _run(node, verify=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (node / "etc" / "hpcperfstats.conf").read_text() == "server prod.example\n"


def test_verify_only_rpm_failure_keeps_the_pre_visit_record_for_the_rerun(node: Path) -> None:
    camp = node / "home" / "hps_campaign"
    camp.mkdir(parents=True)
    (camp / "pre_visit_unit").write_text("enable restart\n")
    res = _run(node, verify=True, UVH_RC="1")
    assert res.returncode == 1
    assert (camp / "pre_visit_unit").read_text() == "enable restart\n"


def test_verify_only_restores_an_active_enabled_unit(node: Path) -> None:
    res = _run(node, verify=True, UNIT_ACTIVE="1", UNIT_ENABLED="1")
    assert res.returncode == 0, res.stdout + res.stderr
    calls = _calls(node)
    assert calls[-2:] == ["systemctl enable hpcperfstats", "systemctl restart hpcperfstats"], calls


def test_verify_only_without_a_prior_site_conf_keeps_the_release_rpm_conf(node: Path) -> None:
    (node / "etc" / "hpcperfstats.conf").unlink()
    (node / "w" / "monitor" / "site" / "hpcperfstats.site.conf").write_text(SITE_CONF)
    res = _run(node, verify=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not (node / "etc" / "hpcperfstats.conf").exists()
    assert "kept the release RPM's conf (no prior site conf)" in res.stdout


@pytest.mark.parametrize("env, rc", [({"POST_RC": "1"}, 1), ({"UVH_RC": "1"}, 1)])
def test_verify_only_restores_conf_and_unit_on_failure(node: Path, env: dict, rc: int) -> None:
    res = _run(node, verify=True, UNIT_ACTIVE="1", **env)
    assert res.returncode == rc, res.stdout + res.stderr
    assert (node / "etc" / "hpcperfstats.conf").read_text() == SITE_CONF
    calls = _calls(node)
    assert calls[-2:] == ["systemctl disable hpcperfstats", "systemctl restart hpcperfstats"], calls
    if "UVH_RC" in env:
        assert "STOP: rpm -Uvh" in res.stdout
        assert not any(c.startswith("post ") for c in calls)


@pytest.mark.parametrize("env, rc, last", [
    ({"POST_VERDICT": "PASS (correctness PASS rc=0, spool drain PASS rc=0)"}, 0,
     "== verify-only visit: PASS (correctness PASS rc=0, spool drain PASS rc=0)"),
    ({"POST_VERDICT": "FAIL (correctness PASS rc=0, spool drain FAIL rc=1)", "POST_RC": "1"},
     1, "== verify-only visit: FAIL (correctness PASS rc=0, spool drain FAIL rc=1)"),
    ({"UVH_RC": "1"}, 1, "== verify-only visit: FAIL (exit 1, no post-run verdict)")])
def test_verify_only_last_line_is_the_visit_verdict(node: Path, env: dict, rc: int,
                                                     last: str) -> None:
    # The joint visit execs this script, so its last line ends joint.log.
    res = _run(node, verify=True, **env)
    assert res.returncode == rc, res.stdout + res.stderr
    assert res.stdout.rstrip().splitlines()[-1] == last

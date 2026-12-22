"""measurement/lib/remove_package.sh: the last step of every campaign visit.

The node is handed back without hpcperfstatsd and without any conf of ours (user decision
2026-12-21): a campaign Release left installed sorts above the sys admins' next fleet RPM and
breaks their package workflow. The daemon's unsent spool goes too (user decision 2026-12-22), so
the next fleet daemon never sends a visit's debug-run samples. These tests drive
remove_monitor_package with stub systemctl / rpm commands and a fake /etc and /var/lib tree.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[1] / "lib" / "remove_package.sh"

# rpm -q succeeds while $HOME/installed exists; rpm -e removes it unless RPM_E_RC is set.
RPM = ('echo "rpm $*" >>"$CALLS"; case "$1" in '
       '-q) [ -e "$HOME/installed" ] && echo hpcperfstatsd-3.1-5.v315.el9.x86_64;;'
       '-e) [ -n "${RPM_E_RC:-}" ] && exit "$RPM_E_RC"; rm -f "$HOME/installed";; esac')
STUBS = {"rpm": RPM, "systemctl": 'echo "systemctl $*" >>"$CALLS"', "timeout": 'shift; "$@"'}
BASE_TOOLS = ("bash", "rm", "rmdir", "cat")


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def node(tmp_path):
    for name, body in STUBS.items():
        _exe(tmp_path / "stubs" / name, body)
    (tmp_path / "sysbin").mkdir()
    for tool in BASE_TOOLS:
        os.symlink(shutil.which(tool), str(tmp_path / "sysbin" / tool))
    etc = tmp_path / "etc" / "hpcperfstats"
    etc.mkdir(parents=True)
    for name in ("hpcperfstats.conf", "hpcperfstats.conf.rpmsave", "hpcperfstats.conf.rpmnew"):
        (etc / name).write_text("server stats.example\npassword secret\n")
    sc = tmp_path / "etc" / "sysconfig"
    sc.mkdir()
    for name in ("hpcperfstatsd", "hpcperfstatsd.rpmsave", "other"):
        (sc / name).write_text("# x\n")
    camp = tmp_path / "hps_campaign"
    camp.mkdir()
    for name in ("broker.conf", "measure.conf", "pre_visit.conf", "pre_visit_unit",
                 "site_conf.saved", "campaign.lock"):
        (camp / name).write_text("x\n")
    dump = dump_dir(tmp_path)
    dump.mkdir(parents=True)
    for i in range(3):
        (dump / "spool.{}".format(i)).write_text("100.0 1 c318-006\n")
    (tmp_path / "installed").touch()
    return tmp_path


def dump_dir(node):
    return node / "var" / "lib" / "hpcperfstats" / "dump"


def run(node, script="remove_monitor_package; echo rc=$?", **env):
    full = {"PATH": "{}:{}".format(node / "stubs", node / "sysbin"), "HOME": str(node),
            "CALLS": str(node / "calls"),
            "HPCS_ETC_DIR": str(node / "etc" / "hpcperfstats"),
            "HPCS_SYSCONFIG": str(node / "etc" / "sysconfig" / "hpcperfstatsd"),
            "HPCS_DUMP_DIR": str(dump_dir(node))}
    full.update(env)
    res = subprocess.run(["bash", "-c", '. "$1"; ' + script, "x", str(LIB)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=30, check=False)
    calls = node / "calls"
    return res, calls.read_text().splitlines() if calls.exists() else []


def test_stops_the_unit_erases_the_package_and_removes_every_conf(node):
    res, calls = run(node)
    assert res.stdout.splitlines() == [
        "== removed hpcperfstatsd and {} (rpm -q: not installed)".format(
            node / "etc" / "hpcperfstats"),
        "rc=0"], res.stdout + res.stderr
    assert calls[:3] == ["systemctl stop hpcperfstats", "rpm -q hpcperfstatsd",
                         "rpm -e hpcperfstatsd"], calls
    assert not (node / "etc" / "hpcperfstats").exists()
    assert sorted(p.name for p in (node / "etc" / "sysconfig").iterdir()) == ["other"]
    # The visit's conf copies go too; the lock and anything else under ~/hps_campaign stay.
    assert sorted(p.name for p in (node / "hps_campaign").iterdir()) == ["campaign.lock"]
    assert "secret" not in res.stdout


def test_nothing_installed_still_removes_the_confs(node):
    (node / "installed").unlink()
    res, calls = run(node)
    assert "rc=0" in res.stdout
    assert "rpm -e hpcperfstatsd" not in calls
    assert not (node / "etc" / "hpcperfstats").exists()


def test_failed_erase_is_a_stop_with_the_recovery_line(node):
    res, _ = run(node, RPM_E_RC="1")
    lines = res.stdout.splitlines()
    assert lines[0] == ("STOP: hpcperfstatsd still installed; as root: rpm -e hpcperfstatsd; "
                        "rm -rf {} {}".format(node / "etc" / "hpcperfstats", dump_dir(node))), \
        res.stdout
    assert lines[1] == "rc=1"


def test_second_call_returns_the_first_result_without_running_again(node):
    res, calls = run(node, script="remove_monitor_package; remove_monitor_package; echo rc=$?")
    assert res.stdout.count("== removed ") == 1
    assert "rc=0" in res.stdout
    assert calls.count("systemctl stop hpcperfstats") == 1


def test_spool_and_its_empty_parent_go(node):
    res, _ = run(node)
    assert "rc=0" in res.stdout, res.stdout + res.stderr
    assert not dump_dir(node).parent.exists()
    assert (node / "var" / "lib").is_dir()


def test_spool_parent_with_another_file_stays(node):
    keep = dump_dir(node).parent / "admin.note"
    keep.write_text("x\n")
    res, _ = run(node)
    assert "rc=0" in res.stdout, res.stdout + res.stderr
    assert not dump_dir(node).exists()
    assert keep.read_text() == "x\n"


def test_symlinked_spool_removes_the_link_not_its_target(node):
    target = node / "elsewhere"
    target.mkdir()
    (target / "keep.dat").write_text("x\n")
    shutil.rmtree(str(dump_dir(node)))
    os.symlink(str(target), str(dump_dir(node)))
    # A trailing slash would make rm -rf descend through the link.
    res, _ = run(node, HPCS_DUMP_DIR=str(dump_dir(node)) + "/")
    assert "rc=0" in res.stdout, res.stdout + res.stderr
    assert not os.path.lexists(str(dump_dir(node)))
    assert (target / "keep.dat").read_text() == "x\n"


def test_missing_spool_is_not_an_error(node):
    shutil.rmtree(str(dump_dir(node).parent))
    res, _ = run(node)
    assert "rc=0" in res.stdout, res.stdout + res.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root deletes inside a read-only directory")
def test_spool_that_stays_is_a_stop_with_the_recovery_line(node):
    parent = dump_dir(node).parent
    parent.chmod(0o500)
    try:
        res, _ = run(node)
    finally:
        parent.chmod(0o700)
    lines = res.stdout.splitlines()
    assert lines[0] == ("STOP: {0} still there; as root: rpm -e hpcperfstatsd; "
                        "rm -rf {1} {0}".format(dump_dir(node), node / "etc" / "hpcperfstats")), \
        res.stdout
    assert lines[1] == "rc=1"


def test_library_parses():
    subprocess.run(["bash", "-n", str(LIB)], check=True)

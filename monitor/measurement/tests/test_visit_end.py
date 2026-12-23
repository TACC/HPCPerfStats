"""measurement/lib/visit_end.sh: how a campaign visit leaves a node it does not hand back.

User decision 2026-12-22: on LS6, Vista and Horizon the node keeps hpcperfstats after a visit,
on the release RPM the visit built and with the conf that RPM was built with (the checkout's site
overlay); Stampede3 nodes are handed back by hand. keep_release installs that RPM through
rpm_debug_shm_verify.sh's PACKAGED_CONF path, enables and restarts the unit and waits, bounded,
for an active unit with the daemon's startup Config line. These tests drive it with stub rpm /
systemctl / journalctl / sudo / rpm2cpio / cpio commands and a fake /etc conf path.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

MON = Path(__file__).resolve().parents[2]
LIB = MON / "measurement" / "lib" / "visit_end.sh"
NVRA = "hpcperfstatsd-3.1-5.v315.el9.x86_64"

STUBS = {
    # Installed after an rpm -Uvh unless UVH_RC is set; rpm -q prints the NVRA or rpm's message.
    "rpm": ('echo "rpm $*" >>"$CALLS"; case "$1" in '
            '-Uvh) [ -n "${UVH_RC:-}" ] && exit "$UVH_RC"; touch "$HOME/installed";; '
            '-q) [ -e "$HOME/installed" ] && { echo "' + NVRA + '"; exit 0; }; '
            'echo "package hpcperfstatsd is not installed"; exit 1;; esac'),
    "sudo": '"$@"',
    "rpm2cpio": 'echo "rpm2cpio $*" >>"$CALLS"; echo cpio-stream',
    "cpio": 'cat >/dev/null; printf "server site.example\\nqueue ls6\\n"',
    "systemctl": ('echo "systemctl $*" >>"$CALLS"; '
                  '[ "$1" = is-active ] && echo "${UNIT_STATE:-active}"; true'),
    "journalctl": ('echo "journalctl $*" >>"$CALLS"; [ -n "${NO_CONFIG:-}" ] || '
                   'echo "INFO: Config: server=site.example port=5672 sample_freq=600.0s"'),
    "sleep": 'echo "sleep $*" >>"$CALLS"',
}
BASE_TOOLS = ("bash", "cat", "date", "dirname", "grep", "head", "install", "mktemp", "rm", "tail", "touch")


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def node(tmp_path):
    """A fake checkout with the real rpm_debug_shm_verify.sh, a built release RPM and stubs."""
    mon = tmp_path / "w" / "monitor"
    (mon / "scripts" / "lib").mkdir(parents=True)
    for rel in ("scripts/rpm_debug_shm_verify.sh", "scripts/lib/node_check_common.sh"):
        shutil.copy(str(MON / rel), str(mon / rel))
    rpms = mon / "rpmbuild" / "RPMS" / "x86_64"
    rpms.mkdir(parents=True)
    (rpms / (NVRA + ".rpm")).write_text("rpm\n")
    (rpms / "hpcperfstatsd-debuginfo-3.1-5.v315.el9.x86_64.rpm").write_text("rpm\n")
    for name, body in STUBS.items():
        _exe(tmp_path / "stubs" / name, body)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for tool in BASE_TOOLS:
        os.symlink(shutil.which(tool), str(sysbin / tool))
    return tmp_path, mon


def run(node, script, **env):
    tmp, mon = node
    full = {"PATH": "{}:{}".format(tmp / "stubs", tmp / "sysbin"), "HOME": str(tmp),
            "CALLS": str(tmp / "calls"),
            "HPCPERFSTATS_CONF": str(tmp / "etc" / "hpcperfstats" / "hpcperfstats.conf")}
    full.update(env)
    res = subprocess.run(["bash", "-c", '. "$0"; ' + script, str(LIB)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=60, check=False, cwd=str(mon))
    calls = tmp / "calls"
    return res, calls.read_text() if calls.exists() else ""


def test_keep_release_installs_the_packaged_conf_then_enables_and_waits_for_config(node):
    tmp, mon = node
    res, calls = run(node, 'keep_release "$PWD"; echo rc=$?')
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "== release installed: {} active".format(NVRA), "rc=0"], res.stdout + res.stderr
    conf = tmp / "etc" / "hpcperfstats" / "hpcperfstats.conf"
    # The RPM's own conf (the site overlay it was built with), its directory created first.
    assert conf.read_text() == "server site.example\nqueue ls6\n"
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    order = ["rpm2cpio " + str(mon / "rpmbuild" / "RPMS" / "x86_64" / (NVRA + ".rpm")),
             "rpm -Uvh --replacepkgs --replacefiles", "systemctl enable hpcperfstats",
             "systemctl restart hpcperfstats", "systemctl is-active hpcperfstats",
             "journalctl -u hpcperfstats --since @"]
    at = [calls.index(line) for line in order]
    assert at == sorted(at), calls
    assert "debuginfo" not in calls
    # The Config line names the broker: it is checked, never printed.
    assert "site.example" not in res.stdout


def test_keep_release_without_a_built_rpm_fails_and_installs_nothing(node):
    _, mon = node
    shutil.rmtree(str(mon / "rpmbuild"))
    res, calls = run(node, 'keep_release "$PWD"; echo rc=$?')
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "== release FAIL: no release RPM in {}/rpmbuild/RPMS; package hpcperfstatsd is not "
        "installed".format(mon), "rc=1"], res.stdout
    assert "-Uvh" not in calls and "systemctl" not in calls


def test_keep_release_failed_install_says_the_node_has_no_package(node):
    res, calls = run(node, 'keep_release "$PWD"; echo rc=$?', UVH_RC="1")
    last = res.stdout.rstrip().splitlines()[-2]
    assert last.startswith("== release FAIL: rpm -Uvh " + NVRA + ".rpm with its packaged conf "
                           "failed; package hpcperfstatsd is not installed"), res.stdout
    assert res.stdout.rstrip().endswith("rc=1")
    # No removal of any kind follows a failure.
    assert "rpm -e" not in calls and "systemctl stop" not in calls


@pytest.mark.parametrize("env", [{"UNIT_STATE": "failed"}, {"NO_CONFIG": "1"}])
def test_keep_release_waits_a_bounded_time_for_an_active_unit_with_its_config_line(node, env):
    res, calls = run(node, 'keep_release "$PWD"; echo rc=$?', HPCS_RELEASE_WAIT="0", **env)
    lines = res.stdout.rstrip().splitlines()
    assert lines[-2] == ("== release FAIL: unit not active with a Config line within 0 s; "
                         + NVRA), res.stdout
    assert lines[-1] == "rc=1"
    assert "rpm -e" not in calls and "systemctl stop" not in calls


def test_keep_release_polls_until_the_config_line_appears(node):
    tmp, _ = node
    # The Config line shows up on the third journal read.
    _exe(tmp / "stubs" / "journalctl",
         'echo "journalctl $*" >>"$CALLS"; n=$(grep -c "^journalctl" "$CALLS"); '
         '[ "$n" -ge 3 ] && echo "INFO: Config: server=x"; true')
    res, calls = run(node, 'keep_release "$PWD"; echo rc=$?')
    assert "== release installed: {} active".format(NVRA) in res.stdout, res.stdout
    assert calls.count("sleep 2") == 2, calls


def test_handback_pointer_names_the_runbook_section():
    text = (MON / "measurement" / "RUNBOOK.md").read_text()
    res = subprocess.run(["bash", "-c", '. "$0"; echo "$HANDBACK_POINTER"', str(LIB)],
                         stdout=subprocess.PIPE, universal_newlines=True, check=True)
    line = res.stdout.strip()
    assert line == ("== Stampede3: hand the node back by hand "
                    "(measurement/RUNBOOK.md, Hand a Stampede3 node back)")
    assert "\n## Hand a Stampede3 node back\n" in text


def test_drop_campaign_keys_removes_only_the_two_credential_copies(node):
    # User decision 2026-12-22 ("Delete them everywhere"): every visit end drops the broker key
    # copies the campaign keeps; the lock, the cluster record and the python shim stay.
    tmp, _ = node
    camp = tmp / "hps_campaign"
    (camp / "py").mkdir(parents=True)
    for name in ("broker.conf", "measure.conf", "campaign.lock", "cluster"):
        (camp / name).write_text("x\n")
    res, calls = run(node, "drop_campaign_keys; drop_campaign_keys; echo rc=$?")
    assert res.stdout.strip() == "rc=0", res.stdout + res.stderr
    assert sorted(p.name for p in camp.iterdir()) == ["campaign.lock", "cluster", "py"]
    assert calls == ""


def test_lib_removes_no_package_conf_or_spool():
    text = LIB.read_text()
    for word in ("rpm -e", "rm -rf", "/var/lib/hpcperfstats", "systemctl stop", "sysconfig"):
        assert word not in text

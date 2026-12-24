"""bin/spool_drain_check.sh on a fake dump dir with stub systemctl / journalctl.

The node step behind spool-first (monitor 3.1-5): the conf's broker goes to a closed local port,
the daemon runs past its RAM window so samples spill into spool-*.sfs segments, a stop / start
under the closed port adds a second segment, then the conf is restored and the restarted daemon
must drain the spool oldest segment first, with spool.cursor never moving back, until no segment
is left, and the journal must hold no lost or dropped samples. These tests lock the verdicts,
the restore of the conf and of the unit state on every exit path, and that the broker
credentials never reach the output.
"""

import os
import re
import stat
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "spool_drain_check.sh"

CONF = ("server broker.example\nqueue site\nport 5672\nuser bob\npassword s3cr3t\n"
        "sample_freq 0.1\nsend_freq 0.1\nbuffer_hours 6\n")

# A fake daemon driven through systemctl. A start under the closed-port conf (server 127.0.0.1)
# spills one segment at once (the runtime spill past the RAM window); stopping such a daemon
# spills its RAM ring into a new segment (shutdown). A start under any other conf drains the
# segments in the background: spool.cursor names the segment being sent, then the segment goes;
# the cursor goes with the last one. DRAIN_ORDER=reverse drains newest first, NO_DRAIN keeps
# the segments, NO_SPOOL never writes one, CURSOR_BACK writes a cursor that moves back.
# TRAILERS=1 makes it a DEBUG daemon with the spool report: each start and stop logs a status
# line with the current %spool trailer (the outage grows unsent_records and lowers left_s), and
# the drain daemon logs one more after the last segment went (POST_UNSENT records). TRAILERS=bare
# logs DEBUG status lines without a trailer; LEFT_FLAT keeps left_s, BIND2 is the bind at the
# outage stops, STUCK keeps unsent_records, NO_POST logs nothing after the drain.
SYSTEMCTL = r'''
echo "$*" >>"$CALLS"
run="$STATE/run"; mode="$STATE/mode"; seq="$STATE/seq"
trail() {
  [ -n "${TRAILERS:-}" ] || return 0
  u=$(cat "$STATE/unsent" 2>/dev/null || echo 4)
  [ -z "${STUCK:-}" ] && u=$((u + ${1:-0})); echo "$u" >"$STATE/unsent"
  left=$((100000 - u * 10)); [ -n "${LEFT_FLAT:-}" ] && left=100000
  tr="%spool v=1 t=$(date +%s.%6N) left_s=$left bind=${2:-records} unsent_records=$u"
  [ "$TRAILERS" = bare ] && tr=""
  echo "hpcperfstatsd: #acc_processed = 1, #cur_buffered = 2/6 $tr" >>"$JOURNAL"
}
spill() {
  [ -n "${NO_SPOOL:-}" ] && return 0
  n=$(( $(cat "$seq" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$seq"
  printf 'rec\n' >"$DUMP/$(printf 'spool-%016d.sfs' "$n")"
}
stop_daemon() {
  [ "$(cat "$run" 2>/dev/null)" = active ] && [ "$(cat "$mode")" = outage ] && spill \
    && trail 6 "${BIND2:-records}"
  echo inactive >"$run"
}
start_daemon() {
  starts=$(( $(cat "$STATE/starts" 2>/dev/null || echo 0) + 1 )); echo "$starts" >"$STATE/starts"
  [ "${START_FAIL:-0}" = "$starts" ] && return 1
  echo active >"$run"
  if grep -q '^server 127.0.0.1$' "$HPCS_DAEMON_CONF"; then
    echo outage >"$mode"; grep '^port ' "$HPCS_DAEMON_CONF" >>"$CALLS"; spill; trail 6
    return 0
  fi
  echo normal >"$mode"
  trail 0
  [ -n "${NO_DRAIN:-}" ] && return 0
  (
    sleep 0.2
    order=(sort); [ "${DRAIN_ORDER:-}" = reverse ] && order=(sort -r)
    for f in $(cd "$DUMP" && ls spool-*.sfs 2>/dev/null | "${order[@]}"); do
      echo "file=$f offset=100" >"$DUMP/spool.cursor"; sleep 0.15
      [ -n "${CURSOR_BACK:-}" ] && { echo "file=$f offset=40" >"$DUMP/spool.cursor"; sleep 0.15; }
      rm -f "$DUMP/$f"; sleep 0.15
    done
    rm -f "$DUMP/spool.cursor"
    sleep 0.1
    [ -n "${NO_POST:-}" ] || { echo "${POST_UNSENT:-3}" >"$STATE/unsent"; STUCK=1 trail 0; }
  ) >/dev/null 2>&1 &
}
case "$1" in
  is-active) s="$(cat "$run" 2>/dev/null || echo "${UNIT_ACTIVE:-inactive}")"; echo "$s"
    [ "$s" = active ];;
  stop) stop_daemon;;
  start) start_daemon;;
  restart) stop_daemon; start_daemon;;
esac
'''
JOURNAL = 'cat "$JOURNAL" 2>/dev/null; true'


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tree(tmp_path):
    stubs = tmp_path / "stubs"
    _exe(stubs / "systemctl", SYSTEMCTL)
    _exe(stubs / "journalctl", JOURNAL)
    _exe(stubs / "pgrep", 'exit "${PGREP_RC:-1}"')
    _exe(stubs / "hostname", "echo c460-220")
    (tmp_path / "dump").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "net").mkdir()
    # One listening socket on port 5672 (0x1628); port 1 is closed.
    (tmp_path / "net" / "tcp").write_text(
        "  sl  local_address rem_address   st\n"
        "   0: 00000000:1628 00000000:0000 0A 00000000:00000000\n")
    (tmp_path / "net" / "tcp6").write_text("  sl  local_address rem_address   st\n")
    (tmp_path / "hpcperfstats.conf").write_text(CONF)
    (tmp_path / "old_daemon").write_bytes(b"\x7fELF spool_bad=%lu\n")
    (tmp_path / "new_daemon").write_bytes(b"\x7fELF spool_bad=%lu spool_left_s=%lld\n")
    return tmp_path


def run(tree, *args, **env):
    full = {"PATH": "{}:/usr/bin:/bin".format(tree / "stubs"), "CALLS": str(tree / "calls"),
            "STATE": str(tree / "state"), "DUMP": str(tree / "dump"),
            "HPCS_DAEMON_CONF": str(tree / "hpcperfstats.conf"),
            "HPCS_DUMP_DIR": str(tree / "dump"), "HPCS_PROC_NET": str(tree / "net"),
            "JOURNAL": str(tree / "journal"), "HPCS_SPOOL_GRACE": "0",
            "HPCS_SPOOL_POLL": "0.02", "HPCS_SPOOL_DRAIN_BOUND": "5",
            "HPCS_SPOOL_TRAILER_WAIT": "3", "HPCS_DAEMON_BIN": str(tree / "old_daemon")}
    full.update(env)
    res = subprocess.run(["bash", str(SCRIPT), *args], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True, env=full,
                         timeout=60, check=False)
    calls = tree / "calls"
    return res, calls.read_text() if calls.exists() else ""


def verdict(res):
    return res.stdout.rstrip().splitlines()[-1]


def test_segments_spill_and_drain_oldest_first(tree):
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout
    assert verdict(res).startswith("PASS spool_drain:"), res.stdout
    assert "segments=4" in verdict(res)
    # the outage daemons saw the closed local port, the drain daemon the site broker
    assert calls.count("port 1\n") == 2, calls
    assert (tree / "hpcperfstats.conf").read_text() == CONF
    assert not list((tree / "dump").glob("spool-*.sfs"))


def test_credentials_never_reach_the_output(tree):
    res, _ = run(tree)
    assert "s3cr3t" not in res.stdout and "bob" not in res.stdout
    assert "server 127.0.0.1 port 1" in res.stdout


def test_wait_covers_the_ram_window_from_the_conf(tree):
    # sample_freq 0.1, send_freq 0.1: window 2 * ceil(1) + 4 = 6 entries, waited 8 samples.
    res, _ = run(tree)
    assert "RAM window 6 samples, wait 0.8 s" in res.stdout, res.stdout


def test_newest_segment_drained_first_fails(tree):
    res, _ = run(tree, DRAIN_ORDER="reverse")
    assert res.returncode == 1, res.stdout
    assert verdict(res).startswith("FAIL spool_drain: spool-0000000000000004.sfs retired before"
                                   " older spool-0000000000000001.sfs"), res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == CONF


def test_cursor_moving_back_fails(tree):
    res, _ = run(tree, CURSOR_BACK="1")
    assert res.returncode == 1, res.stdout
    assert "FAIL spool_drain: spool.cursor moved back" in verdict(res), res.stdout


def test_no_segment_after_the_ram_window_fails(tree):
    res, _ = run(tree, NO_SPOOL="1")
    assert res.returncode == 1
    assert "FAIL spool_drain: no spool segment after" in verdict(res), res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == CONF


def test_spool_left_after_the_bound_fails(tree):
    res, _ = run(tree, NO_DRAIN="1", HPCS_SPOOL_DRAIN_BOUND="1")
    assert res.returncode == 1
    assert "FAIL spool_drain: 4 segment(s) left 1 s after the restore" in verdict(res), res.stdout


@pytest.mark.parametrize("line", [
    "hpcperfstatsd: Cannot spool 4 unsent sample(s) at shutdown (No space left); they are lost",
    "hpcperfstatsd: spool: cannot write under /var/lib/hpcperfstats/dump (EIO); samples stay in RAM",
    "hpcperfstatsd: hourly status: buffered=0/24 spooled=0 spool_bytes=0 spool_dropped=3 "
    "spool_fallback=0 spool_bad=0",
    "hpcperfstatsd: hourly status: buffered=0/24 spooled=0 spool_bytes=0 spool_dropped=0 "
    "spool_fallback=0 spool_bad=2",
])
def test_journal_loss_lines_fail(tree, line):
    (tree / "journal").write_text("hpcperfstatsd: Spooled 5 unsent sample(s) at shutdown\n"
                                  + line + "\n")
    res, _ = run(tree)
    assert res.returncode == 1, res.stdout
    assert verdict(res).startswith("FAIL spool_drain: journal:"), res.stdout


def test_clean_hourly_line_passes(tree):
    (tree / "journal").write_text("hpcperfstatsd: hourly status: buffered=0/24 spooled=0 "
                                  "spool_bytes=0 spool_dropped=0 spool_fallback=0 spool_bad=0\n")
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout


def test_active_unit_is_left_active_with_the_site_conf(tree):
    res, calls = run(tree, UNIT_ACTIVE="active")
    assert res.returncode == 0, res.stdout
    assert (tree / "state" / "run").read_text().strip() == "active"
    assert (tree / "state" / "mode").read_text().strip() == "normal"


def test_inactive_unit_is_stopped_again(tree):
    res, calls = run(tree, UNIT_ACTIVE="inactive")
    assert res.returncode == 0, res.stdout
    assert calls.splitlines()[-1] == "stop hpcperfstats"
    assert (tree / "state" / "run").read_text().strip() == "inactive"


@pytest.mark.parametrize("unit", ["active", "inactive"])
def test_failed_start_restores_the_conf_and_the_unit(tree, unit):
    res, calls = run(tree, START_FAIL="1", UNIT_ACTIVE=unit)
    assert res.returncode == 1, res.stdout
    assert "FAIL spool_drain: systemctl restart hpcperfstats failed" in res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == CONF
    last = calls.splitlines()[-1]
    assert last == ("restart hpcperfstats" if unit == "active" else "stop hpcperfstats"), calls


def test_sigterm_restores_the_conf_and_the_unit(tree):
    # The RAM-window wait is killed, as a job end or an operator's Ctrl-C would.
    _exe(tree / "stubs" / "sleep", 'if [ "$1" = 7.8 ]; then kill -TERM "$PPID"; fi; true')
    res, calls = run(tree, HPCS_SPOOL_GRACE="7", UNIT_ACTIVE="active")
    assert res.returncode == 143, res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == CONF
    assert calls.splitlines()[-1] == "restart hpcperfstats", calls
    assert (tree / "state" / "mode").read_text().strip() == "normal"


def test_existing_backlog_is_not_run_and_touches_nothing(tree):
    (tree / "dump" / "spool-0000000000000009.sfs").write_text("old\n")
    res, calls = run(tree)
    assert res.returncode == 77, res.stdout
    assert verdict(res).startswith("NOT_RUN spool_drain: 1 spool segment(s) already in")
    assert calls == ""


def test_listening_closed_port_candidate_is_not_run(tree):
    res, calls = run(tree, HPCS_SPOOL_CLOSED_PORT="5672")
    assert res.returncode == 77, res.stdout
    assert "NOT_RUN spool_drain: port 5672 has a listener" in verdict(res)
    assert calls == ""


def test_running_harness_is_not_run(tree):
    res, calls = run(tree, PGREP_RC="0")
    assert res.returncode == 77
    assert "NOT_RUN spool_drain: the overhead harness is running" in verdict(res)
    assert calls == ""


def test_missing_dump_dir_is_not_run(tree):
    res, calls = run(tree, HPCS_DUMP_DIR=str(tree / "nope"))
    assert res.returncode == 77
    assert "NOT_RUN spool_drain: no dump directory" in verdict(res)
    assert calls == ""


def test_script_is_executable_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def report(tree, **env):
    """A run against a daemon with the spool report (DEBUG trailers unless TRAILERS says
    otherwise); with trailers the journal starts with the pre-outage daemon's last one."""
    pre = env.pop("PRE_UNSENT", "4")
    if env.get("TRAILERS", "1") == "1":
        (tree / "journal").write_text(
            "hpcperfstatsd: #acc_processed = 9, #cur_buffered = 4/6 %%spool v=1 t=%.6f "
            "left_s=99960 bind=records unsent_records=%s\n" % (time.time() - 50, pre))
    full = {"TRAILERS": "1", "HPCS_DAEMON_BIN": str(tree / "new_daemon")}
    full.update(env)
    return run(tree, **full)


def test_debug_trailers_track_the_outage_and_the_drain(tree):
    res, _ = report(tree)
    assert res.returncode == 0, res.stdout
    assert "spool report: yes (spool_left_s= in " in res.stdout, res.stdout
    last = verdict(res)
    assert last.startswith("PASS spool_drain: segments=4"), last
    assert last.endswith("; spool report: outage unsent_records 10->28, left_s 99900->99720, "
                         "bind records->records; after the drain unsent_records 3 (bound 6)"), last


def test_unsent_records_not_growing_over_the_outage_fails(tree):
    res, _ = report(tree, STUCK="1")
    assert res.returncode == 1, res.stdout
    assert verdict(res) == ("FAIL spool_drain: spool report: unsent_records did not grow over "
                            "the outage (4->4)"), res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == CONF


def test_left_s_flat_with_the_same_bind_fails(tree):
    res, _ = report(tree, LEFT_FLAT="1")
    assert res.returncode == 1, res.stdout
    assert verdict(res) == ("FAIL spool_drain: spool report: left_s did not fall (100000->100000)"
                            " and bind stayed records over the outage"), res.stdout


def test_left_s_flat_with_a_bind_change_passes(tree):
    res, _ = report(tree, LEFT_FLAT="1", BIND2="warmup")
    assert res.returncode == 0, res.stdout
    assert "bind records->warmup" in verdict(res), res.stdout


def test_backlog_left_after_the_drain_fails(tree):
    res, _ = report(tree, POST_UNSENT="40")
    assert res.returncode == 1, res.stdout
    assert verdict(res) == ("FAIL spool_drain: spool report: unsent_records=40 after the drain, "
                            "pre-outage 4 (bound 6)"), res.stdout


def test_pre_outage_level_raises_the_bound(tree):
    res, _ = report(tree, POST_UNSENT="9", PRE_UNSENT="12")
    assert res.returncode == 0, res.stdout
    assert "after the drain unsent_records 9 (bound 12)" in verdict(res), res.stdout


def test_no_trailer_after_the_drain_fails(tree):
    res, _ = report(tree, NO_POST="1", HPCS_SPOOL_TRAILER_WAIT="0.5")
    assert res.returncode == 1, res.stdout
    assert verdict(res) == ("FAIL spool_drain: spool report: no DEBUG trailer within 0.5 s after "
                            "the drain"), res.stdout


def test_debug_status_lines_without_a_trailer_fail(tree):
    res, _ = report(tree, TRAILERS="bare")
    assert res.returncode == 1, res.stdout
    assert verdict(res) == ("FAIL spool_drain: spool report: no %spool v=1 trailer in the DEBUG "
                            "status lines"), res.stdout


def test_release_build_with_the_report_is_not_run_and_names_the_site_window(tree):
    res, _ = report(tree, TRAILERS="")
    assert res.returncode == 0, res.stdout
    assert verdict(res).endswith("; spool report NOT_RUN (no DEBUG status line: a release build "
                                 "logs no trailer)"), res.stdout
    out = res.stdout.splitlines()
    i = out.index("== site trailer check (site host, checkout root, after the visit):")
    block = out[i + 1:out.index("== end site trailer check")]
    assert block[0] == "podman exec -i hpcperfstats_pipeline_1 python3 - \\"
    assert block[1] == "  --host %s \\" % os.uname()[1]
    assert re.match(r"^  --start \S+Z --end \S+Z \\$", block[2]), block
    assert re.match(r"^  --outage \S+Z \S+Z \\$", block[3]), block
    assert block[4] == "  --sample-period 0.1 --warmup-max-s 1200 \\", block
    assert block[5] == "  < monitor/measurement/bin/spool_trailer_check.py"
    assert all(len(line) <= 68 for line in block), block


def test_older_daemon_is_not_run_and_prints_no_site_check(tree):
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout
    assert "spool report: no (spool_left_s= in " in res.stdout
    assert verdict(res).endswith("; spool report NOT_RUN (the installed daemon has no "
                                 "spool_left_s=: older build)"), res.stdout
    assert "site trailer check" not in res.stdout


# Release first-fail lines of src/stats_buffer_rmq.c, as journalctl -o short-iso prints them.
RMQ_LINES = (
    "2026-12-24T10:00:01+0000 c460-220 hpcperfstatsd[7]: hpcperfstatsd: RMQ broker blocks "
    "publishers (connection.blocked); sends skipped (count=1)\n"
    "2026-12-24T10:30:00+0000 c460-220 hpcperfstatsd[7]: hpcperfstatsd: RMQ broker blocks "
    "publishers (connection.blocked); sends skipped (count=40)\n"
    "2026-12-24T10:05:00+0000 c460-220 hpcperfstatsd[7]: hpcperfstatsd: RMQ broker nacked a "
    "publish; resending unacked messages (count=3)\n"
    "2026-12-24T10:06:00+0000 c460-220 hpcperfstatsd[7]: hpcperfstatsd: RMQ confirm timeout; "
    "reconnecting and resending unacked messages (count=2)\n")


def test_broker_first_fail_lines_are_notes_and_keep_the_verdict(tree):
    (tree / "journal").write_text(RMQ_LINES)
    res, _ = report(tree, TRAILERS="")
    assert res.returncode == 0, res.stdout
    assert verdict(res).startswith("PASS spool_drain: "), res.stdout
    notes = [line for line in res.stdout.splitlines() if line.startswith("NOTE spool_drain ")]
    assert notes == [
        "NOTE spool_drain rmq first-fail (information only): RMQ broker blocks publishers "
        "(connection.blocked); sends skipped: 2 line(s), count up to 40, first at "
        "2026-12-24T10:00:01+0000",
        "NOTE spool_drain rmq first-fail (information only): RMQ broker nacked a publish; "
        "resending unacked messages: 1 line(s), count up to 3, first at 2026-12-24T10:05:00+0000",
        "NOTE spool_drain rmq first-fail (information only): RMQ confirm timeout; reconnecting "
        "and resending unacked messages: 1 line(s), count up to 2, first at "
        "2026-12-24T10:06:00+0000"], res.stdout


def test_no_broker_first_fail_line_gives_no_note(tree):
    res, _ = report(tree, TRAILERS="")
    assert res.returncode == 0, res.stdout
    assert "NOTE spool_drain" not in res.stdout


def test_older_daemon_gives_no_broker_note(tree):
    (tree / "journal").write_text(RMQ_LINES)
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout
    assert "NOTE spool_drain" not in res.stdout


def test_broker_messages_match_journal_check():
    """The drain check and scripts/lib/journal_check.py read the same daemon lines."""
    text = SCRIPT.read_text()
    jc = (SCRIPT.parents[2] / "scripts" / "lib" / "journal_check.py").read_text()
    msgs = re.search(r"RMQ_FIRST_FAIL = \(\n((?:    \".*\",\n)+)\)", jc).group(1)
    for msg in re.findall(r"\"(.*)\"", msgs):
        assert "  '%s'\n" % msg in text, msg

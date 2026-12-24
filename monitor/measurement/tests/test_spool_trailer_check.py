"""bin/spool_trailer_check.py over fixture archive snippets of one host.

The site-side half of the spool headroom check: every message the node published ends with one
``%spool v=1`` line, listend appends the bodies verbatim to ``<archive_dir>/<host>/current`` (and
its digit-named segments), so the trailer marks where each message ended. The checker must FAIL
on a missing trailer, two trailers, a bad token, a repeated sample header, a gap across the
outage window and a warm-up that never ends, and PASS on a clean archive.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "spool_trailer_check.py"
HOST = "c460-220.example.org"
T0 = 1_766_484_000  # 2025-12-23T10:00:00Z
ISO = {T0 - 600: "2025-12-23T09:50:00Z", T0: "2025-12-23T10:00:00Z",
       T0 + 300: "2025-12-23T10:05:00Z", T0 + 1200: "2025-12-23T10:20:00Z"}

TOKENS = dict(v="1", left_s="172800", bind="records", unsent_records="10", cap_records="5760",
              spool_bytes="0", guard_bytes="2147483648", disk_avail_bytes="900000000000",
              rate_records_per_s="0.033333", rate_bytes_per_s="120", dropped="0", fallback="0")


def trailer(t, **over):
    tok = dict(TOKENS, **over)
    tok["t"] = "%.6f" % t
    order = ("v", "t", "left_s", "bind", "unsent_records", "cap_records", "spool_bytes",
             "guard_bytes", "disk_avail_bytes", "rate_records_per_s", "rate_bytes_per_s",
             "dropped", "fallback")
    return "%spool " + " ".join("%s=%s" % (k, tok[k]) for k in order if k in tok) + "\n"


def sample(ts, host=HOST):
    return "\n%f 4242 %s\ncpu 0 1 2 3\nmem 0 10 20\n" % (ts, host)


def body(times, t_send, schema=False, **over):
    """One published message: optional `$` schema, the samples, then one trailer."""
    head = "$hpcperfstats 3.1\n$hostname %s\n!cpu user,E idle,E\n" % HOST if schema else ""
    return head + "".join(sample(ts) for ts in times) + trailer(t_send, **over)


def clean_stream(period=30, start=T0 - 600, end=T0 + 1500):
    """Messages of 10 samples each, sent every 10 samples, one schema at the start; the window
    [T0, T0 + 1200] was an outage drained at T0 + 1200 (send-time trailers, warm-up first)."""
    times = list(range(start, end, period))
    out = [body(times[:1], start + 1, schema=True, bind="warmup")]
    rest = times[1:]
    for i in range(0, len(rest), 10):
        chunk = rest[i:i + 10]
        t_send = max(chunk[-1] + 1, T0 + 1200) if T0 <= chunk[0] <= T0 + 1200 else chunk[-1] + 1
        bind = "warmup" if t_send - start < 600 else "records"
        out.append(body(chunk, t_send, bind=bind))
    return out


def write_archive(tmp_path, messages, name=None):
    host_dir = tmp_path / "archive" / HOST
    host_dir.mkdir(parents=True, exist_ok=True)
    seg = host_dir / (name or str(T0 - 600))
    seg.write_text("".join(messages))
    cur = host_dir / "current"
    if cur.exists():
        cur.unlink()
    cur.hardlink_to(seg) if hasattr(cur, "hardlink_to") else seg.link_to(cur)
    return host_dir


def run(tmp_path, *extra, python=None):
    cmd = [python or sys.executable, str(SCRIPT), "--archive-dir", str(tmp_path / "archive"),
           "--host", HOST, "--start", ISO[T0 - 600], "--end", ISO[T0 + 1200],
           "--outage", ISO[T0], ISO[T0 + 300], "--sample-period", "30", *extra]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, timeout=60, check=False)
    return res, res.stdout.rstrip().splitlines()[-1]


def test_clean_archive_passes(tmp_path):
    write_archive(tmp_path, clean_stream())
    res, last = run(tmp_path)
    assert res.returncode == 0, res.stdout
    assert last.startswith("spool_trailer_check: PASS host=" + HOST), last
    assert "FAIL" not in res.stdout


def test_missing_trailer_at_the_end_of_a_file_fails(tmp_path):
    msgs = clean_stream(end=T0 + 1200)
    msgs[-1] = msgs[-1][:msgs[-1].index("%spool")]
    write_archive(tmp_path, msgs)
    res, last = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert last.startswith("spool_trailer_check: FAIL"), last
    assert "ends without a %spool line" in res.stdout, res.stdout


def test_missing_trailer_between_two_messages_fails(tmp_path):
    # Two merged bodies hold more samples than one message can carry (RING_BATCH_ENTRIES).
    msgs = clean_stream()
    msgs[3] = msgs[3][:msgs[3].index("%spool")]
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "20 sample headers before one %spool line" in res.stdout, res.stdout


def test_two_trailers_fail(tmp_path):
    msgs = clean_stream()
    msgs[4] += trailer(T0 + 1100)
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "%spool line with no sample before it" in res.stdout, res.stdout


@pytest.mark.parametrize("over, why", [
    (dict(bind="full"), "bind=full"),
    (dict(left_s="-5"), "left_s=-5"),
    (dict(fallback="2"), "fallback=2"),
    (dict(cap_records="0"), "cap_records=0"),
    (dict(v="2"), "v=2"),
    (dict(unsent_records="ten"), "unsent_records=ten"),
    (dict(dropped=None), "missing dropped"),
    (dict(extra="1"), "unknown extra"),
    (dict(bind="ram", fallback="0"), "bind=ram with fallback=0"),
])
def test_bad_token_fails(tmp_path, over, why):
    msgs = clean_stream()
    tok = {k: v for k, v in over.items() if v is not None and k != "extra"}
    line = trailer(T0 + 1200, **tok)
    if over.get("dropped", "") is None:
        line = line.replace(" dropped=0", "")
    if "extra" in over:
        line = line.replace("\n", " extra=1\n")
    msgs[5] = msgs[5][:msgs[5].index("%spool")] + line
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert why in res.stdout, res.stdout


def test_t_needs_six_decimals(tmp_path):
    msgs = clean_stream()
    msgs[5] = msgs[5].replace("t=%.6f" % (T0 + 1200), "t=%d" % (T0 + 1200))
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "t=%d" % (T0 + 1200) in res.stdout, res.stdout


def test_repeated_sample_header_fails(tmp_path):
    msgs = clean_stream()
    msgs.insert(6, body([T0 + 330], T0 + 1201))
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "repeated sample header" in res.stdout and "%f 4242" % (T0 + 330) in res.stdout


def test_gap_across_the_outage_fails(tmp_path):
    msgs = [m for m in clean_stream() if "\n%f 4242" % (T0 + 120) not in m]
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "gap of 330 s" in res.stdout, res.stdout


def test_gap_outside_the_outage_window_is_not_judged(tmp_path):
    msgs = [m for m in clean_stream() if "\n%f 4242" % (T0 + 840) not in m]
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 0, res.stdout


def test_warmup_only_after_the_schema_fails(tmp_path):
    msgs = clean_stream()
    msgs = [m.replace("bind=records", "bind=warmup") for m in msgs]
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "bind=warmup" in res.stdout and "after the nearest schema message" in res.stdout


def test_warmup_of_a_later_daemon_start_passes(tmp_path):
    # A restarted daemon drains its spool first and sends its `$` in the same send call: the
    # drained bodies arrive before the `$` with the same trailer t.
    msgs = clean_stream(end=T0 + 1200)
    restart = T0 + 1300
    msgs.append(body([T0 + 1210, T0 + 1240], restart, bind="warmup"))
    msgs.append(body([T0 + 1290], restart, schema=True, bind="warmup"))
    write_archive(tmp_path, msgs)
    res, _ = run(tmp_path)
    assert res.returncode == 0, res.stdout


def test_files_outside_the_window_are_not_read(tmp_path):
    host_dir = write_archive(tmp_path, clean_stream())
    (host_dir / str(T0 - 86400)).write_text("\n%f 4242 %s\ncpu 0\n" % (T0 - 86400, HOST))
    res, _ = run(tmp_path)
    assert res.returncode == 0, res.stdout


def test_no_archive_for_the_host_is_not_run(tmp_path):
    (tmp_path / "archive").mkdir()
    res, last = run(tmp_path)
    assert res.returncode == 2, res.stdout
    assert last.startswith("spool_trailer_check: NOT_RUN"), last


def test_no_sample_in_the_window_is_not_run(tmp_path):
    write_archive(tmp_path, clean_stream(start=T0 + 3600, end=T0 + 4800))
    res, last = run(tmp_path)
    assert res.returncode == 2, res.stdout
    assert "no sample header of " + HOST in last, last


def test_samples_without_any_trailer_fail(tmp_path):
    msgs = [m[:m.index("%spool")] for m in clean_stream()]
    write_archive(tmp_path, msgs)
    res, last = run(tmp_path)
    assert res.returncode == 1, res.stdout
    assert "trailers=0" in last, last


def test_runs_under_the_site_hosts_system_python_from_stdin(tmp_path):
    """The how-to pipes the script into python3 (``python3 - ARGS < script``); EL9 hosts and
    the pipeline image both run it with the stdlib only."""
    py = shutil.which("python3", path="/usr/bin:/bin") or sys.executable
    write_archive(tmp_path, clean_stream())
    cmd = [py, "-", "--archive-dir", str(tmp_path / "archive"), "--host", HOST,
           "--outage", ISO[T0], ISO[T0 + 300], "--sample-period", "30"]
    with open(str(SCRIPT)) as src:
        res = subprocess.run(cmd, stdin=src, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, timeout=60, check=False)
    assert res.returncode == 0, res.stdout
    assert res.stdout.rstrip().splitlines()[-1].startswith("spool_trailer_check: PASS")

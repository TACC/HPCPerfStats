#!/usr/bin/env python3
"""spool_trailer_check: one host's raw archive against the daemon's send-time %spool trailer.

Runs on the site host after a node visit (stdlib only; tested on Python 3.9), usually piped
into the pipeline container so the archive path comes from the INI:

    podman exec -i hpcperfstats_pipeline_1 python3 - --host <HOST> --outage <START> <END> \
        < monitor/measurement/bin/spool_trailer_check.py

listend appends each published body verbatim to ``<archive_dir>/<host>/current`` (digit-named
segments after a rotation; a body never straddles two files) and writes no separator of its own.
Every body the daemon publishes ends with exactly one ``%spool v=1 ...`` line, so that line is
the message boundary: the checker cuts the files at it. A body that lost its trailer therefore
merges with the next one and is seen only as more sample headers than one message carries
(``--max-samples``, RING_BATCH_ENTRIES in stats_buffer.c) or as file content after the last
trailer.

Checks over the messages with a sample or a trailer ``t`` in ``--start`` .. ``--end``:

- each message ends with one well-formed trailer: the 13 tokens of ``v=1`` once each, ``t`` with
  6 decimals, ``left_s`` >= 0, ``bind`` in records / guard / disk / ram / warmup,
  ``cap_records`` -1 or > 0, ``fallback`` 0 / 1 (``bind=ram`` exactly when ``fallback=1``, or
  ``warmup``), non-negative counts and rates, and at least one sample before it;
- ``bind=warmup`` only within ``--warmup-max-s`` of a schema (``$``) message's trailer ``t``
  (a daemon start or reload sends one, and a restarted daemon may drain its spool first in the
  same send call, so the schema can arrive after its warm-up bodies);
- no sample header line (time, job id, host: listend's duplicate-guard key) twice;
- with ``--outage START END``: no gap between sample times above ``--sample-period`` plus
  ``--gap-slack`` across the outage (a restart of the unit costs up to one period).

Exit 0 PASS, 1 FAIL, 2 NOT_RUN (no archive file or no sample of the host in the window); the
last line is the summary.
"""
import argparse
import calendar
import os
import re
import sys
import time

BINDS = ("records", "guard", "disk", "ram", "warmup")
TOKENS = ("v", "t", "left_s", "bind", "unsent_records", "cap_records", "spool_bytes",
          "guard_bytes", "disk_avail_bytes", "rate_records_per_s", "rate_bytes_per_s", "dropped",
          "fallback")
INT_RE = re.compile(r"^-?\d+$")
RATE_RE = re.compile(r"^\d+(\.\d+)?$")
T_RE = re.compile(r"^\d+\.\d{6}$")
HEADER_RE = re.compile(r"^(\d{9,}(?:\.\d+)?) (\S+) (\S+)$")
MAX_REPORT = 20


def parse_time(text):
    """Unix seconds of ``text``: an integer or ``YYYY-MM-DDTHH:MM:SSZ`` (UTC)."""
    if INT_RE.match(text):
        return int(text)
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def trailer_problems(line):
    """(tokens, problems) of one ``%spool`` line."""
    tok, problems = {}, []
    for field in line.split()[1:]:
        key, sep, value = field.partition("=")
        if not sep or key not in TOKENS:
            problems.append("unknown " + field)
        elif key in tok:
            problems.append("repeated " + key)
        else:
            tok[key] = value
    problems += ["missing " + k for k in TOKENS if k not in tok]
    checks = (
        ("v", lambda v: v == "1"),
        ("t", T_RE.match),
        ("left_s", lambda v: INT_RE.match(v) and int(v) >= 0),
        ("bind", lambda v: v in BINDS),
        ("unsent_records", lambda v: INT_RE.match(v) and int(v) >= 0),
        ("cap_records", lambda v: INT_RE.match(v) and (int(v) == -1 or int(v) > 0)),
        ("spool_bytes", lambda v: INT_RE.match(v) and int(v) >= 0),
        ("guard_bytes", lambda v: INT_RE.match(v) and int(v) > 0),
        ("disk_avail_bytes", lambda v: INT_RE.match(v) and int(v) >= -1),
        ("rate_records_per_s", RATE_RE.match),
        ("rate_bytes_per_s", RATE_RE.match),
        ("dropped", lambda v: INT_RE.match(v) and int(v) >= 0),
        ("fallback", lambda v: v in ("0", "1")),
    )
    for key, ok in checks:
        if key in tok and not ok(tok[key]):
            problems.append("bad %s=%s" % (key, tok[key]))
    bind, fallback = tok.get("bind"), tok.get("fallback")
    if (bind == "ram") != (fallback == "1") and bind != "warmup" and fallback in ("0", "1"):
        problems.append("bind=%s with fallback=%s" % (bind, fallback))
    return tok, problems


class Message:
    """Lines of one published body as the archive holds them."""

    def __init__(self, where):
        self.where = where
        self.headers = []
        self.schema = False
        self.trailer = None
        self.trailer_line = ""


def read_messages(files, host, max_bytes):
    """Messages of ``files`` in order; raises ValueError past ``max_bytes``."""
    out, total = [], 0
    for path in files:
        msg = Message(path)
        with open(path, "rb") as f:
            for n, raw in enumerate(f, 1):
                total += len(raw)
                if total > max_bytes:
                    raise ValueError("more than %d bytes to read" % max_bytes)
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if line.startswith("%spool "):
                    msg.trailer_line = line
                    msg.where = "%s:%d" % (path, n)
                    out.append(msg)
                    msg = Message(path)
                elif line.startswith("$"):
                    msg.schema = True
                else:
                    m = HEADER_RE.match(line)
                    if m and m.group(3) == host:
                        msg.headers.append((float(m.group(1)), line))
        if msg.headers or msg.schema:
            msg.where = "%s (end)" % path
            out.append(msg)
    return out, total


def archive_files(host_dir, start, end):
    """Digit-named segments (and ``current`` when it is no segment) that can hold samples of
    ``start`` .. ``end``: a segment is named by its first sample second."""
    try:
        names = os.listdir(host_dir)
    except OSError:
        return []
    segs = sorted((int(n), os.path.join(host_dir, n)) for n in names if n.isdigit())
    inodes = {os.stat(p).st_ino for _, p in segs}
    cur = os.path.join(host_dir, "current")
    if os.path.isfile(cur) and os.stat(cur).st_ino not in inodes:
        segs.append((int(os.stat(cur).st_mtime) + 1, cur))
    return [p for i, (ts, p) in enumerate(segs)
            if ts <= end and (i + 1 == len(segs) or segs[i + 1][0] > start)]


def check(messages, start, end, args):
    """(problems, counts) over the messages that touch ``start`` .. ``end``."""
    problems, anchors, trailers, warmups = [], [], 0, []
    seen, samples = {}, []
    for m in messages:
        tok, bad = trailer_problems(m.trailer_line) if m.trailer_line else ({}, [])
        m.trailer = tok
        t = float(tok["t"]) if "t" in tok and T_RE.match(tok["t"]) else None
        if m.schema and t is not None:
            anchors.append(t)
        in_window = any(start <= ts <= end for ts, _ in m.headers) or (
            t is not None and start <= t <= end)
        if not in_window:
            continue
        if not m.trailer_line:
            problems.append("%s: a body with %d sample header(s) ends without a %%spool line"
                            % (m.where, len(m.headers)))
        else:
            trailers += 1
            problems += ["%s: %s" % (m.where, b) for b in bad]
            if not m.headers and not m.schema:
                problems.append("%s: a %%spool line with no sample before it (two trailers in "
                                "one body)" % m.where)
            if tok.get("bind") == "warmup" and t is not None:
                warmups.append((t, m.where))
        if len(m.headers) > args.max_samples:
            problems.append("%s: %d sample headers before one %%spool line: a body without its "
                            "trailer" % (m.where, len(m.headers)))
        for ts, line in m.headers:
            if start <= ts <= end:
                samples.append(ts)
                if line in seen:
                    problems.append("repeated sample header %r (%s and %s)"
                                    % (line, seen[line], m.where))
                seen.setdefault(line, m.where)
    for t, where in warmups:
        near = min((abs(t - a) for a in anchors), default=None)
        if near is None or near > args.warmup_max_s:
            problems.append("%s: bind=warmup %s s after the nearest schema message (limit %d s)"
                            % (where, "no schema" if near is None else "%d" % near,
                               args.warmup_max_s))
    if args.outage:
        problems += gap_problems(messages, args)
    return problems, {"messages": sum(1 for m in messages if m.trailer_line),
                      "trailers": trailers, "samples": len(samples)}


def gap_problems(messages, args):
    """Gaps above sample period + slack between sample times across the outage window."""
    lo, hi = args.outage
    limit = args.sample_period + args.gap_slack
    times = sorted({ts for m in messages for ts, _ in m.headers
                    if lo - limit <= ts <= hi + limit})
    if not times:
        return ["no sample of the outage window %s .. %s" % (iso(lo), iso(hi))]
    edges = [(lo, times[0])] if times[0] > lo + limit else []
    edges += [(a, b) for a, b in zip(times, times[1:]) if b - a > limit]
    if times[-1] < hi - limit:
        edges.append((times[-1], hi))
    return ["gap of %d s between samples %s and %s across the outage (limit %d s)"
            % (b - a, iso(a), iso(b), limit) for a, b in edges]


def default_archive_dir():
    """The INI's archive_dir when run inside the pipeline image, else None."""
    try:
        from hpcperfstats.dbload.lib import conf_parser
    except ImportError:
        return None
    return conf_parser.get_archive_dir_path()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--host", required=True, help="the daemon's host token (uname -n)")
    p.add_argument("--archive-dir", help="default: the INI's archive_dir (pipeline image)")
    p.add_argument("--start", type=parse_time, help="UTC; default: outage start - 600 s")
    p.add_argument("--end", type=parse_time, help="UTC; default: outage end + 3600 s")
    p.add_argument("--outage", nargs=2, type=parse_time, metavar=("START", "END"))
    p.add_argument("--sample-period", type=float, default=30.0)
    p.add_argument("--gap-slack", type=float, help="default: one sample period")
    p.add_argument("--max-samples", type=int, default=10)
    p.add_argument("--warmup-max-s", type=int, default=1500)
    p.add_argument("--max-bytes", type=int, default=4 << 30)
    args = p.parse_args(argv)
    if args.gap_slack is None:
        args.gap_slack = args.sample_period
    if args.start is None or args.end is None:
        if not args.outage:
            p.error("give --start and --end, or --outage")
        args.start = args.outage[0] - 600 if args.start is None else args.start
        args.end = args.outage[1] + 3600 if args.end is None else args.end
    archive = args.archive_dir or default_archive_dir()
    if not archive:
        p.error("--archive-dir is needed outside the pipeline image")
    window = "%s..%s" % (iso(args.start), iso(args.end))
    files = archive_files(os.path.join(archive, args.host), args.start, args.end)
    if not files:
        print("spool_trailer_check: NOT_RUN host=%s window=%s: no archive file under %s"
              % (args.host, window, os.path.join(archive, args.host)))
        return 2
    try:
        messages, nbytes = read_messages(files, args.host, args.max_bytes)
    except ValueError as e:
        print("spool_trailer_check: NOT_RUN host=%s window=%s: %s" % (args.host, window, e))
        return 2
    problems, counts = check(messages, args.start, args.end, args)
    if not counts["samples"]:
        print("spool_trailer_check: NOT_RUN host=%s window=%s: no sample header of %s in the "
              "window (%d file(s))" % (args.host, window, args.host, len(files)))
        return 2
    for pr in problems[:MAX_REPORT]:
        print("FAIL spool_trailer_check %s" % pr)
    if len(problems) > MAX_REPORT:
        print("FAIL spool_trailer_check ... %d more" % (len(problems) - MAX_REPORT))
    print("spool_trailer_check: %s host=%s window=%s files=%d bytes=%d messages=%d trailers=%d "
          "samples=%d%s" % ("FAIL" if problems else "PASS", args.host, window, len(files), nbytes,
                            counts["messages"], counts["trailers"], counts["samples"],
                            " outage=%s..%s" % (iso(args.outage[0]), iso(args.outage[1]))
                            if args.outage else ""))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

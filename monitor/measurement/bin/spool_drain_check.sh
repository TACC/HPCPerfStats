#!/usr/bin/env bash
# Node check for spool-first sending: samples that could not be sent spill to the disk spool,
# and the restarted daemon drains the spool oldest segment first, with nothing lost.
#
#   measurement/bin/spool_drain_check.sh          (root, daemon installed, harness not running)
#
# Records the unit's state, then points the unit's conf (HPCS_DAEMON_CONF, default
# /etc/hpcperfstats/hpcperfstats.conf) at a closed local port (server 127.0.0.1, port
# HPCS_SPOOL_CLOSED_PORT, default 1, refused when /proc/net/tcp* shows a listener on it) and
# restarts the unit. It waits past the RAM window, (2 * ceil(send_freq / sample_freq) + 4) + 2
# samples of the conf's sample_freq plus HPCS_SPOOL_GRACE seconds (default 30, unit start-up),
# and needs a spool-*.sfs segment in the dump dir (HPCS_DUMP_DIR, default
# /var/lib/hpcperfstats/dump). A stop / start under the closed port then adds the second
# daemon's RAM ring as a newer segment. With the unit stopped the conf is restored, the unit
# started, and the dump dir polled every HPCS_SPOOL_POLL seconds (default 0.5) for
# HPCS_SPOOL_DRAIN_BOUND seconds (default 2 * send_freq + 60):
#   PASS when every segment is gone within the bound, every segment retired was the oldest one
#   left, a new segment sorts after the older ones, spool.cursor never moved back (the cursor
#   goes when the spool is empty), and the journal of the check window has no lost or dropped
#   sample (Cannot spool ... lost, spool: cannot ..., bad frame, retention limit, an hourly line
#   with spool_dropped or spool_bad above 0).
# Polling sees only what is on disk between polls: a drain inside one send call shows as one
# step; the dev-host RabbitMQ integration test checks the send order message by message.
# Spool report: when the installed daemon (HPCS_DAEMON_BIN, default /usr/sbin/hpcperfstatsd)
# holds spool_left_s= (the hourly status format), the check prints the site-side check block
# (measurement/bin/spool_trailer_check.py with the daemon's host token, the UTC outage window
# from the outage restart to the conf restore and the conf's cadence) for the operator to run
# on the site host, which proves every outage sample archived once. A DEBUG daemon prints its
# current %spool v=1 trailer in each status line (#acc_processed = ...): the trailers of the
# outage must show unsent_records growing and left_s falling or bind changing, and the first
# trailer after the drain (awaited HPCS_SPOOL_TRAILER_WAIT seconds, default send_freq + grace)
# must show unsent_records at most the pre-outage level or the RAM window, whichever is larger.
# A release daemon logs no trailer and an older daemon has no report: those items are NOT_RUN,
# named in the PASS line. With the report, each broker first-fail line of the check window
# (publishers blocked, a nacked publish, a confirm timeout) prints one NOTE line with its line
# count, highest count= and first timestamp; information only, the verdict does not change.
# The conf and the recorded unit state come back on every exit path (EXIT trap); the conf is
# never printed. Exit 0 PASS, 1 FAIL, 77 NOT_RUN (a prerequisite is missing; nothing was
# changed); the last line is the verdict. Restarting the unit restarts collection on the node;
# the restored daemon sends the backlog to the site broker.
# HPCS_PROC_NET overrides /proc/net for the tests.
set -u
CONF="${HPCS_DAEMON_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
DUMP="${HPCS_DUMP_DIR:-/var/lib/hpcperfstats/dump}"
PORT="${HPCS_SPOOL_CLOSED_PORT:-1}"
GRACE="${HPCS_SPOOL_GRACE:-30}"
POLL="${HPCS_SPOOL_POLL:-0.5}"
NET="${HPCS_PROC_NET:-/proc/net}"
BIN="${HPCS_DAEMON_BIN:-/usr/sbin/hpcperfstatsd}"
UNIT=hpcperfstats
TMP=""
UNIT_WAS=""
TOUCHED=0
CONF_DIRTY=0

verdict() { # verdict STATUS RC TEXT...: print the last line and exit
  echo "$1 spool_drain: ${*:3}"
  exit "$2"
}

# shellcheck disable=SC2317,SC2329  # invoked via trap
restore() {
  if test "${CONF_DIRTY}" = 1; then
    if cat "${TMP}/conf" >"${CONF}"; then
      CONF_DIRTY=0
    else
      echo "WARN: could not restore ${CONF}; the original is ${TMP}/conf"
    fi
  fi
  if test "${TOUCHED}" = 1; then
    if test "${UNIT_WAS}" = active; then
      if test "$(cat "${TMP}/running_conf" 2>/dev/null)" != site \
        || ! systemctl is-active -q "${UNIT}" >/dev/null 2>&1; then
        systemctl restart "${UNIT}"
      fi
    else
      systemctl stop "${UNIT}"
    fi
  fi
  test -z "${TMP}" || test "${CONF_DIRTY}" = 1 || rm -rf "${TMP}"
}

# conf_num KEY DEFAULT: the conf's numeric value of KEY (the daemon's default when unset).
conf_num() {
  awk -v k="$1" -v d="$2" '$1 == k && $2 ~ /^[0-9.]+$/ {v = $2} END {print (v == "" ? d : v)}' \
    "${CONF}"
}

segments() { find "${DUMP}" -maxdepth 1 -name 'spool-*.sfs' -printf '%f\n' 2>/dev/null | sort; }

# listening PORT: a TCP socket in LISTEN (0A) on PORT in /proc/net/tcp or tcp6.
listening() {
  awk -v p="$(printf '%04X' "$1")" 'FNR > 1 && $4 == "0A" && toupper($2) ~ (":" p "$")' \
    "${NET}/tcp" "${NET}/tcp6" 2>/dev/null | grep -q .
}

unit() { # unit ACTION: systemctl ACTION, FAIL on error
  systemctl "$1" "${UNIT}" || verdict FAIL 1 "systemctl $1 ${UNIT} failed"
}

# order_step PREV CUR: FAIL when CUR (sorted segment lists, one per line) retired a segment
# that was not the oldest one left, or added one that sorts before an older one.
order_step() {
  local r k a
  for r in $(comm -23 <(echo "$1") <(echo "$2")); do
    for k in $(comm -12 <(echo "$1") <(echo "$2")); do
      test "${k}" \> "${r}" || verdict FAIL 1 "${r} retired before older ${k}"
    done
  done
  for a in $(comm -13 <(echo "$1") <(echo "$2")); do
    test "${a}" \> "$(echo "$1" | tail -n 1)" || verdict FAIL 1 "new ${a} sorts before older ones"
  done
}

# cursor_step PREV CUR: FAIL when the cursor (file=<segment> offset=<n>) moved back.
cursor_step() {
  local pf po cf co
  read -r pf po <<<"$(echo "$1" | sed -n 's/^file=\([^ ]*\) offset=\([0-9]*\)$/\1 \2/p')"
  read -r cf co <<<"$(echo "$2" | sed -n 's/^file=\([^ ]*\) offset=\([0-9]*\)$/\1 \2/p')"
  test -n "${pf:-}" && test -n "${cf:-}" || return 0
  if test "${cf}" \< "${pf}" || { test "${cf}" = "${pf}" && test "${co}" -lt "${po}"; }; then
    verdict FAIL 1 "spool.cursor moved back from ${pf}@${po} to ${cf}@${co}"
  fi
}

# trailers FILE: "t left_s bind unsent_records" per distinct %spool v=1 trailer in FILE, by t.
trailers() {
  grep -oE '%spool v=1( [a-z_]+=[^ ]+)+' "$1" 2>/dev/null | awk '{
    delete v
    for (i = 2; i <= NF; i++) { split($i, kv, "="); v[kv[1]] = kv[2] }
    print v["t"], v["left_s"], v["bind"], v["unsent_records"] }' | sort -n -u -k1,1
}

utc() { date -u -d "@$1" +%FT%TZ; }

# site_check: the block the operator runs on the site host after the visit (paste-safe).
site_check() {
  local w
  w="$(awk -v s="${SLOW}" -v f="${SEND}" 'BEGIN {m = s > 2 * f ? s : 2 * f
    printf "%d", 2 * m + f}')"
  echo "== site trailer check (site host, checkout root, after the visit):"
  echo "podman exec -i hpcperfstats_pipeline_1 python3 - \\"
  echo "  --host $(uname -n) \\"
  echo "  --start $(utc "$((T0 - 600))") --end $(utc "$(awk -v d="${DRAIN_END}" \
    -v s="${SEND}" 'BEGIN {printf "%d", d + 2 * s + 60}')") \\"
  echo "  --outage $(utc "${T0}") $(utc "${start%.*}") \\"
  echo "  --sample-period ${SF} --warmup-max-s ${w} \\"
  echo "  < monitor/measurement/bin/spool_trailer_check.py"
  echo "== end site trailer check"
}

# Release first-fail lines of src/stats_buffer_rmq.c (same list as scripts/lib/journal_check.py
# RMQ_FIRST_FAIL); rmq_note_send_failure appends (count=N).
RMQ_FIRST_FAIL=(
  'RMQ broker blocks publishers (connection.blocked); sends skipped'
  'RMQ broker nacked a publish; resending unacked messages'
  'RMQ confirm timeout; reconnecting and resending unacked messages'
)

# rmq_notes FILE: one NOTE per RMQ_FIRST_FAIL message in the short-iso journal FILE with its line
# count, highest count= and first timestamp; information only, the verdict does not change.
rmq_notes() {
  local m
  for m in "${RMQ_FIRST_FAIL[@]}"; do
    awk -v m="${m}" 'index($0, m) {
        n++
        if (n == 1) t = $1
        if (match($0, /\(count=[0-9]+\)/)) {
          c = substr($0, RSTART + 7, RLENGTH - 8) + 0
          if (c > max) max = c
        }
      }
      END {
        if (n) printf "NOTE spool_drain rmq first-fail (information only): %s: %d line(s), " \
          "count up to %d, first at %s\n", m, n, max, t
      }' "$1"
  done
}

# spool_report FILE: judge the DEBUG trailers in the journal FILE (header); sets SPOOL to the
# clause of the PASS line, or ends with the FAIL verdict.
spool_report() {
  local rows o n l0 b0 u0 l1 b1 u1 pre post bound
  if test "${REPORT}" != 1; then
    SPOOL="spool report NOT_RUN (the installed daemon has no spool_left_s=: older build)"
    return 0
  fi
  if ! grep -q '#acc_processed = ' "$1"; then
    SPOOL="spool report NOT_RUN (no DEBUG status line: a release build logs no trailer)"
    return 0
  fi
  rows="$(trailers "$1")"
  test -n "${rows}" \
    || verdict FAIL 1 "spool report: no %spool v=1 trailer in the DEBUG status lines"
  o="$(awk -v a="${T0}" -v b="${start}" '$1 >= a && $1 <= b' <<<"${rows}")"
  n="$(grep -c . <<<"${o}")"
  test "${n}" -ge 2 \
    || verdict FAIL 1 "spool report: ${n} DEBUG trailer(s) during the outage, need 2"
  read -r _ l0 b0 u0 <<<"$(head -n 1 <<<"${o}")"
  read -r _ l1 b1 u1 <<<"$(tail -n 1 <<<"${o}")"
  test "${u1}" -gt "${u0}" 2>/dev/null \
    || verdict FAIL 1 "spool report: unsent_records did not grow over the outage (${u0}->${u1})"
  test "${l1}" -lt "${l0}" 2>/dev/null || test "${b1}" != "${b0}" \
    || verdict FAIL 1 "spool report: left_s did not fall (${l0}->${l1}) and bind stayed" \
      "${b0} over the outage"
  pre="$(awk -v a="${T0}" '$1 < a {u = $4} END {print u}' <<<"${rows}")"
  bound="${WINDOW}"
  test -n "${pre}" && test "${pre}" -gt "${bound}" && bound="${pre}"
  post="$(awk -v d="${DRAIN_END}" '$1 > d {print $4; exit}' <<<"${rows}")"
  test -n "${post}" \
    || verdict FAIL 1 "spool report: no DEBUG trailer within ${TWAIT} s after the drain"
  test "${post}" -le "${bound}" 2>/dev/null \
    || verdict FAIL 1 "spool report: unsent_records=${post} after the drain, pre-outage" \
      "${pre:-unknown} (bound ${bound})"
  SPOOL="spool report: outage unsent_records ${u0}->${u1}, left_s ${l0}->${l1}, bind"
  SPOOL="${SPOOL} ${b0}->${b1}; after the drain unsent_records ${post} (bound ${bound})"
}

test -d "${DUMP}" || verdict NOT_RUN 77 "no dump directory ${DUMP}"
test -r "${CONF}" || verdict NOT_RUN 77 "cannot read ${CONF}"
pgrep -f '[o]verhead_profile.py' >/dev/null && verdict NOT_RUN 77 "the overhead harness is running"
listening "${PORT}" && verdict NOT_RUN 77 "port ${PORT} has a listener; set HPCS_SPOOL_CLOSED_PORT"
n0="$(segments | grep -c .)"
test "${n0}" = 0 || verdict NOT_RUN 77 "${n0} spool segment(s) already in ${DUMP}; let them drain"

SF="$(conf_num sample_freq 30)"
SEND="$(conf_num send_freq 300)"
SLOW="$(conf_num sample_freq_slow 600)"
TWAIT="${HPCS_SPOOL_TRAILER_WAIT:-$(awk -v s="${SEND}" -v g="${GRACE}" \
  'BEGIN {printf "%d", s + g}')}"
REPORT=0
grep -q -a -F 'spool_left_s=' "${BIN}" 2>/dev/null && REPORT=1
read -r WINDOW WAIT BOUND <<<"$(awk -v sf="${SF}" -v s="${SEND}" -v g="${GRACE}" \
  -v b="${HPCS_SPOOL_DRAIN_BOUND:-}" 'BEGIN {
    sf = sf < 0.1 ? 0.1 : sf; s = s < 0.1 ? 0.1 : s
    r = s / sf; c = int(r); if (c < r) c++
    w = 2 * c + 4
    printf "%d %.1f %d\n", w, (w + 2) * sf + g, (b == "" ? 2 * s + 60 : b) }')"
echo "host $(hostname -s) $(date -u +%FT%TZ) dump=${DUMP}"
echo "sample_freq=${SF} send_freq=${SEND}: RAM window ${WINDOW} samples, wait ${WAIT} s," \
  "drain bound ${BOUND} s"
echo "spool report: $(test "${REPORT}" = 1 && echo yes || echo no) (spool_left_s= in ${BIN})"

TMP="$(umask 077 && mktemp -d)" || verdict NOT_RUN 77 "mktemp failed"
cp -p "${CONF}" "${TMP}/conf" || verdict NOT_RUN 77 "cannot copy ${CONF}"
UNIT_WAS="$(systemctl is-active "${UNIT}" 2>/dev/null)"
echo "unit was ${UNIT_WAS:-unknown}"
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

T0="$(date +%s)"
CONF_DIRTY=1
TOUCHED=1
{
  grep -vE '^[[:space:]]*(server|port)[[:space:]]' "${TMP}/conf"
  printf 'server 127.0.0.1\nport %s\n' "${PORT}"
} >"${CONF}" || verdict FAIL 1 "cannot write ${CONF}"
echo outage >"${TMP}/running_conf"
echo "outage conf: server 127.0.0.1 port ${PORT} (closed)"
unit restart
sleep "${WAIT}"
s1="$(segments)"
test -n "${s1}" || verdict FAIL 1 "no spool segment after ${WAIT} s past the RAM window"
echo "after the RAM window: $(echo "${s1}" | grep -c .) segment(s): $(echo "${s1}" | tr '\n' ' ')"

unit stop
unit start
sleep "$(awk -v sf="${SF}" -v g="${GRACE}" 'BEGIN {printf "%.1f", 2 * sf + g}')"
unit stop
s2="$(segments)"
order_step "${s1}" "${s2}"
nseg="$(echo "${s2}" | grep -c .)"
test "${nseg}" -ge 2 || verdict FAIL 1 "the second outage daemon spooled no new segment at stop"
echo "after the second outage daemon: ${nseg} segment(s): $(echo "${s2}" | tr '\n' ' ')"

cat "${TMP}/conf" >"${CONF}" || verdict FAIL 1 "cannot restore ${CONF}"
CONF_DIRTY=0
echo site >"${TMP}/running_conf"
echo "conf restored"
start="$(date +%s.%N)"
unit start
prev="${s2}"
pcur=""
steps=0
moves=0
while :; do
  cur="$(segments)"
  cursor="$(cat "${DUMP}/spool.cursor" 2>/dev/null)"
  now="$(date +%s.%N)"
  el="$(awk -v a="${start}" -v b="${now}" 'BEGIN {printf "%.1f", b - a}')"
  if test "${cur}" != "${prev}"; then
    order_step "${prev}" "${cur}"
    steps=$((steps + 1))
    echo "+${el}s segments: $(echo "${cur}" | tr '\n' ' ')"
  fi
  if test -n "${cursor}" && test "${cursor}" != "${pcur}"; then
    cursor_step "${pcur}" "${cursor}"
    moves=$((moves + 1))
    echo "+${el}s cursor: ${cursor}"
    pcur="${cursor}"
  fi
  prev="${cur}"
  test -n "${cur}" || break
  awk -v e="${el}" -v b="${BOUND}" 'BEGIN {exit !(e >= b)}' \
    && verdict FAIL 1 "$(echo "${cur}" | grep -c .) segment(s) left ${BOUND} s after the restore"
  sleep "${POLL}"
done
DRAIN_END="${now}"

test "${REPORT}" = 1 && site_check
# The pre-outage daemon's last trailer is at most one send interval before the restart.
since="$(awk -v t="${T0}" -v s="${SEND}" -v g="${GRACE}" 'BEGIN {printf "%d", t - s - g - 5}')"
tj="${TMP}/trailer_journal"
journalctl -u "${UNIT}" --since "@${since}" -o cat --no-pager >"${tj}" 2>/dev/null
if test "${REPORT}" = 1 && grep -q '#acc_processed = ' "${tj}"; then
  until trailers "${tj}" | awk -v d="${DRAIN_END}" '$1 > d {f = 1} END {exit !f}'; do
    awk -v a="${DRAIN_END}" -v b="$(date +%s.%N)" -v w="${TWAIT}" 'BEGIN {exit !(b - a >= w)}' \
      && break
    sleep "${POLL}"
    journalctl -u "${UNIT}" --since "@${since}" -o cat --no-pager >"${tj}" 2>/dev/null
  done
fi

journalctl -u "${UNIT}" --since "@${T0}" -o cat --no-pager >"${TMP}/journal" 2>/dev/null
grep -c 'Spooled [0-9]* unsent sample' "${TMP}/journal" | sed 's/^/journal shutdown spools: /'
if test "${REPORT}" = 1; then
  journalctl -u "${UNIT}" --since "@${T0}" -o short-iso --no-pager >"${TMP}/journal_ts" \
    2>/dev/null
  rmq_notes "${TMP}/journal_ts"
fi
LOSS='Cannot spool|they are lost|spool: cannot|bad frame|malformed record|retention limit'
LOSS="${LOSS}|Cannot open the spool|Spool close failed|spool_(dropped|bad)=[1-9]"
bad="$(grep -E "${LOSS}" "${TMP}/journal" | head -n 1 | cut -c1-200)"
test -z "${bad}" || verdict FAIL 1 "journal: ${bad}"
spool_report "${tj}"
verdict PASS 0 "segments=${nseg} drained in ${el} s (bound ${BOUND} s), ${steps} step(s)," \
  "${moves} cursor change(s), no lost sample in the journal; ${SPOOL}"

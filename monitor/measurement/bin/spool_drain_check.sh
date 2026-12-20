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

test -d "${DUMP}" || verdict NOT_RUN 77 "no dump directory ${DUMP}"
test -r "${CONF}" || verdict NOT_RUN 77 "cannot read ${CONF}"
pgrep -f '[o]verhead_profile.py' >/dev/null && verdict NOT_RUN 77 "the overhead harness is running"
listening "${PORT}" && verdict NOT_RUN 77 "port ${PORT} has a listener; set HPCS_SPOOL_CLOSED_PORT"
n0="$(segments | grep -c .)"
test "${n0}" = 0 || verdict NOT_RUN 77 "${n0} spool segment(s) already in ${DUMP}; let them drain"

SF="$(conf_num sample_freq 30)"
SEND="$(conf_num send_freq 300)"
read -r WINDOW WAIT BOUND <<<"$(awk -v sf="${SF}" -v s="${SEND}" -v g="${GRACE}" \
  -v b="${HPCS_SPOOL_DRAIN_BOUND:-}" 'BEGIN {
    sf = sf < 0.1 ? 0.1 : sf; s = s < 0.1 ? 0.1 : s
    r = s / sf; c = int(r); if (c < r) c++
    w = 2 * c + 4
    printf "%d %.1f %d\n", w, (w + 2) * sf + g, (b == "" ? 2 * s + 60 : b) }')"
echo "host $(hostname -s) $(date -u +%FT%TZ) dump=${DUMP}"
echo "sample_freq=${SF} send_freq=${SEND}: RAM window ${WINDOW} samples, wait ${WAIT} s," \
  "drain bound ${BOUND} s"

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

journalctl -u "${UNIT}" --since "@${T0}" -o cat --no-pager >"${TMP}/journal" 2>/dev/null
grep -c 'Spooled [0-9]* unsent sample' "${TMP}/journal" | sed 's/^/journal shutdown spools: /'
LOSS='Cannot spool|they are lost|spool: cannot|bad frame|malformed record|retention limit'
LOSS="${LOSS}|Cannot open the spool|Spool close failed|spool_(dropped|bad)=[1-9]"
bad="$(grep -E "${LOSS}" "${TMP}/journal" | head -n 1 | cut -c1-200)"
test -z "${bad}" || verdict FAIL 1 "journal: ${bad}"
verdict PASS 0 "segments=${nseg} drained in ${el} s (bound ${BOUND} s), ${steps} step(s)," \
  "${moves} cursor change(s), no lost sample in the journal"

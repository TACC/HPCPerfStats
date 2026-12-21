# shellcheck shell=bash
# Helpers shared by the node checks that rpm_debug_shm_verify.sh runs through run_extra_check
# (scripts/mux_timer_check.sh, scripts/pmu_contention_check.sh): the daemon's pid and journal,
# the other perf_event holders, conf values, sample waits and the debug shm FLOP-total cells.
# Sourced, never run. Every wait is bounded. Test overrides: NC_UNIT (default hpcperfstats),
# NC_PROC (/proc), NC_SHM (/dev/shm/hpcperfstatsd-debug, or HPCPERFSTATS_DEBUG_SHM_DIR),
# NC_CPUINFO (/proc/cpuinfo); the scripts add NC_INTERRUPTS (/proc/interrupts, mux_timer) and
# NC_PMU_DEVICES (/sys/bus/event_source/devices, rpm_debug_shm_verify.sh).
NC_UNIT="${NC_UNIT:-hpcperfstats}"
NC_PROC="${NC_PROC:-/proc}"
NC_SHM="${NC_SHM:-${HPCPERFSTATS_DEBUG_SHM_DIR:-/dev/shm/hpcperfstatsd-debug}}"

# nc_daemon_pid: the unit's main pid (systemd), nothing and status 1 when it is not running.
nc_daemon_pid() {
  local pid
  pid="$(timeout 30 systemctl show -p MainPID --value "${NC_UNIT}" 2>/dev/null)"
  case "${pid}" in '' | 0 | *[!0-9]*) return 1 ;; esac
  printf '%s\n' "${pid}"
}

# nc_perf_holders PID...: "comm(pid)" of every process other than PID... and this shell holding
# perf_event fds that `bpftool perf list` does not name as eBPF attachments (those hold no
# counter), space separated.
nc_perf_holders() {
  local p pid n b skip=" $* $$ ${BASHPID:-$$} " bpf out=""
  bpf="$(timeout 30 bpftool perf list 2>/dev/null | awk '$1 == "pid" { print $2 }')"
  for p in "${NC_PROC}"/[0-9]*; do
    pid="${p##*/}"
    case "${skip}" in *" ${pid} "*) continue ;; esac
    n="$(find "${p}/fd" -maxdepth 1 -lname 'anon_inode:\[perf_event\]' 2>/dev/null | wc -l)"
    b="$(grep -cx "${pid}" <<<"${bpf}")"
    test $((n - b)) -gt 0 || continue
    out="${out:+${out} }$(cat "${p}/comm" 2>/dev/null || echo '?')(${pid})"
  done
  printf '%s\n' "${out}"
}

# nc_journal_run FILE: the journal of the unit's current run (its InvocationID; the unit's
# journal since the active-enter time without one) into FILE.
nc_journal_run() {
  local id
  id="$(timeout 30 systemctl show -p InvocationID --value "${NC_UNIT}" 2>/dev/null)"
  if test -n "${id}"; then
    timeout 120 journalctl -o cat --no-pager "_SYSTEMD_INVOCATION_ID=${id}" >"$1" 2>/dev/null
  else
    timeout 120 journalctl -o cat --no-pager -u "${NC_UNIT}" -b >"$1" 2>/dev/null
  fi
}

# nc_journal_since EPOCH FILE: the unit's journal since EPOCH into FILE.
nc_journal_since() {
  timeout 120 journalctl -o cat --no-pager -u "${NC_UNIT}" --since "@$1" >"$2" 2>/dev/null
}

# nc_conf_value KEY CONF DEFAULT: the last value of KEY in CONF, else DEFAULT (an unreadable CONF
# too: posix-mode bash, EL8 /bin/sh, carries errexit into command substitutions).
nc_conf_value() {
  local v
  v="$(awk -v k="$1" '{ sub(/#.*/, "") } $1 == k && NF >= 2 { v = $2 } END { print v }' "$2" \
    2>/dev/null)" || v=""
  printf '%s\n' "${v:-$3}"
}

# nc_mirrors: the fast / full mirrors that exist, one per line. A start unlinks both and its first
# collect writes full alone; gawk stops at a missing input file.
nc_mirrors() {
  local f
  for f in "${NC_SHM}/fast" "${NC_SHM}/full"; do test ! -e "${f}" || printf '%s\n' "${f}"; done
}

# nc_sample_ts: header timestamp of the newer of the fast / full mirrors as written ("%f", so a
# new sample always changes it; empty when unreadable).
nc_sample_ts() {
  local -a m
  mapfile -t m < <(nc_mirrors)
  test "${#m[@]}" -gt 0 || return 0
  awk 'FNR == 1 { h = 0 }
       !h && NF { if ($1 + 0 > t) { t = $1 + 0; s = $1 } h = 1 } END { print s }' "${m[@]}" \
    2>/dev/null
}

# nc_mirror_ts NAME: header timestamp of the NAME mirror, 0 when it is missing.
nc_mirror_ts() {
  awk 'NF { print $1; exit }' "${NC_SHM}/$1" 2>/dev/null | grep . || echo 0
}

# nc_mark: "<full ts> <fast ts>" right after systemctl start / restart returned. The previous
# daemon has exited by then, but its mirrors stay until the new daemon's startup unlinks them
# (Type=simple: after systemctl returned), so a later header is the new daemon's.
nc_mark() { printf '%s %s\n' "$(nc_mirror_ts full)" "$(nc_mirror_ts fast)"; }

# nc_mirror_fresh NAME [MARK]: status 0 when the NAME mirror (full | fast) has metric rows and,
# with MARK (nc_mark), a header later than MARK's for NAME.
nc_mirror_fresh() {
  local full fast
  grep -qE '^[a-z][a-z0-9_]* ' "${NC_SHM}/$1" 2>/dev/null || return 1
  test -n "${2:-}" || return 0
  read -r full fast <<<"$2"
  test "$1" = full || full="${fast}"
  awk -v t="$(nc_mirror_ts "$1")" -v m="${full}" 'BEGIN { exit !(t + 0 > m + 0) }'
}

# nc_wait_collects N BOUND: waits for N new samples, at most BOUND seconds; status 1 on timeout.
nc_wait_collects() {
  local want="$1" deadline=$(($(date +%s) + $2)) last cur seen=0
  last="$(nc_sample_ts)"
  while test "${seen}" -lt "${want}"; do
    test "$(date +%s)" -lt "${deadline}" || return 1
    sleep 1
    cur="$(nc_sample_ts)"
    if test -n "${cur}" && test "${cur}" != "${last}"; then
      seen=$((seen + 1))
      last="${cur}"
    fi
  done
}

# nc_wait_payload BOUND MARK: waits up to BOUND seconds for the restarted daemon's full mirror
# (nc_mirror_fresh against MARK; the first tick after a start writes full); status 1 on timeout.
nc_wait_payload() {
  local deadline=$(($(date +%s) + $1))
  until nc_mirror_fresh full "$2"; do
    test "$(date +%s)" -lt "${deadline}" || return 1
    sleep 1
  done
}

# nc_banner_mode: effective mode of the schema's $cpu_counter_mode banner (empty without one).
nc_banner_mode() {
  awk '$1 == "$cpu_counter_mode" { print $2; exit }' "${NC_SHM}/schema" 2>/dev/null
}

# nc_flop_cells KEY: "<cpu> <value>" of host_cpu_hw KEY in the newer of the fast / full mirrors
# (fast rows skip the R=S keys of the schema).
nc_flop_cells() {
  local m
  local -a f
  mapfile -t f < <(nc_mirrors)
  test "${#f[@]}" -gt 0 || return 0
  m="$(awk 'FNR == 1 { h = 0 } !h && NF { print $1, FILENAME; h = 1 }' "${f[@]}" 2>/dev/null |
    sort -g | tail -n 1 | cut -d' ' -f2)"
  test -n "${m}" || return 0
  awk -v key="$1" '
    FNR == NR { if ($1 == "!host_cpu_hw") for (i = 2; i <= NF; i++) {
                  split($i, a, ","); full++; col_full[a[1]] = full
                  if ($i !~ /,R=S/) { fast++; col_fast[a[1]] = fast } }
                next }
    $1 == "host_cpu_hw" { c = ($3 == "@fast") ? col_fast[key] : col_full[key]
                          off = ($3 ~ /^@/) ? 3 : 2
                          if (c) print $2, $(off + c) }
  ' "${NC_SHM}/schema" "${m}"
}

# nc_begin_budget FILE: "<free> <own>" general counters for an induced holder, from the daemon's
# last core begin line in the journal FILE. x86: free = counters less the NMI watchdog slot on AMD
# (x86_core_perf budget), own = slots needed when they fit, else all free; Grace: free = counters,
# own = general events when they fit, else all free.
nc_begin_budget() {
  local amd=0
  grep -q '^vendor_id.*AuthenticAMD' "${NC_CPUINFO:-/proc/cpuinfo}" 2>/dev/null && amd=1
  awk -v amd="${amd}" '
    function num(word,   r) {
      if (!match($0, "[0-9]+ " word)) return -1
      r = substr($0, RSTART, RLENGTH); sub(/ .*/, "", r); return r + 0 }
    /(x86|arm)_core_perf: cpu_counter_mode=/ && match($0, /: (fits|opened|rotated)/) {
      v = substr($0, RSTART + 2, RLENGTH - 2); c = num("counters")
      wd = "0"
      if (match($0, /nmi_watchdog=[^:]*/)) wd = substr($0, RSTART + 13, RLENGTH - 13)
      need = (/x86_core_perf/) ? num("general slots needed") : num("general events")
      free = c - ((/x86_core_perf/ && amd && wd != "0") ? 1 : 0)
      own = (v == "fits") ? need : free }
    END { if (free > 0) print free, (own < free ? own : free) }
  ' "$1"
}

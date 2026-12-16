%global srcname hpcperfstats
%if 0%{?hpc_debug_build}
# Debug/profiling build: keep full symbols and emit debuginfo packages.
%global _debugsource_packages 1
%else
# Release RPM only: disable automatic debuginfo/debugsource subpackages.
# The static-bundle release path strips the daemon, which can leave debugsource empty.
%global debug_package %{nil}
%global _debugsource_packages 0
%endif
# Tarball / unpacked dir prefix: %%{srcname}-%%{version} (matches configure.ac AC_INIT / make dist).
# Output RPM/SRPM names use %%{name} = hpcperfstatsd.
Summary: Job-level Monitoring Client
Name: hpcperfstatsd
Version: 3.1
# Committed Release is the fleet release (agent-owned; bumped only for a user-approved
# production release, with a %%changelog entry). One-off builds: --define "hpc_release N"
# (prepare / rpm_debug_shm_verify.sh pass HPCS_RELEASE through); never edit this line on a node.
Release: %{?hpc_release}%{!?hpc_release:5}%{?dist}
License: GPL
Vendor: Texas Advanced Computing Center
Group: System Environment/Base
Packager: TACC - sharrell@tacc.utexas.edu
Source: %{srcname}-%{version}.tar.gz
#
# Local rpmbuild: scripts/prepare_rpmbuild_dirs.sh removes ./rpmbuild, recreates it, builds
# pinned static deps once into ./embedded-static-prefix/, runs make dist with
# HPC_BUNDLE_EMBED_PREFIX=1 so the tarball includes that tree, and copies the tarball to
# SOURCES. %%build only links hpcperfstatsd against embedded-static-prefix (SKIP_DEPS=1).
# The script prints the rpmbuild -ba command to run next.

# Static third-party archives (libev, rabbitmq-c) ship inside the source
# tarball from prepare; %%build does not recompile them. build_static_bundle.sh still runs
# host probes and configures with --enable-all-static for the daemon link only.

BuildRequires: gcc
BuildRequires: make
BuildRequires: pkgconfig
BuildRequires: systemd-rpm-macros
BuildRequires: gzip
BuildRequires: tar
# configure auto-detects AMD and Intel data center GPUs via lspci during %%build.
BuildRequires: pciutils
# InfiniBand (libibmad + headers): omit on hosts where IB support is unwanted.
# Omni-Path STL MAD (--enable-opa): optional; requires Cornelis/Intel IFS liboib_utils.
# host_opa sysfs collection is always built (hfi1_*); MAD is additive when IFS is present.
# host_opa also dlopen()s rdma-core libibumad.so.3 at runtime for ports whose sysfs data
# counters fail (Cornelis CN5000); no Requires: nodes without it keep the sysfs sources.
# Intel PVC / XPU Manager (--enable-intel-gpu): vendored third_party/intel-xpum headers; runtime dlopen libxpum.
# Shared-node multi-jid (--enable-shared-node-multi-jid): fleet opt-in only; default RPM builds
# without the flag (file jobid / stats_jobid). Shared fleets must deploy listend first.
# BuildRequires: libibmad-devel
# BuildRequires: (site-specific) cornelis-opa / opa-liboib_utils devel for --enable-opa
# RuntimeRequires (PVC nodes): xpumanager providing libxpum.so — not a BuildRequires (dlopen).
BuildRequires: rdma-core-devel

# No DCGM / NVML build dependency on any arch: libdcgm and libnvidia-ml are dlopen()ed at
# runtime against vendored headers (third_party/nvidia-dcgm, third_party/nvidia-nvml), so the
# RPM has no automatic Requires on them and runs on Grace-only nodes without DCGM.

%{?systemd_requires}

%description
This package provides the hpcperfstatsd daemon, along with a systemd unit for
control. The daemon publishes job-level host statistics (CPU, memory, optional
InfiniBand, Omni-Path/Cornelis HFI via host_opa, Lustre, BeeGFS client (beegfs_client), NVIDIA DCGM GPU, AMD
GPU, etc.).

The binary is linked with pre-built static libev and rabbitmq-c archives that
are included in the source tarball from prepare_rpmbuild_dirs.sh, so the RPM does not depend on those distro packages at
runtime. Shared-only stacks (DCGM, optional IB, etc.) remain dynamic per
configure flags.

Optional features and branch highlights: CPU counters by direct perf_event on every
arch (x86: core, IMC/HBM/DF uncore and RAPL power counters with powercap fallback;
aarch64 arm backend: /proc/stat, cpufreq, core and Grace SCF counters), per-socket hwmon power
(host_power_socket), NVIDIA GPUs through NVML+GPM with a DCGM fallback (both loaded at
runtime), stats buffer/file handling, and RabbitMQ robustness.

%prep
%setup -q -n %{srcname}-%{version}

%build
cd "%{_builddir}/%{srcname}-%{version}"
export PREFIX="%{_builddir}/%{srcname}-%{version}/embedded-static-prefix"
if test ! -d "${PREFIX}/include" || ! { test -d "${PREFIX}/lib" || test -d "${PREFIX}/lib64"; }; then
  echo "ERROR: embedded-static-prefix/ missing from source tarball; rebuild with scripts/prepare_rpmbuild_dirs.sh" >&2
  exit 1
fi
export SKIP_DEPS=1
export JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"
%if 0%{?hpc_debug_build}
export HPC_BUNDLE_RELEASE_BUILD=0
export HPC_BUNDLE_ENABLE_DEBUG=1
export CFLAGS="%{optflags} -g3 -ggdb3 -fno-omit-frame-pointer -fno-inline"
export LDFLAGS="${LDFLAGS:-} -Wl,--build-id=sha1"
%else
export HPC_BUNDLE_RELEASE_BUILD=1
%endif
# Third-party .a archives come from the tarball; only hpcperfstatsd is compiled here.
./scripts/build_static_bundle.sh
sed -i 's/CONFIGFILE/\%{_sysconfdir}\/hpcperfstats\/hpcperfstats.conf/' src/hpcperfstats.service
%ifarch aarch64
# Grace packages run cpu_counter_mode full (cycles and instructions always on, the other seven
# core events self-rotated in 2 groups, never gated); src/hpcperfstats.conf is one file for both
# arches (auto). Before the site overlay, so a site conf line still wins.
sed -i 's/^cpu_counter_mode .*/cpu_counter_mode full/' src/hpcperfstats.conf
%endif
# Site broker/credential overrides (untracked site/hpcperfstats.site.conf, embedded by dist-hook
# when present) over the repo default; no site file leaves the default unchanged.
./scripts/site_conf.sh overlay src/hpcperfstats.conf site/hpcperfstats.site.conf src/hpcperfstats.conf
%if 0%{?hpc_debug_build}
# Debug /dev/shm verify: fast tier every 30s, full tier every 60s (see rpm_debug_shm_verify.sh FULL).
sed -i 's/^sample_freq .*/sample_freq 30/' src/hpcperfstats.conf
sed -i 's/^sample_freq_slow .*/sample_freq_slow 60/' src/hpcperfstats.conf
%endif

%install
cd "%{_builddir}/%{srcname}-%{version}"
mkdir -p %{buildroot}%{_sbindir}/
mkdir -p %{buildroot}%{_sysconfdir}/hpcperfstats/
mkdir -p %{buildroot}%{_sysconfdir}/sysconfig/
mkdir -p %{buildroot}%{_unitdir}/
mkdir -p %{buildroot}%{_libexecdir}/hpcperfstats/stubs/
mkdir -p %{buildroot}%{_localstatedir}/lib/hpcperfstats/dump
chmod 0700 %{buildroot}%{_localstatedir}/lib/hpcperfstats/dump
install -m 0755 .build-static/src/hpcperfstatsd %{buildroot}%{_sbindir}/hpcperfstatsd
install -m 0600 src/hpcperfstats.conf %{buildroot}%{_sysconfdir}/hpcperfstats/hpcperfstats.conf
install -m 0644 src/hpcperfstatsd.sysconfig %{buildroot}%{_sysconfdir}/sysconfig/hpcperfstatsd
install -m 0644 src/hpcperfstats.service %{buildroot}%{_unitdir}/hpcperfstats.service
install -m 0755 scripts/stubs/lshw %{buildroot}%{_libexecdir}/hpcperfstats/stubs/lshw
# Every build: stash capabilities outside %%{buildroot} (payload unchanged) for the overhead
# profile's provenance (prepare_rpmbuild_dirs.sh --measure-overhead --build-info). Release
# builds emit the file best-effort, so a missing file is not an error here.
mkdir -p "%{_topdir}/build-info"
if test -f .build-static/monitor-build-capabilities.json; then
  cp -f .build-static/monitor-build-capabilities.json \
    "%{_topdir}/build-info/monitor-build-capabilities.json"
else
  rm -f "%{_topdir}/build-info/monitor-build-capabilities.json"
fi
%if 0%{?hpc_debug_build}
# Survive EL10 rpmbuild rmbuild: stash capabilities outside BUILD for rpm_debug_shm_verify.sh.
mkdir -p "%{_topdir}/debug-verify"
if test ! -f .build-static/monitor-build-capabilities.json; then
  echo "ERROR: missing .build-static/monitor-build-capabilities.json (debug build must emit capabilities)" >&2
  exit 1
fi
cp -f .build-static/monitor-build-capabilities.json \
  "%{_topdir}/debug-verify/monitor-build-capabilities.json"
%endif

%files
%{_sbindir}/hpcperfstatsd
%config(noreplace) %{_sysconfdir}/hpcperfstats/hpcperfstats.conf
%config(noreplace) %{_sysconfdir}/sysconfig/hpcperfstatsd
%{_unitdir}/hpcperfstats.service
%dir %{_sysconfdir}/hpcperfstats
%dir %{_libexecdir}/hpcperfstats
%dir %{_libexecdir}/hpcperfstats/stubs
%{_libexecdir}/hpcperfstats/stubs/lshw
%dir %{_localstatedir}/lib/hpcperfstats
%dir %{_localstatedir}/lib/hpcperfstats/dump

%post
# Pick up unit changes (new installs and upgrades) before preset/enable/start.
/usr/bin/systemctl daemon-reload >/dev/null 2>&1 || :
%systemd_post hpcperfstats.service
/usr/bin/systemctl enable hpcperfstats.service >/dev/null 2>&1 || :
if /usr/bin/systemctl --quiet is-active hpcperfstats.service; then
    /usr/bin/systemctl stop hpcperfstats.service >/dev/null 2>&1 || :
fi
/usr/bin/systemctl start hpcperfstats.service >/dev/null 2>&1 || :

%preun
%systemd_preun hpcperfstats.service

%postun
%systemd_postun_with_restart hpcperfstats.service

%changelog
* Tue Dec 15 2026 sharrell@tacc.utexas.edu - 3.1-5
- Send order: cached samples go to the broker oldest first. Each send tick drains the disk
  spool backlog first and sends the RAM window only after it, within the same per-tick batch
  and runtime budget, so a new $ after an outage or a restart follows the older samples and
  listend keeps them in the segment of their own schema. A spool that cannot be read is skipped
  for the tick and the RAM window still goes out; a failed publish still ends the tick.

* Sat Dec 12 2026 sharrell@tacc.utexas.edu - 3.1-4
- Counter self-rotation: an event set that does not fit the PMU counters is rotated by
  hpcperfstatsd itself in perf groups (PERF_FORMAT_GROUP, one group enabled per collect by
  PERF_EVENT_IOC_DISABLE / ENABLE with PERF_IOC_FLAG_GROUP; no kernel rotation timer) on the x86
  and Grace core PMUs and the AMD DF set (Milan, Genoa / Turin without amd_umc). Every core event
  opens in every cpu_counter_mode and no key is DISABLED for lack of counters: a rotated-out key
  emits the new bridgeable sentinel -14 ROTATED_OUT (catalog version 4, slug sent4), the next
  value is scaled over the wall time since its group last counted, the banner becomes
  $cpu_counter_mode <effective> <requested> rotated <G> and each rotated key carries the schema
  option G=<n>. reduced keeps cycles, instructions and the FLOP total always on; full keeps
  cycles and instructions and opens the whole set only at a raised mux interval. In reduced an
  outside holder shrinks the core groups to the counters it leaves (reopen, forced header,
  READ_FAILED on the next collect) until the holder scan finds none; full keeps its plan and the
  contention WARN names the counter time lost. Begin verdicts end fits / rotated <G> / opened.
  DEBUG fault points perf_ioctl_enable / perf_ioctl_disable. The validators accept the banner,
  allow -14 only on G=<n> keys (at most G-1 collects in a row) and fail any -12. The
  counter-accuracy layer reads the newer of the fast / full mirrors and sizes each window whose
  judged keys rotate to (G - 1) x the sample interval / 0.05 (600 s at G 2 and 30 s), so rotated
  keys are judged; COUNTER_CHECK_TIMEOUT defaults to 7200 s and the campaign verify bound to
  10800 s. Deploy the consumer that bridges -14 (capped at G-1 rows) first.
- PMU contention-aware counter fit: cpu_counter_mode fit is renamed reduced (a conf that still
  says fit logs one WARN and runs reduced; an archived $cpu_counter_mode banner with fit reads
  as reduced), and Grace gets the counter modes too (reduced opens cycles, inst_retired,
  fp_fixed_ops_spec and fp_scale_ops_spec; the aarch64 package keeps full as its default).
  hpcperfstatsd tells, from its per-collect enabled / running deltas against the solo baseline,
  when another program takes core PMU counters: one WARN naming possible holders and one INFO
  per state change, in every mode; in reduced the FLOP total keys (fp_ops_retired, Grace
  arm_est_flops) publish the new sentinel -13 PMU_CONTENDED (catalog version 3) while
  contended. Window, threshold and hold are the pmu_contention_window / _threshold / _hold conf
  keys. Deploy the consumer that decodes -13 (metrics contract 20) first.

* Sat Dec 05 2026 sharrell@tacc.utexas.edu - 3.1-3
- AMD DRAM counters: Genoa / Turin count read / write CAS on the amd_umc_<N> PMUs (event 0x0a,
  rdwrmask 1 / 2; one chan<N> row per UMC, N the kernel index: 24 on Turin, 12 on el8 Genoa) and
  use the amd_df Zen4 / Zen5 set only on a kernel without amd_umc. An AMD uncore set that does
  not fit its counters (Milan 8 DF events on 4, the 24-event DF fallback on 16) opens only with
  cpu_counter_mode full, or auto with a site-raised amd_df perf_event_mux_interval_ms; else every
  key of the type emits -12 DISABLED and no fd opens. The daemon never writes sysfs; the begin
  line names events per CPU, counters, the amd_df interval and fits / opened / disabled /
  fallback. Deploy the consumer that reads DISABLED AMD DF rows first.
- x86 counter mode: conf key cpu_counter_mode auto|fit|full (default auto)
  picks the Intel / AMD core PMU event set; fit opens only the events that fit the free general
  counters (no kernel rotation), full adds the FP64 / FP32 split (Intel per-width fp_arith_*,
  Zen5 amd_fp_dp_ops), auto is full only when perf_event_mux_interval_ms is above the kernel
  default. Keys a mode leaves out emit the new sentinel -12 DISABLED (catalog version 2, slug
  sent2); the header adds $cpu_counter_mode <effective> <requested>. Intel fp_ops_retired is
  the FLOP-weighted FP_ARITH total in both modes. Begin logs one verdict line (slots needed,
  counters, nmi_watchdog, fits / will rotate); the solo baseline counts the NMI watchdog.
  Retired: l1d_replacement, mem_load_uops_retired_{l1,l2,llc}_hit, retired_branch_instr,
  retired_misp_branch_instr, ls_dispatch; the emit_value_sentinels conf key (sentinels are
  always on; a leftover line logs once and is ignored).

* Fri Nov 13 2026 sharrell@tacc.utexas.edu - 3.1-1
- packaging (added 2026-11-22): broker server / queue / port / user / password come from the
  untracked per-checkout site/hpcperfstats.site.conf, which dist-hook embeds and %%build lays
  over src/hpcperfstats.conf (scripts/site_conf.sh); the tracked conf keeps the repo default.
  /etc/hpcperfstats/hpcperfstats.conf is %%config(noreplace) (mode 0600), so an upgrade keeps a
  node's conf and writes hpcperfstats.conf.rpmnew. Fleet prepares (stampede3, ls6, horizon)
  refuse a conf whose broker server is empty or localhost unless HPCS_ALLOW_DEFAULT_BROKER=1.
  Release is %%{?hpc_release}%%{!?hpc_release:1}: the committed value is the fleet release;
  one-off builds pass --define "hpc_release N" (HPCS_RELEASE in prepare and
  rpm_debug_shm_verify.sh).
- x86 (Phases 2 and 3, added 2026-11-18): the PMU library is no longer built or linked on any
  arch. configure --with-cpu-counter-backend={auto|x86|arm} (x86 auto = x86); the
  --with-monitor-arch option is gone (the vendor is the runtime processor). host_cpu_hw reads
  core events by direct perf (x86_core_perf), IMC / HBM / DF rows by direct perf on the sysfs
  uncore PMUs (x86_uncore_perf), and intel_x86_rapl / amd_x86_rapl read the perf power PMU with
  powercap energy_uj as fallback (x86_rapl); every read is scaled by enabled/running and never
  pinned. Static deps are libev and rabbitmq-c only; the capability slug carries x86perf.
- aarch64 / Grace (Phase 1b, D6, added 2026-11-14; version stays 3.1 for the whole
  cpu-precision plan): PMU sharing keys. host_cpu_hw adds pmu_enabled_time,
  pmu_running_time and pmu_solo_running_time, arm_aarch64_imc adds pmu_enabled_time and
  pmu_running_time (E,W=64,U=ns): counter time lifetimes from each scaled read's own
  enabled/running times. Solo time is what the events would run with no other PMU user
  (Neoverse V2: 6 general counters); running below solo means another program (for example
  nvidia-powerd) holds counters. Counters, not a gauge, because ingest sums host_cpu_hw rows
  across CPUs. x86 schema unchanged.
- aarch64 / Grace: the PMU library is no longer built or linked. host_cpu_hw reads nine core events per
  CPU (CYC, INS, FP_DP/SP/HP_SPEC, FP_FIXED/SCALE_OPS_SPEC, ASE_SVE_INT8/16_SPEC) by direct
  perf_event, scaled by time_enabled / time_running (nvidia-powerd shares the PMU); sysfs event
  names first, Neoverse V2 raw codes by MIDR otherwise.
- New host_cpu_hw keys arm_fp_dp_spec / arm_fp_sp_spec / arm_fp_hp_spec (E,W=64);
  arm_est_flops is now measured FLOPs (FP_FIXED_OPS_SPEC + FP_SCALE_OPS_SPEC). The /proc/stat
  synthetic instr/FLOP estimate is removed. Grace instr_retired and cycle rates rise (scaled).
- arm_aarch64_imc reads nvidia_scf_pmu_N cmem_rd_data / cmem_wr_total_bytes by direct perf on
  1 or 2 sockets and re-scans when the PMUs bind after start.
- configure: the library CPU backend is x86-only.

* Thu Nov 05 2026 sharrell@tacc.utexas.edu - 3.0-9
- Monitor CPU seconds round 2: aarch64 CPU backend renamed dcgm -> arm and taken off DCGM
  (/proc/stat util, cpufreq clock); new per-socket host_power_socket type from ACPI hwmon
  meters; dcgm_cpu_power_* and nvidia_gpu module/sysio power keys retired.
- nvidia_gpu reads GPM-capable GPUs through NVML+GPM (no DCGM timer loops), DCGM fallback.
- DCGM loaded at runtime on aarch64 too: drop the DCGM BuildRequires and
  HPCS_BUNDLE_REQUIRE_DCGM_GPU. Release 8 was a local c122-018 build of the 3.0-7 sources.

* Mon Nov 02 2026 sharrell@tacc.utexas.edu - 3.0-7
- %%install: stash monitor-build-capabilities.json under %%{_topdir}/build-info for all builds
  (outside the buildroot; payload unchanged) so prepare_rpmbuild_dirs.sh --measure-overhead
  records the release build's capabilities.
- emit_build_capabilities.py: ignore `#`-commented Automake conditional lines, so release
  builds are no longer stamped `debug` / shared-node in the capabilities JSON and `$build`.

* Tue Jul 21 2026 sharrell@tacc.utexas.edu - 3.0-6
- Debug %%install: stash monitor-build-capabilities.json under %%{_topdir}/debug-verify
  so rpm_debug_shm_verify.sh works after EL10 rpmbuild rmbuild deletes BUILD/.

* Sun Apr 05 2026 sharrell@tacc.utexas.edu - 3.0-5
- Ship embedded-static-prefix inside the source tarball from prepare_rpmbuild_dirs.sh;
  %%build uses SKIP_DEPS=1 and only compiles hpcperfstatsd. Drop %%build-only dep tools
  (curl, cmake, autotools chain for vendored sources, perl/gawk for the PMU library build).

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 3.0-4
- Rename package to hpcperfstatsd; source tarball prefix stays hpcperfstats (AC_INIT / make dist).

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 3.0-3
- aarch64 BuildRequires: use datacenter-gpu-manager-4-devel or libdcgm-devel (rich dep);
  EL9 NVIDIA DCGM 4 has no package named datacenter-gpu-manager.

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 3.0-2
- build_static_bundle.sh: probe IB / DCGM / AMD SDK and use cpu-counter-backend=auto;
  drop %%hpc_extra_configure; add BuildRequires: pciutils, rdma-core-devel.
- Fix ib_ext.c / ib_sw.c InfiniBand includes for C (remove invalid extern-C blocks).

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 3.0-1
- Bump upstream version to 3.0 (sync with monitor/configure.ac AC_INIT).
- See .claude/rules/monitor/monitor-version-and-packaging.md for version/spec maintenance.

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 2.4-3
- Build via scripts/build_static_bundle.sh (--enable-all-static): pinned static
  libev, rabbitmq-c, PMU library (x86); drop runtime deps on those distro packages.
- BuildRequires: gcc-c++, cmake, curl, gzip, tar, perl, gawk; aarch64 BR
  libdcgm-devel for DCGM CPU backend link.
- Install binary from .build-static/src/hpcperfstatsd; document offline SKIP_DEPS workflows.

* Sat Mar 28 2026 sharrell@tacc.utexas.edu - 2.4-2
- Align packaging notes and BuildRequires with monitor_woooosah branch.
- Document CPU backends (PMU library / DCGM), DCGM attach (embedded + 127.0.0.1
  nv-hostengine), bundled third_party/nvidia-dcgm headers, and static bundle
  script for dev builds.
- Add build deps: autotools, libev, librabbitmq, PMU library, rdma-core (InfiniBand).
- Summarize branch: DCGM CPU counter parity (field watch, /proc/stat + monotonic
  fallbacks, cpufreq sysfs clock fallback), shared dcgm_session for GPU, IB
  detection/collection updates, stats buffer/file cadence and format changes,
  RabbitMQ reconnect handling, AMD GPU + arch-agnostic paths, monitor
  refactor (daemon/cli split), expanded unit tests.

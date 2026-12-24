if HAVE_SYSTEMD
systemduserunit_DATA = \
	hpcperfstats.service \
	hpcperfstats.conf \
	hpcperfstatsd.sysconfig
endif

bin_PROGRAMS = hpcperfstatsd

# Compile-time capability_slug for $build banner (same algorithm as make capabilities).
BUILT_SOURCES = monitor_capability_slug.h
CLEANFILES = monitor_capability_slug.h
monitor_capability_slug.h: $(top_srcdir)/scripts/emit_build_capabilities.py
	$(AM_V_GEN)python3 "$(abs_top_srcdir)/scripts/emit_build_capabilities.py" \
	  --build-dir "$(top_builddir)" \
	  --tier "$${CAPABILITIES_TIER:-slowtier1}" \
	  --header "$(abs_builddir)/monitor_capability_slug.h" \
	  --skip-json

# rabbitmq-c 0.9+ handshake/RPC timeout APIs (stats_buffer.c). Empty this when linking pre-0.9 headers.
MONITOR_AMQP_TIMEOUT_CPPFLAGS = \
	-DHAVE_AMQP_SET_RPC_TIMEOUT=1 \
	-DHAVE_AMQP_SET_HANDSHAKE_TIMEOUT=1

hpcperfstatsd_CPPFLAGS = \
	-D_GNU_SOURCE \
	-DSTATS_PROGRAM=\"@PACKAGE@\" \
	-DSTATS_VERSION=\"@PACKAGE_VERSION@\" \
	@CPU_COUNTER_BACKEND_CPPFLAG@ \
	@MONITOR_FEATURE_CPPFLAGS@ \
	@METRIC_PROFILER_CPPFLAG@ \
	@METRIC_PROFILER_BACKEND_CPPFLAG@

if GPU
hpcperfstatsd_CPPFLAGS += \
	-I$(top_srcdir)/third_party/nvidia-dcgm \
	-I$(top_srcdir)/third_party/nvidia-nvml
endif

if DEBUG
hpcperfstatsd_CPPFLAGS += \
	-DDEBUG
endif

if MONITOR_SHARED_NODE_MULTI_JID
hpcperfstatsd_CPPFLAGS += \
	-DMONITOR_SHARED_NODE_MULTI_JID
endif

if GPU
hpcperfstatsd_CPPFLAGS += \
	-DMONITOR_HAVE_NVIDIA_GPU
endif

hpcperfstatsd_SOURCES = \
	dcgm_watch_policy.c \
	dcgm_watch_policy.h \
	collect.h \
	collect.c \
	collect_tier.h \
	collect_tier.c \
	cpuid.h \
	cpuid.c \
	intel_cpuid_match.h \
	intel_cpuid_match.c \
	amd_cpuid_match.h \
	amd_cpuid_match.c \
	intel_processor.h \
	intel_processor.c \
	daemonize.h \
	daemonize.c \
	secure_path.h \
	secure_path.c \
	dyn_lib_path.h \
	dyn_lib_path.c \
	monitor_log.h \
	monitor_log.c \
	dict.h \
	dict.c \
	path_open_fail_once.h \
	path_open_fail_once.c \
	path_read.h \
	path_read.c \
	sys_iter.h \
	sys_iter.c \
	procfile_parse.h \
	procfile_parse.c \
	procfile_kv.h \
	fileio.h \
	hwdetect.h \
	hwdetect.c \
	gpu_pci_detect.h \
	gpu_pci_detect.c \
	host_key_alias.h \
	host_key_alias.c \
	host_cpu.h \
	host_mem.h \
	host_net.h \
	host_ps.h \
	JOIN.h \
	pscanf.c \
	pscanf.h \
	schema.h \
	schema.c \
	schema_entry_parse.c \
	stats.h \
	stats_sentinel.h \
	cpu_counter_mode.h \
	stats.c \
	stats_registry.h \
	stats_registry.c \
	metric_profiler.h \
	metric_profiler.c \
	roofline_hw_peak.h \
	roofline_hw_peak_identity.h \
	string1.h \
	trace.h \
	stats_sink.h \
	stats_runtime.h \
	stats_runtime.c \
	stats_text_format.h \
	stats_text_format.c

if METRIC_PROFILER_BACKEND_EBPF
hpcperfstatsd_SOURCES += \
	metric_profiler_ebpf.h \
	metric_profiler_ebpf.c
endif

hpcperfstatsd_SOURCES += \
	monitor.c \
	monitor_cli.c \
	monitor_cli.h \
	monitor_options.h \
	monitor_options.c \
	monitor_daemon.c \
	monitor_daemon.h \
	monitor_release_log.c \
	monitor_release_log.h \
	monitor_timing.c \
	monitor_timing.h \
	stats_buffer_data_append.c \
	stats_buffer_data_append.h \
	stats_buffer.c \
	stats_buffer.h \
	stats_buffer_debug_shm.c \
	stats_buffer_debug_shm.h \
	stats_sentinel_debug.c \
	stats_sentinel_debug.h \
	stats_buffer_rmq.c \
	stats_buffer_rmq_policy.c \
	stats_buffer_rmq_policy.h \
	stats_buffer_rmq_internal.h \
	stats_buffer_rows.c \
	stats_buffer_rows.h \
	stats_buffer_uts.c \
	stats_buffer_uts.h \
	stats_spool.c \
	stats_spool.h \
	spool_headroom.c \
	spool_headroom.h
if MONITOR_SHARED_NODE_MULTI_JID
hpcperfstatsd_SOURCES += \
	job_proc_discover.c \
	job_proc_discover.h \
	job_sched_affinity.c \
	job_sched_affinity.h \
	job_gpu_assign.c \
	job_gpu_assign.h \
	job_cgroup_mem.c \
	job_cgroup_mem.h \
	job_emit_filter.c \
	job_emit_filter.h \
	job_shared_emit.c \
	job_shared_emit.h \
	host_mem_job.c \
	host_mem_job.h
endif
if !MONITOR_SHARED_NODE_MULTI_JID
hpcperfstatsd_SOURCES += \
	monitor_jobid_watch.c \
	monitor_jobid_watch.h
endif
hpcperfstatsd_CPPFLAGS += \
	-DRABBITMQ \
	$(MONITOR_AMQP_TIMEOUT_CPPFLAGS)

if GPU
hpcperfstatsd_SOURCES += \
	dcgm_session.c \
	dcgm_session.h
endif

TYPES 	= \
	arm_power_hwmon.c \
	arm_power_socket.c \
	block.c \
	cpu.c \
	ib.c \
	ib_common.c \
	ib_port_state.c \
	ib_family.c \
	lnet.c \
	mem.c \
	net.c \
	nfs.c \
	numa.c \
	roofline_hw_peak.c \
	roofline_hw_peak_detect.c \
	roofline_hw_peak_detect.h \
	roofline_hw_peak_identity.c \
	roofline_hw_peak_identity.h \
	host_edac_mem_topology.c \
	host_edac_mem_topology.h \
	proc.c \
	proc_filter.c \
	proc_filter.h \
	proc_status.c \
	proc_status.h \
	ps.c \
	sysv_shm.c \
	tmpfs.c \
	host_tmpfs.h \
	host_nfs.h \
	vfs.c \
	vm.c

hpcperfstatsd_SOURCES += \
	cpu_counter_metrics.h
if CPU_BACKEND_X86
TYPES 	+= \
	cpu_counter_metrics.c \
	cpu_counter_metrics_x86_publish.c \
	cpu_counter_metrics_x86_publish.h \
	perf_util.c \
	perf_util.h \
	perf_util_rotate.c \
	perf_util_rotate.h \
	perf_util_contention.c \
	perf_util_contention.h \
	perf_util_holders.c \
	perf_util_holders.h \
	x86_core_perf.c \
	x86_core_perf.h \
	x86_uncore_perf.c \
	x86_uncore_perf.h \
	x86_rapl.c \
	x86_rapl.h \
	rapl_powercap.c \
	rapl_powercap.h \
	amd64_rapl.c \
	intel_rapl.c \
	amd_x86_uncore_df.c \
	intel_emr_imc.c \
	intel_gnr_imc.c \
	intel_icx_imc.c \
	intel_spr_imc.c \
	intel_srf_imc.c \
	intel_skx_imc.c
hpcperfstatsd_SOURCES += \
	intel_skx_imc.h \
	intel_icx_imc.h \
	intel_spr_imc.h \
	intel_emr_imc.h \
	intel_gnr_imc.h \
	intel_srf_imc.h \
	amd_x86_uncore_df.h \
	amd_processor.h \
	amd_processor.c
endif
if CPU_BACKEND_ARM
TYPES += \
	cpu_counter_metrics.c \
	cpu_counter_metrics_arm_publish.c \
	cpu_counter_metrics_arm_publish.h \
	cpu_counter_metrics_arm_state.h \
	cpu_counter_metrics_arm_util.c \
	cpu_counter_metrics_arm_util.h \
	perf_util.c \
	perf_util.h \
	perf_util_rotate.c \
	perf_util_rotate.h \
	perf_util_contention.c \
	perf_util_contention.h \
	perf_util_holders.c \
	perf_util_holders.h \
	arm_core_perf.c \
	arm_core_perf.h
if MONITOR_ARCH_ARM
TYPES += \
	arm_imc.c \
	arm_imc_scf.c
hpcperfstatsd_SOURCES += \
	arm_imc.h \
	arm_imc_scf.h
endif
endif

if INFINIBAND
TYPES	 += \
	ib_mad.c
if IB_MAD_DLOPEN
hpcperfstatsd_SOURCES += \
	ib_mad_dyn.c \
	ib_mad_dyn.h \
	ib_mad_api.h
hpcperfstatsd_CPPFLAGS += \
	-I$(top_srcdir)/third_party/ibmad-shim
endif
endif

hpcperfstatsd_LDFLAGS =
# host_opa always built: sysfs, and STL PMA over a runtime-dlopened libibumad where the classic
# sysfs data counters fail (CN5000); liboib_utils MAD via --enable-opa (link) or
# --enable-opa-mad-dlopen.
TYPES += \
	opa.c \
	opa_sysfs.c \
	opa_source.c \
	opa_stl_pma.c \
	opa_umad.c \
	opa_umad_dyn.c \
	opa_mad_backoff.c
if OPA
if OPA_MAD_DLOPEN
hpcperfstatsd_SOURCES += \
	opa_mad_dyn.c \
	opa_mad_dyn.h \
	opa_mad_api.h
hpcperfstatsd_CPPFLAGS += \
	-I$(top_srcdir)/third_party/oib-shim
else
hpcperfstatsd_LDFLAGS += \
		-lpthread \
		-lmemusage
endif
endif

if LUSTRE
hpcperfstatsd_SOURCES += \
	lustre_obd_to_mnt.c \
	lustre_obd_to_mnt.h \
	lustre_proc_stats.c \
	lustre_proc_stats.h \
	lustre_mdc.h \
	lustre_osc.h \
	lustre_llite.h

TYPES += \
	mdc.c \
	osc.c \
	llite.c
endif

if BEEGFS
hpcperfstatsd_SOURCES += \
	beegfs_client.h \
	beegfs_mount.h \
	beegfs_mount.c \
	beegfs_tcp.h \
	beegfs_tcp.c

TYPES += \
	beegfs.c
endif

hpcperfstatsd_SOURCES += \
	arm_power_hwmon.h \
	arm_power_socket.h \
	ib.h \
	ib_common.h \
	ib_port_state.h \
	ib_family.h \
	ib_mad.h \
	host_opa.h \
	opa_sysfs.h \
	opa_source.h \
	opa_stl_pma.h \
	opa_umad.h \
	opa_umad_dyn.h \
	opa_mad_backoff.h \
	$(TYPES)

hpcperfstatsd_LDFLAGS += \
	-lm

if GPU
TYPES += \
	nvidia_gpu.c \
	nvidia_gpu_dcgm_watch.c \
	nvidia_gpu_dcgm_watch.h \
	nvidia_gpu_dcgm_profiles.c \
	nvidia_gpu_dcgm_profiles.h \
	nvidia_gpu_dcgm_compat.h \
	nvidia_gpu_dcgm_field.c \
	nvidia_gpu_nvml.c \
	nvidia_gpu_nvml_convert.c
hpcperfstatsd_SOURCES += \
	dcgm_gpu_dyn.c \
	dcgm_gpu_dyn.h \
	dcgm_gpu_api.h \
	nvidia_gpu.h \
	nvidia_gpu_estimate.c \
	nvidia_gpu_estimate.h \
	nvidia_gpu_dcgm_field.h \
	nvidia_gpu_nvml.h \
	nvidia_gpu_nvml_convert.h
endif

if AMD_GPU
TYPES += \
	amd_gpu.c
hpcperfstatsd_SOURCES += \
	amd_gpu.h
endif

if INTEL_GPU
TYPES += \
	intel_gpu.c \
	intel_gpu_pci.c \
	intel_gpu_xpum_helpers.c \
	intel_gpu_xpumcli.c
hpcperfstatsd_SOURCES += \
	intel_gpu.h \
	intel_gpu_pci.h \
	intel_gpu_xpum_helpers.h \
	intel_gpu_xpumcli.h \
	xpum_gpu_dyn.c \
	xpum_gpu_dyn.h
hpcperfstatsd_CPPFLAGS += \
	-I$(top_srcdir)/third_party/intel-xpum
endif

EXTRA_DIST = hpcperfstats.conf hpcperfstats.service hpcperfstatsd.sysconfig \
	$(top_srcdir)/scripts/stubs/lshw \
	$(top_srcdir)/scripts/build_static_bundle.sh \
	$(top_srcdir)/scripts/ensure_dotbuild_prefix_static.sh \
	$(top_srcdir)/scripts/prepare_rpmbuild_stampede3.sh \
	$(top_srcdir)/scripts/prepare_rpmbuild_ls6.sh \
	$(top_srcdir)/scripts/prepare_rpmbuild_horizon.sh \
	$(top_srcdir)/scripts/run_valgrind_check.sh \
	$(top_srcdir)/scripts/valgrind.supp \
	$(top_srcdir)/scripts/run_cpp_linter.sh \
	$(top_srcdir)/scripts/lib/compile_db_dedupe.py \
	$(top_srcdir)/scripts/gpu_lspci_probe.sh \
	$(top_srcdir)/scripts/gpu_lspci_detect.awk \
	$(top_srcdir)/scripts/fleet/README \
	$(top_srcdir)/scripts/site_conf.sh \
	$(top_srcdir)/site/hpcperfstats.site.conf.example \
	$(top_srcdir)/scripts/lib/monitor_tree_clean.sh

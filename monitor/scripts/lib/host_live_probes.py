"""Live host probes shared by build_message_expectations and live spot-check."""
from __future__ import annotations

import os
import re
import socket
from pathlib import Path

PROC_STAT_CPU_RE = re.compile(r"^cpu(\d+)\s")
_NODE_MEMINFO_RE = re.compile(r"^Node \d+ (\w+):\s+(\d+)")
_IFF_UP = 0x1


def _read_lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fd:
            return fd.readlines()
    except OSError:
        return []


def probe_host_fqdn() -> str:
    try:
        return socket.getfqdn()
    except OSError:
        return socket.gethostname()


def probe_cpu_devices() -> list[str]:
    devs: list[str] = []
    for line in _read_lines("/proc/stat"):
        m = PROC_STAT_CPU_RE.match(line)
        if m:
            devs.append(m.group(1))
    return devs


def probe_x86_cpu_vendor(cpuinfo: str = "/proc/cpuinfo") -> str | None:
    """"intel" / "amd" from the first /proc/cpuinfo vendor_id line (x86_core_perf picks its
    event table the same way); None on other architectures or when unreadable."""
    for line in _read_lines(cpuinfo):
        key, _, val = line.partition(":")
        if key.strip() == "vendor_id":
            return {"GenuineIntel": "intel", "AuthenticAMD": "amd"}.get(val.strip())
    return None


def probe_net_devices() -> list[str]:
    """Match host_net collector: IFF_UP interfaces from /sys/class/net (net.c)."""
    net_base = Path("/sys/class/net")
    if not net_base.is_dir():
        return []
    devs: list[str] = []
    for p in sorted(net_base.iterdir()):
        if not p.is_dir():
            continue
        flags_path = p / "flags"
        try:
            flags = int(flags_path.read_text(encoding="utf-8").strip(), 0)
        except (OSError, ValueError):
            continue
        if flags & _IFF_UP:
            devs.append(p.name)
    return devs


def probe_ib_devices(ib_dir: str = "/sys/class/infiniband") -> list[str]:
    """host_ib devices: collectible non-OPA HCAs (hfi1_* is host_opa) under ``ib_dir``.

    Mirrors ib_foreach_hca_port + ib_port_collectible (ACTIVE/LinkUp and
    link_layer InfiniBand when the sysfs file is present).
    """
    ib_base = Path(ib_dir)
    if not ib_base.is_dir():
        return []
    devs: list[str] = []
    for hca in sorted(ib_base.iterdir()):
        if not hca.is_dir():
            continue
        if _hca_is_opa_hfi(hca.name):
            continue
        ports = hca / "ports"
        if not ports.is_dir():
            continue
        for port in sorted(ports.iterdir()):
            if not port.is_dir() or not port.name.isdigit():
                continue
            if not _ib_port_collectible(ports, port.name):
                continue
            devs.append(f"{hca.name}.{port.name}")
    return devs


def _hca_is_opa_hfi(name: str) -> bool:
    """Match ib_hca_is_opa_hfi() in ib_common.c."""
    if not name.startswith("hfi1"):
        return False
    return len(name) == 4 or name[4] == "_"


def _ib_port_logic_active(state_line: str | None) -> bool:
    """Match ib_port_logic_active() in ib_port_state.c (case-sensitive text)."""
    if state_line is None:
        return False
    s = state_line.lstrip()
    if not s:
        return False
    # Numeric prefix 4 == ACTIVE wins (even before inactive/active text).
    num = ""
    for ch in s:
        if ch.isdigit():
            num += ch
        else:
            break
    if num != "" and int(num) == 4:
        return True
    # C uses strstr on the original line (case-sensitive).
    if "inactive" in state_line:
        return False
    return "active" in state_line


def _ib_port_phys_link_up(phys_line: str | None) -> bool:
    """Match ib_port_phys_link_up() in ib_port_state.c (case-sensitive text)."""
    if phys_line is None:
        return False
    s = phys_line.lstrip()
    if not s:
        return False
    num = ""
    for ch in s:
        if ch.isdigit():
            num += ch
        else:
            break
    if num != "" and int(num) == 5:
        return True
    return "link_up" in phys_line or "linkup" in phys_line


def _ib_port_link_layer_is_infiniband(link_line: str | None) -> bool:
    """Match ib_port_link_layer_is_infiniband(): InfiniBand only (case-insensitive)."""
    if link_line is None:
        return False
    token = link_line.strip()
    if not token:
        return False
    return token.casefold() == "infiniband"


def _ib_port_collectible(hca_ports: Path, port_name: str) -> bool:
    """Match ib_port_collectible(): ACTIVE/LinkUp, then InfiniBand link_layer if present."""
    port_dir = hca_ports / port_name
    try:
        state = (port_dir / "state").read_text(encoding="utf-8", errors="replace")
    except OSError:
        state = None
    state_or_phys_up = False
    if _ib_port_logic_active(state):
        state_or_phys_up = True
    else:
        try:
            phys = (port_dir / "phys_state").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if not _ib_port_phys_link_up(phys):
            return False
        state_or_phys_up = True
    if not state_or_phys_up:
        return False
    try:
        link = (port_dir / "link_layer").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True  # missing link_layer: allow (legacy / HFI)
    return _ib_port_link_layer_is_infiniband(link)


def probe_opa_devices() -> list[str]:
    """host_opa devices: collectible hfi1_N/P (slash); mirrors opa.c + ib_port_collectible."""
    ib_base = Path("/sys/class/infiniband")
    if not ib_base.is_dir():
        return []
    devs: list[str] = []
    for hca in sorted(ib_base.iterdir()):
        if not hca.is_dir() or not _hca_is_opa_hfi(hca.name):
            continue
        ports = hca / "ports"
        if not ports.is_dir():
            continue
        for port in sorted(ports.iterdir()):
            if not port.is_dir() or not port.name.isdigit():
                continue
            if not _ib_port_collectible(ports, port.name):
                continue
            devs.append(f"{hca.name}/{port.name}")
    return devs


def probe_block_devices() -> list[str]:
    devs: list[str] = []
    for line in _read_lines("/proc/diskstats"):
        parts = line.split()
        if len(parts) < 3:
            continue
        major = int(parts[0])
        if major < 259 and major != 8 and major != 252:
            continue
        name = parts[2]
        if name and not name[-1].isdigit():
            devs.append(name)
    return sorted(set(devs))


def probe_numa_node_devices() -> list[str]:
    """NUMA node ids used as host_mem/host_numa dev (see mem.c, numa.c)."""
    base = Path("/sys/devices/system/node")
    if not base.is_dir():
        return []
    devs: list[str] = []
    for p in sorted(base.iterdir()):
        if not p.is_dir() or not p.name.startswith("node"):
            continue
        node_id = p.name[4:]
        if node_id.isdigit():
            devs.append(node_id)
    return devs


def probe_nfs_mount_devices() -> list[str]:
    """NFS client mount points (fstype nfs or nfs4) from /proc/self/mountstats (nfs.c uses mnt as
    dev)."""
    prefix = "device "
    mounted_on = " mounted on "
    fstype = re.compile(r" with fstype nfs4? statvers=(\S+)")
    devs: list[str] = []
    for line in _read_lines("/proc/self/mountstats"):
        s = line.strip()
        m = fstype.search(s)
        if not s.startswith(prefix) or mounted_on not in s or m is None:
            continue
        after_mounted = s.split(mounted_on, 1)[1]
        mnt = after_mounted.split()[0] if after_mounted else ""
        if not mnt:
            continue
        if m.group(1) not in ("1.0", "1.1"):
            continue
        devs.append(mnt)
    return sorted(set(devs))


def probe_beegfs_mount_devices() -> list[str]:
    """BeeGFS client mount points from /proc/mounts (beegfs.c uses mnt_dir as dev)."""
    # /proc/mounts: device mountpoint fstype options ...
    mounts = Path("/proc/mounts")
    if not mounts.is_file():
        return []
    devs: list[str] = []
    try:
        text = mounts.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        fstype = parts[2]
        if fstype not in ("beegfs", "beegfs_nodev"):
            continue
        mnt = parts[1]
        if mnt:
            # Unescape octal sequences used in /proc/mounts (\040 for space).
            mnt = mnt.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n")
            mnt = mnt.replace("\\134", "\\")
            devs.append(mnt)
    return sorted(set(devs))


def _lustre_sb_mount_map() -> dict[str, str]:
    """Map 16-char Lustre superblock suffix to mount prefix (lustre_obd_to_mnt.c)."""
    lov = Path("/proc/fs/lustre/lov")
    out: dict[str, str] = {}
    if not lov.is_dir():
        return out
    for p in lov.iterdir():
        if not p.is_dir() or p.name.startswith("."):
            continue
        name = p.name
        if len(name) < 17:
            continue
        sb = name[-16:]
        prefix = name[:-17]
        if prefix and all(c in "0123456789abcdef" for c in sb.lower()):
            out[sb] = prefix
    return out


def probe_lustre_obd_devices(obd_subdir: str) -> list[str]:
    """Mount paths for lustre_osc/mdc/llite rows (osc.c, mdc.c, llite.c).

    Prefers /proc/fs/lustre/<obd>. For lustre_llite, also walks
    /sys/fs/lustre/llite when proc llite is absent (modern capacity path).
    """
    sb_map = _lustre_sb_mount_map()
    mounts: list[str] = []

    def _collect_from(base: Path) -> None:
        if not base.is_dir():
            return
        for p in sorted(base.iterdir()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            name = p.name
            if len(name) < 16:
                continue
            mnt = sb_map.get(name[-16:])
            if mnt:
                mounts.append(mnt)

    _collect_from(Path(f"/proc/fs/lustre/{obd_subdir}"))
    if obd_subdir == "llite" and not mounts:
        _collect_from(Path("/sys/fs/lustre/llite"))
    return sorted(set(mounts))


def probe_tmpfs_devices() -> list[str]:
    """host_tmpfs only tracks /tmp tmpfs (tmpfs.c)."""
    for line in _read_lines("/proc/mounts"):
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "tmpfs" and parts[1] == "/tmp":
            return ["/tmp"]
    return []


def probe_nvidia_device_nodes() -> list[str]:
    """Minors "0".."N-1" of the contiguous /dev/nvidiaN nodes: one per PCI GPU, including GPUs
    the driver cannot use."""
    devs: list[str] = []
    i = 0
    while Path(f"/dev/nvidia{i}").exists():
        devs.append(str(i))
        i += 1
    return devs


def probe_nvidia_gpu_devices(timeout_s: float = 10.0) -> list[str]:
    """nvidia_gpu row indices "0".."N-1", N = GPUs NVML enumerates (nvidia_gpu.c: one row per
    nvmlDeviceGetCount_v2 / dcgmGetAllSupportedDevices GPU), counted from the `GPU <n>:` lines of
    `nvidia-smi -L`. A non-zero exit ("No devices were found") is no usable GPU; without
    nvidia-smi (missing or timed out) the /dev/nvidiaN nodes are counted instead."""
    import subprocess

    try:
        res = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True,
                             timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired):
        return probe_nvidia_device_nodes()
    if res.returncode != 0:
        return []
    return [str(i) for i in range(sum(1 for ln in res.stdout.splitlines()
                                      if re.match(r"GPU \d+:", ln)))]


_POWER_SOCKET_LABEL_RE = re.compile(r"^(CPU|Grace|SysIO|Module) Power Socket (\d+)\s*$")
# ACPI meter label word -> host_power_socket key (arm_power_socket.h ARM_POWER_SOCKET_KEYS).
POWER_SOCKET_KEY_BY_LABEL = {
    "CPU": "cpu_power_w",
    "Grace": "socket_power_w",
    "SysIO": "sysio_power_w",
    "Module": "module_power_w",
}


def _power_socket_meters(sysfs_root: str) -> list[tuple[str, int, Path]]:
    """(label word, socket, meter dir) for every ACPI ``<Name> Power Socket <N>`` meter.

    Mirrors arm_power_hwmon.c: every ``class/hwmon/hwmonN`` (EL10) or ``hwmonN/device`` (EL9)
    whose ``power1_oem_info`` (or ``power1_label``) matches and whose ``power1_average``
    exists; sockets >= 16 are ignored like the C table.
    """
    base = Path(sysfs_root) / "class" / "hwmon"
    try:
        entries = sorted(p for p in base.iterdir() if p.name.startswith("hwmon"))
    except OSError:
        return []
    meters: list[tuple[str, int, Path]] = []
    for hw in entries:
        for d in (hw, hw / "device"):
            label = None
            for attr in ("power1_oem_info", "power1_label"):
                lines = _read_lines(str(d / attr))
                if lines:
                    label = lines[0]
                    break
            if label is None:
                continue
            m = _POWER_SOCKET_LABEL_RE.match(label.strip())
            if m and (d / "power1_average").is_file() and int(m.group(2)) < 16:
                meters.append((m.group(1), int(m.group(2)), d))
            break
    return meters


def probe_power_socket_devices(sysfs_root: str = "/sys") -> list[str]:
    """host_power_socket row ids "0".."N-1" (arm_power_socket.c); no meter -> []."""
    nsock = max((sock + 1 for _, sock, _ in _power_socket_meters(sysfs_root)), default=0)
    return [str(i) for i in range(nsock)]


def probe_power_socket_watts(sysfs_root: str = "/sys") -> dict[tuple[str, str], float]:
    """Live ``power1_average`` (uW) per meter as watts, keyed (socket dev, host_power_socket key)."""
    out: dict[tuple[str, str], float] = {}
    for word, sock, d in _power_socket_meters(sysfs_root):
        lines = _read_lines(str(d / "power1_average"))
        try:
            out[(str(sock), POWER_SOCKET_KEY_BY_LABEL[word])] = int(lines[0]) / 1e6
        except (IndexError, ValueError):
            continue
    return out


def probe_nvidia_smi_mem_total_mib(timeout_s: float = 10.0) -> dict[str, int]:
    """GPU index -> framebuffer total MiB from nvidia-smi ({} when nvidia-smi is unavailable)."""
    import subprocess

    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=timeout_s, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    res: dict[str, int] = {}
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            res[parts[0]] = int(parts[1])
    return res


# Vendor 8086 Data Center GPU Max (Ponte Vecchio) device ids from the PCI ID database, the same
# table as intel_gpu_pci.c; a function counts when its base class is display (0x03) or
# processing accelerator (0x12).
INTEL_GPU_MAX_DEVICE_IDS = frozenset(
    {0x0B69, 0x0B6E, 0x0BD0, 0x0BD4, 0x0BD5, 0x0BD6, 0x0BD7, 0x0BD8, 0x0BD9, 0x0BDA, 0x0BDB}
)


def _sysfs_hex(path: Path) -> int | None:
    """First line of a hex sysfs attribute (``0x8086``) as an int; None when unreadable."""
    lines = _read_lines(str(path))
    try:
        return int(lines[0].strip(), 16)
    except (IndexError, ValueError):
        return None


def probe_intel_gpu_devices(sysfs_root: str = "/sys") -> list[str]:
    """intel_gpu row ids "0".."N-1", N = Data Center GPU Max PCI functions in sysfs.

    Mirrors intel_gpu_pci.c (the rows intel_gpu.c emits, as XPUM ids or backend-failure
    sentinel rows): ``bus/pci/devices/*/{vendor,device,class}``.
    """
    try:
        fns = list((Path(sysfs_root) / "bus" / "pci" / "devices").iterdir())
    except OSError:
        return []
    n = 0
    for fn in fns:
        vendor = _sysfs_hex(fn / "vendor")
        device = _sysfs_hex(fn / "device")
        pci_class = _sysfs_hex(fn / "class")
        if (
            vendor == 0x8086
            and device in INTEL_GPU_MAX_DEVICE_IDS
            and pci_class is not None
            and pci_class >> 16 in (0x03, 0x12)
        ):
            n += 1
    return [str(i) for i in range(n)]


# x86_uncore_perf.c: one row per uncore PMU instance under the perf devices dir, named by the
# instance index (pmu_index: decimal suffix below X86_UNCORE_MAX_INDEX); never a fixed box count.
_X86_UNCORE_MAX_INDEX = 4096
_X86_UNCORE_ROWS = {
    "intel_x86_uncore_imc_skx": (("uncore_imc_", "mbox"),),
    "intel_x86_uncore_imc_icx": (("uncore_imc_", "mdev"),),
    "intel_x86_uncore_imc_spr": (("uncore_imc_", "mbox"), ("uncore_hbm_", "hbm")),
    "intel_x86_uncore_imc_emr": (("uncore_imc_", "mbox"), ("uncore_hbm_", "hbm")),
    "intel_x86_uncore_imc_gnr": (("uncore_imc_", "mbox"),),
    "intel_x86_uncore_imc_srf": (("uncore_imc_", "mbox"),),
}
# DRAM channels per part: x86_uncore_perf.c df_zen*_classes n_rows (one chan<N> row each).
_AMD_DF_CHANNELS = {"amd_x86_uncore_df_rome": 8, "amd_x86_uncore_df_milan": 8,
                    "amd_x86_uncore_df_genoa": 12, "amd_x86_uncore_df_turin": 12}
# Genoa / Turin count on the amd_umc_<N> PMUs (x86_uncore_profile_umc: chan<N> per PMU, N the
# kernel's UMC index); the amd_df channel rows only when the kernel has no amd_umc PMU.
_AMD_UMC_TYPES = ("amd_x86_uncore_df_genoa", "amd_x86_uncore_df_turin")


def _perf_devices_dir() -> Path:
    return Path(os.environ.get("HPCPERFSTATS_PERF_DEVICES_DIR", "/sys/bus/event_source/devices"))


def probe_x86_uncore_devices(type_name: str) -> list[str]:
    """Rows of an x86_uncore_perf collector: <dev><N> per <pmu><N> PMU of each class (SPR / EMR:
    uncore_imc_<N> -> mbox<N> and uncore_hbm_<N> -> hbm<N>; ICX rows are mdev<N>; Genoa / Turin
    amd_umc_<N> -> chan<N>), or chan<N> per DRAM channel of the part when the amd_df PMU exists
    (Rome / Milan, and Genoa / Turin without an amd_umc PMU). Ascending index per class, classes
    in collector order."""
    root = _perf_devices_dir()
    try:
        names = [p.name for p in root.iterdir()]
    except OSError:
        return []
    if type_name in _AMD_UMC_TYPES:
        umc = _indexed_rows(names, "amd_umc_", "chan")
        if umc:
            return umc
    if type_name in _AMD_DF_CHANNELS:
        return [f"chan{i}" for i in range(_AMD_DF_CHANNELS[type_name])] if "amd_df" in names else []
    rows: list[str] = []
    for prefix, dev in _X86_UNCORE_ROWS.get(type_name, ()):
        rows.extend(_indexed_rows(names, prefix, dev))
    return rows


def _indexed_rows(names: list[str], prefix: str, dev: str) -> list[str]:
    """<dev><N> for every PMU named <prefix><N> (decimal N below the collector's index cap)."""
    pat = re.compile(re.escape(prefix) + r"([0-9]+)")
    idx = sorted(int(m.group(1)) for m in map(pat.fullmatch, names) if m)
    return [f"{dev}{i}" for i in idx if i < _X86_UNCORE_MAX_INDEX]


def merge_device_lists(
    probed: list[str] | None,
    observed: list[str] | None,
) -> list[str] | None:
    """Union probe + shm-observed devices; observed wins over stale singleton ['-']."""
    if observed:
        obs = sorted(set(observed))
        if probed is None:
            return obs
        if probed == ["-"] and obs != ["-"]:
            return obs
        return sorted(set(probed) | set(obs))
    return probed


def default_devices_for_type(type_name: str) -> list[str] | None:
    if type_name == "host_cpu":
        cpus = probe_cpu_devices()
        return cpus if cpus else None
    if type_name in ("host_cpu_hw", "cpu_counter_metrics"):
        cpus = probe_cpu_devices()
        return cpus if cpus else None
    if type_name == "host_net":
        return probe_net_devices()
    if type_name == "host_ib":
        return probe_ib_devices()
    if type_name == "host_opa":
        return probe_opa_devices()
    if type_name == "host_block":
        return probe_block_devices()
    if type_name in ("host_mem", "host_numa"):
        nodes = probe_numa_node_devices()
        return nodes if nodes else None
    if type_name == "host_nfs":
        devs = probe_nfs_mount_devices()
        return devs if devs else None
    if type_name == "beegfs_client":
        devs = probe_beegfs_mount_devices()
        return devs if devs else None
    if type_name in ("lustre_osc", "lustre_mdc", "lustre_llite"):
        sub = type_name.replace("lustre_", "")
        devs = probe_lustre_obd_devices(sub)
        return devs if devs else None
    if type_name == "host_tmpfs":
        devs = probe_tmpfs_devices()
        return devs if devs else None
    if type_name == "nvidia_gpu":
        devs = probe_nvidia_gpu_devices()
        return devs if devs else None
    if type_name == "intel_gpu":
        devs = probe_intel_gpu_devices()
        return devs if devs else None
    if type_name == "host_power_socket":
        devs = probe_power_socket_devices()
        return devs if devs else None
    if type_name in _X86_UNCORE_ROWS or type_name in _AMD_DF_CHANNELS:
        devs = probe_x86_uncore_devices(type_name)
        return devs if devs else None
    if type_name == "amd_gpu":
        return ["0"]
    if type_name in (
        "host_vm",
        "host_ps",
        "host_vfs",
        "host_sysv_shm",
        "host_lnet",
        "host_roofline_peak",
    ):
        return ["-"]
    if type_name == "host_proc":
        return None
    return None


def probe_loadavg_scaled() -> dict[str, int]:
    """Monitor host_ps stores load x100 (see ps.c)."""
    for line in _read_lines("/proc/loadavg"):
        parts = line.split()
        if len(parts) < 3:
            continue
        out: dict[str, int] = {}
        for idx, key in enumerate(("load_1", "load_5", "load_15")):
            whole, _, frac = parts[idx].partition(".")
            try:
                out[key] = int(whole) * 100 + int((frac + "00")[:2])
            except ValueError:
                continue
        return out
    return {}


def probe_numa_mem_kb(node: str) -> dict[str, int]:
    path = f"/sys/devices/system/node/node{node}/meminfo"
    vals: dict[str, int] = {}
    for line in _read_lines(path):
        m = _NODE_MEMINFO_RE.match(line.strip())
        if not m:
            continue
        key = m.group(1)
        if key in ("MemTotal", "MemFree"):
            vals[key] = int(m.group(2))
    return vals


def probe_net_stat(iface: str, stat: str) -> int | None:
    p = Path(f"/sys/class/net/{iface}/statistics/{stat}")
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


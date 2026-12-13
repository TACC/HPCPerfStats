"""Value sentinel layers of the shm validator (tokens ``-n`` in place of a value).

Every layer reports SKIP, never PASS, on a capture without the ``$sentinels`` banner: the capture
comes from a daemon that predates sentinels, so a passing sentinel check would be vacuous. A sentinel token in such a capture is a FAIL.

DISABLED is never legal: every core and uncore event opens in every ``cpu_counter_mode`` and a
set that does not fit the counters is self-rotated (the catalog keeps the code for archives).
ROTATED_OUT is legal only on a key whose schema entry carries ``G=<n>`` (its perf group counts one
collect in n), and never on more than n-1 consecutive collects; PMU_CONTENDED only on the FLOP
total and its members' keys under an effective ``reduced``. The slug layer (allowed_sentinels)
lists ROTATED_OUT and PMU_CONTENDED as candidates on the types that may carry them; the banner
layer checks them against the schema's ``G=<n>`` options and the effective mode
(``$cpu_counter_mode``) row by row.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .host_live_probes import probe_power_socket_watts
from .independent_read import opa_counter_files
from .message_parse import parse_schema_counts, schema_key_name, schema_token_rotation_groups
from .papi_shm_validate import REDUCED_FLOP_KEYS, check_cpu_counter_mode_keys
from .payload_parse import iter_metric_rows, row_key_names, sample_header_timestamp
from .row_validate import token_sentinel_code
from .sentinel_catalog import (
    CATALOG_VERSION,
    SENTINEL_SLUGS,
    cpu_counter_mode_banner,
    sentinel_slug,
    sentinels_banner_version,
)


def sentinel_keys(
    body: str,
    schema_by_type: dict[str, list[str]],
    *,
    require_tier: bool,
    allowed_tier: str | None,
) -> dict[tuple[str, str, str], int]:
    """(type, dev, key) -> catalog code for every sentinel token in one sample payload."""
    out: dict[tuple[str, str, str], int] = {}
    for row in iter_metric_rows(
        body, schema_by_type, require_tier=require_tier, allowed_tier=allowed_tier
    ):
        for name, tok in zip(row_key_names(row, schema_by_type), row.values):
            code = token_sentinel_code(tok)
            if code is not None:
                out[(row.type_name, row.dev, name)] = code
    return out


def check_sentinel_banner(
    schema_body: str | None,
    sample_bodies: dict[str, tuple[str, bool, str | None]],
    schema_by_type: dict[str, list[str]],
) -> tuple[list[str], list[str], list[str], int | None]:
    """Banner layer: per-code NOTE counts with the banner, SKIP (or FAIL on tokens) without, the
    cpu_counter_mode checks of every host_cpu_hw row (check_cpu_counter_mode_keys), no DISABLED
    anywhere, and ROTATED_OUT only on keys whose schema entry carries ``G=<n>``.

    ``sample_bodies`` maps a payload kind to (body, require_tier, allowed_tier).
    Returns notes, warnings, errors and the banner version (None without a banner).
    """
    notes: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    banner = sentinels_banner_version(schema_body)
    per_kind = {
        kind: Counter(
            sentinel_slug(code)
            for code in sentinel_keys(
                body, schema_by_type, require_tier=req, allowed_tier=tier
            ).values()
        )
        for kind, (body, req, tier) in sample_bodies.items()
    }
    if banner is None:
        for kind, counts in per_kind.items():
            if counts:
                errors.append(
                    f"FAIL sentinel {kind}: sentinel tokens without a $sentinels banner: "
                    + " ".join(f"{slug}={n}" for slug, n in sorted(counts.items()))
                )
        if not errors:
            notes.append("SKIP sentinel layers (no $sentinels banner: a daemon before sentinels)")
        return notes, warnings, errors, None
    if banner > CATALOG_VERSION:
        warnings.append(
            f"WARN sentinel banner v{banner} is newer than the validator catalog v{CATALOG_VERSION}"
        )
    notes.append(f"PASS sentinel banner v{banner}")
    for kind, counts in sorted(per_kind.items()):
        if counts:
            notes.append(
                f"NOTE sentinel {kind}: "
                + " ".join(f"{slug}={n}" for slug, n in sorted(counts.items()))
            )
    _check_cpu_counter_mode(schema_body, sample_bodies, schema_by_type, notes, errors)
    errors.extend(check_no_disabled(sample_bodies, schema_by_type))
    errors.extend(check_rotated_out_keys(
        sample_bodies, schema_by_type, rotation_groups(schema_body, schema_by_type)))
    return notes, warnings, errors, banner


AMD_UNCORE_PREFIX = "amd_x86_uncore_df_"


def rotation_groups(schema_body: str | None, schema_by_type: dict[str, list[str]]) -> dict[tuple[str, str], int]:
    """(type, key) -> G for every key whose schema entry carries ``G=<n>``. The ``!`` lines of
    the live schema body win over ``schema_by_type`` (a manifest may predate a holder re-plan,
    which changes G and forces a new header)."""
    tokens = dict(schema_by_type)
    try:
        tokens.update(parse_schema_counts(schema_body or ""))
    except ValueError:
        pass
    return {(t, schema_key_name(tok)): schema_token_rotation_groups(tok)
            for t, toks in tokens.items() for tok in toks if schema_token_rotation_groups(tok) > 1}


def check_no_disabled(
    sample_bodies: dict[str, tuple[str, bool, str | None]],
    schema_by_type: dict[str, list[str]],
) -> list[str]:
    """FAIL every DISABLED token: no key is left out for lack of counters (a set that does not
    fit is self-rotated), so DISABLED only decodes archives of older daemons."""
    return [f"FAIL sentinel {kind} {t}/{dev} {key} is DISABLED (every event opens; a set that "
            "does not fit is self-rotated)"
            for kind, (body, req, tier) in sorted(sample_bodies.items())
            for (t, dev, key), code in sorted(
                sentinel_keys(body, schema_by_type, require_tier=req, allowed_tier=tier).items())
            if code == DISABLED]


def check_rotated_out_keys(
    sample_bodies: dict[str, tuple[str, bool, str | None]],
    schema_by_type: dict[str, list[str]],
    groups: dict[tuple[str, str], int],
) -> list[str]:
    """FAIL a ROTATED_OUT token on a key whose schema entry carries no ``G=<n>`` (``groups``,
    from rotation_groups): only a key in a self-rotated perf group may skip a collect."""
    return [f"FAIL sentinel {kind} {t}/{dev} {key} is ROTATED_OUT without a G=<n> schema option"
            for kind, (body, req, tier) in sorted(sample_bodies.items())
            for (t, dev, key), code in sorted(
                sentinel_keys(body, schema_by_type, require_tier=req, allowed_tier=tier).items())
            if code == ROTATED_OUT and (t, key) not in groups]


def check_rotated_out_runs(
    bodies: list[str],
    schema_by_type: dict[str, list[str]],
    groups: dict[tuple[str, str], int],
    *,
    interval: float,
    require_tier: bool,
    allowed_tier: str | None,
) -> list[str]:
    """FAIL a key that is ROTATED_OUT in more than G-1 consecutive collects: with G groups and
    one rotation step per collect, every group counts once in G collects. ``bodies`` are captures
    in time order; a run continues only across two captures one collect (``interval`` s, the
    daemon's sample_freq) apart, since a per-mirror capture skips the collects that wrote the
    other mirror. A key without ``G=<n>`` is left to check_rotated_out_keys."""
    errors: list[str] = []
    runs: dict[tuple[str, str, str], int] = {}
    flagged: set[tuple[str, str, str]] = set()
    prev_ts: float | None = None
    for body in bodies:
        ts = sample_header_timestamp(body)
        if ts is None or prev_ts is None or not 0 < ts - prev_ts <= 1.5 * interval:
            runs = {}
        prev_ts = ts
        cur = sentinel_keys(body, schema_by_type, require_tier=require_tier, allowed_tier=allowed_tier)
        runs = {k: runs.get(k, 0) + 1 for k, c in cur.items() if c == ROTATED_OUT}
        for (t, dev, key), n in sorted(runs.items()):
            g = groups.get((t, key))
            if g is not None and n >= g and (t, dev, key) not in flagged:
                flagged.add((t, dev, key))
                errors.append(f"FAIL sentinel {t}/{dev} {key}: ROTATED_OUT in {n} consecutive "
                              f"collects (G={g} allows at most {g - 1})")
    return errors


def _check_cpu_counter_mode(schema_body, sample_bodies, schema_by_type, notes, errors) -> None:
    mode = cpu_counter_mode_banner(schema_body)
    if mode is None or mode[0] not in ("reduced", "full"):
        why = "no $cpu_counter_mode banner" if mode is None else f"effective {mode[0]}"
        notes.append(f"SKIP cpu_counter_mode key sets ({why})")
        return
    before = len(errors)
    for kind, (body, req, tier) in sorted(sample_bodies.items()):
        for row in iter_metric_rows(body, schema_by_type, require_tier=req, allowed_tier=tier):
            if row.type_name == "host_cpu_hw":
                names = row_key_names(row, schema_by_type)
                errors.extend(f"FAIL sentinel {kind} {e}" for e in check_cpu_counter_mode_keys(
                    mode[0], None, row.values, names, dev=row.dev))
    if len(errors) == before:
        notes.append(f"PASS cpu_counter_mode {mode[0]} (requested {mode[1]}) key sets")


def _code(slug: str) -> int:
    return next(n for n, s in SENTINEL_SLUGS.items() if s == slug)


NOT_UPDATED = _code("NOT_UPDATED")
NOT_PRESENT = _code("NOT_PRESENT")
NOT_BUILT = _code("NOT_BUILT")
DISABLED = _code("DISABLED")
PMU_CONTENDED = _code("PMU_CONTENDED")
ROTATED_OUT = _code("ROTATED_OUT")

# Keys of types whose static codes depend on the build; patterns ending in "*" match a prefix.
_UNCORE_NOT_BUILT_PREFIXES = ("intel_x86_uncore_imc", "amd_x86_uncore_df")
_NOT_BUILT_TYPE_PREFIXES = ("host_cpu_hw",) + _UNCORE_NOT_BUILT_PREFIXES
_INTEL_GPU_NOT_BUILT = ("gpu_pcie_rx_bytes", "gpu_pcie_tx_bytes", "gpu_xe_link_rx_bytes", "gpu_xe_link_tx_bytes")


def allowed_sentinels(slug: str, type_names) -> tuple[dict[str, dict[str, list[int]]], dict[str, list[str]]]:
    """Per type and key (``*`` = any other key; ``prefix*`` patterns), the codes this build may
    legitimately emit on a healthy node, and the keys that must always be NOT_BUILT.

    Every key may be NOT_UPDATED (transient; persistence is its own layer) and NOT_PRESENT (checked
    against the host probe where one exists). NOT_BUILT is allowed only where the build or the
    programmed eventset leaves a key unread: arm host_cpu_hw keys (dram_chan*), x86 uncore keys
    without a verified encoding, Intel GPU xpumcli link keys, IB / OPA MAD keys on a build without
    MAD, and every amd_gpu key (no reader). x86 host_cpu_hw (``x86perf``) programs every key it
    publishes, so a NOT_BUILT there fails. DISABLED is never allowed. ROTATED_OUT is a candidate
    on every key of the types that self-rotate (host_cpu_hw on ``x86perf`` and ``arm``, AMD
    uncore), PMU_CONTENDED on the FLOP-total keys (REDUCED_FLOP_KEYS); the banner layer allows
    ROTATED_OUT only on keys whose schema entry carries ``G=<n>`` and PMU_CONTENDED only under an
    effective ``reduced``.
    """
    tokens = set(slug.split("-"))
    nb_types = _UNCORE_NOT_BUILT_PREFIXES if "x86perf" in tokens else _NOT_BUILT_TYPE_PREFIXES
    base = [NOT_UPDATED, NOT_PRESENT]
    with_nb = base + [NOT_BUILT]
    allowed: dict[str, dict[str, list[int]]] = {}
    expect_nb: dict[str, list[str]] = {}
    for t in sorted(type_names):
        rules = {"*": base}
        if t == "host_cpu_hw" and "x86perf" in tokens:
            rules["*"] = base + [ROTATED_OUT]
            rules.update({k: base + [ROTATED_OUT, PMU_CONTENDED]
                          for k in REDUCED_FLOP_KEYS["intel"] + REDUCED_FLOP_KEYS["amd"]})
        elif t.startswith(nb_types):
            rules["*"] = with_nb + ([ROTATED_OUT] if t.startswith(AMD_UNCORE_PREFIX) else [])
            if t == "host_cpu_hw" and "arm" in tokens:
                rules["*"] = with_nb + [ROTATED_OUT]
                rules.update({k: with_nb + [ROTATED_OUT, PMU_CONTENDED]
                              for k in REDUCED_FLOP_KEYS["grace"]})
        elif t == "intel_gpu":
            rules.update({k: with_nb for k in _INTEL_GPU_NOT_BUILT})
        elif t == "host_ib" and not tokens & {"ib", "ibdyn"}:
            rules["*"] = with_nb
            expect_nb[t] = ["sw_*"]
        elif t == "host_opa" and not tokens & {"opa", "opadyn"}:
            rules["*"] = with_nb
        elif t == "amd_gpu":
            rules["*"] = [NOT_UPDATED, NOT_BUILT]
            expect_nb[t] = ["*"]
        allowed[t] = rules
    return allowed, expect_nb


def _match(patterns, key: str):
    """The value of the most specific pattern matching ``key`` (exact, longest prefix*, then *)."""
    if key in patterns:
        return patterns[key]
    prefixes = [p for p in patterns if p.endswith("*") and p != "*" and key.startswith(p[:-1])]
    if prefixes:
        return patterns[max(prefixes, key=len)]
    return patterns.get("*")


def check_allowed_sentinels(
    manifest: dict,
    sample_bodies: dict[str, tuple[str, bool, str | None]],
    schema_by_type: dict[str, list[str]],
    *,
    strict: bool,
) -> tuple[list[str], list[str], list[str]]:
    """Strict FAIL (WARN when not strict) on a sentinel outside the manifest allowlist, and FAIL
    when a key the build cannot read (expected NOT_BUILT) emits a value."""
    notes: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    allowed = manifest.get("allowed_sentinels")
    if allowed is None:
        notes.append("SKIP sentinel allowlist (manifest has no allowed_sentinels)")
        return notes, warnings, errors
    expect_nb = manifest.get("expect_not_built", {})
    bad = errors if strict else warnings
    for kind, (body, req, tier) in sorted(sample_bodies.items()):
        for (t, dev, key), code in sorted(
            sentinel_keys(body, schema_by_type, require_tier=req, allowed_tier=tier).items()
        ):
            codes = _match(allowed.get(t, {"*": [NOT_UPDATED, NOT_PRESENT]}), key) or []
            if code not in codes:
                bad.append(
                    f"{'FAIL' if strict else 'WARN'} sentinel allowlist {kind} {t}/{dev} {key}: "
                    f"{sentinel_slug(code)} not expected on this build"
                )
        for row in iter_metric_rows(body, schema_by_type, require_tier=req, allowed_tier=tier):
            patterns = expect_nb.get(row.type_name)
            if not patterns:
                continue
            for name, tok in zip(row_key_names(row, schema_by_type), row.values):
                if tok.isdigit() and _match({p: True for p in patterns}, name):
                    errors.append(
                        f"FAIL sentinel not_built {kind} {row.type_name}/{row.dev} {name}: value {tok}"
                        " from a key this build cannot read"
                    )
    if not errors and not warnings:
        notes.append("PASS sentinel allowlist")
    return notes, warnings, errors


def _not_present_source_exists(
    t: str, dev: str, key: str, *, vmstat: set[str], sys_root: Path, meters: set[tuple[str, str]]
) -> bool | None:
    """Whether the source of a NOT_PRESENT key exists (None: no probe for this type / device)."""
    if t == "host_vm":
        return (key in vmstat) if vmstat else None
    if t in ("host_ib", "host_opa"):
        hca, sep, port = dev.rpartition(".") if t == "host_ib" else dev.partition("/")
        port_dir = sys_root / "class" / "infiniband" / hca / "ports" / port
        if not sep or not port_dir.is_dir():
            return None
        files = [port_dir / d / key for d in ("counters", "hw_counters")]
        if t == "host_opa":
            files = opa_counter_files(port_dir, key)
        return any(f.is_file() for f in files)
    if t == "host_power_socket":
        return (dev, key) in meters
    return None


def check_not_present_probes(
    sample_bodies: dict[str, tuple[str, bool, str | None]],
    schema_by_type: dict[str, list[str]],
    *,
    proc_root: Path = Path("/proc"),
    sys_root: Path = Path("/sys"),
) -> tuple[list[str], list[str]]:
    """FAIL a NOT_PRESENT whose source the validator can see: a ``/proc/vmstat`` field (host_vm),
    a ``counters`` / ``hw_counters`` file (host_ib, host_opa), an ACPI hwmon meter
    (host_power_socket). nvidia_gpu has no read-only DCGM field probe: reported as SKIP."""
    notes: list[str] = []
    errors: list[str] = []
    try:
        vmstat = {ln.split()[0] for ln in (proc_root / "vmstat").read_text(encoding="utf-8").splitlines() if ln.split()}
    except OSError:
        vmstat = set()
    meters = set(probe_power_socket_watts(str(sys_root))) if "host_power_socket" in schema_by_type else set()
    checked = 0
    for kind, (body, req, tier) in sorted(sample_bodies.items()):
        for (t, dev, key), code in sorted(
            sentinel_keys(body, schema_by_type, require_tier=req, allowed_tier=tier).items()
        ):
            if code != NOT_PRESENT:
                continue
            present = _not_present_source_exists(t, dev, key, vmstat=vmstat, sys_root=sys_root, meters=meters)
            if present is None:
                continue
            checked += 1
            if present:
                errors.append(f"FAIL sentinel probe {kind} {t}/{dev} {key}: NOT_PRESENT but the source exists")
    if "nvidia_gpu" in schema_by_type:
        notes.append("SKIP sentinel probe nvidia_gpu (no DCGM field probe)")
    if checked and not errors:
        notes.append(f"PASS sentinel probe ({checked} NOT_PRESENT keys)")
    return notes, errors


def load_provenance(path: Path) -> dict[tuple[str, str, str], str]:
    """(type, dev, key) -> collector site from the DEBUG ``sentinels`` shm file (empty if absent).

    Line format: ``type dev key code slug errno site first_ts last_ts count``.
    """
    out: dict[tuple[str, str, str], str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) == 10:
            out[(parts[0], parts[1], parts[2])] = parts[6]
    return out


def check_persistent_not_updated(
    bodies: list[str],
    schema_by_type: dict[str, list[str]],
    *,
    require_tier: bool,
    allowed_tier: str | None,
    provenance: dict[tuple[str, str, str], str],
) -> list[str]:
    """FAIL every key that is NOT_UPDATED in two consecutive captures (an instrumentation gap: a
    failure path that set neither a value nor a reason). Rows of exited processes are pruned by the
    daemon, so they never reach this check."""
    errors: list[str] = []
    maps = [
        sentinel_keys(b, schema_by_type, require_tier=require_tier, allowed_tier=allowed_tier)
        for b in bodies
    ]
    flagged: set[tuple[str, str, str]] = set()
    for prev, cur in zip(maps, maps[1:]):
        for key, code in cur.items():
            if code == NOT_UPDATED and prev.get(key) == NOT_UPDATED and key not in flagged:
                flagged.add(key)
                site = provenance.get(key, "site unknown")
                errors.append(
                    f"FAIL sentinel persistent NOT_UPDATED {key[0]}/{key[1]} {key[2]}"
                    f" (collector {key[0]}, {site})"
                )
    return errors

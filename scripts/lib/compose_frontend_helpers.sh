#!/usr/bin/env bash
# Shared Podman helpers for frontend volume deploy and pipeline rebuild scripts.
# Source from scripts/rebuild_frontend.sh or scripts/rebuild_pipeline.sh (not executed directly).

: "${REPO_ROOT:=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
# Production default matches docker-compose.yaml `name: hpcperfstats`.
# Isolated stacks must export HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats-dev|test.
: "${HPCPERFSTATS_COMPOSE_PROJECT:=hpcperfstats}"
# shellcheck source=podman_runtime.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/podman_runtime.sh"
: "${TMPDIR:?podman_runtime.sh must set TMPDIR}"
if [[ "${HPCPERFSTATS_LOCAL_DATA_CONTRACT:-0}" == "1" && "${TMPDIR}" != /data/* ]]; then
  echo "compose_frontend_helpers: TMPDIR must be under /data for project ${HPCPERFSTATS_COMPOSE_PROJECT}" >&2
  # shellcheck disable=SC2317  # exit runs only when executed instead of sourced
  return 73 2>/dev/null || exit 73
fi
: "${CONTAINER_STATIC_ROOT:=/home/hpcperfstats/staticfiles}"
: "${CONTAINER_STATIC_ROOT_FRONTEND:=${CONTAINER_STATIC_ROOT}/frontend}"
: "${CONTAINER_STATIC_FRONTEND:=/home/hpcperfstats/hpcperfstats/site/hpcperfstats_site/static/frontend}"
: "${PROXY_STATIC_ROOT_FRONTEND:=/srv/static/frontend}"

# Next static export shells nginx serves (see services-conf/nginx-static-files.conf).
REQUIRED_SPA_SHELLS=(
  "machine/index.html"
  "pub/index.html"
)

compose_backend_is_podman() {
  return 0
}

compose_web_image_name() {
  echo "hpcperfstats"
}

# Full commit SHA for SPA bake override (context may include .git for in-image
# rev-parse). Prefer env when set, else host git for --build-arg / rebuild_frontend.
resolve_hpcperfstats_git_commit() {
  local from_env="${HPCPERFSTATS_GIT_COMMIT:-}"
  if [[ -n "${from_env}" && "${from_env}" != "unknown" ]]; then
    printf '%s\n' "${from_env}"
    return 0
  fi
  if command -v git >/dev/null 2>&1 && git -C "${REPO_ROOT}" rev-parse HEAD >/dev/null 2>&1; then
    git -C "${REPO_ROOT}" rev-parse HEAD
    return 0
  fi
  printf '%s\n' "unknown"
}

# `git describe --tags --long` of commit $1 against version tags only (the
# GIT_DESCRIBE_TAG_GLOBS of frontend scripts/site-git-commit.mjs), for SPA
# builds whose Node image has no git. Prefers HPCPERFSTATS_GIT_DESCRIBE;
# prints nothing when no version tag is reachable.
resolve_hpcperfstats_git_describe() {
  if [[ -n "${HPCPERFSTATS_GIT_DESCRIBE:-}" ]]; then
    printf '%s\n' "${HPCPERFSTATS_GIT_DESCRIBE}"
    return 0
  fi
  command -v git >/dev/null 2>&1 || return 0
  git -C "${REPO_ROOT}" describe --tags --long \
    --match '[0-9]*' --match 'v[0-9]*' "$1" 2>/dev/null || true
}

# podman-compose does not forward `compose build --target`; use Podman directly.
build_web_image_with_target() {
  local target="$1"
  local image_name dockerfile git_commit

  cd "${REPO_ROOT}" || return
  image_name="$(compose_web_image_name)"
  dockerfile="${REPO_ROOT}/services-conf/pipeline_web.Dockerfile"
  if [[ ! -f "${dockerfile}" ]]; then
    echo "build_web_image_with_target: pipeline_web.Dockerfile not found at ${dockerfile}" >&2
    return 1
  fi

  git_commit="$(resolve_hpcperfstats_git_commit)"
  export HPCPERFSTATS_GIT_COMMIT="${git_commit}"

  if ! podman_cli_available; then
    echo "build_web_image_with_target: podman not found on PATH" >&2
    return 1
  fi
  echo "Building ${image_name} target=${target} via podman build (podman-compose lacks compose build --target) ..."
  # Always refresh COPY --from=codon-build (Buildah can retain a stale codon_parse layer).
  local codon_bust="${HPCPERFSTATS_CODON_CACHEBUST:-$(date -u +%Y%m%dT%H%M%SZ)}"
  "${PODMAN[@]}" build \
    --target "${target}" \
    --build-arg "HPCPERFSTATS_GIT_COMMIT=${git_commit}" \
    --build-arg "HPCPERFSTATS_CODON_CACHEBUST=${codon_bust}" \
    -f "${dockerfile}" \
    -t "${image_name}" \
    "${REPO_ROOT}"
}

podman_cli_available() {
  command -v podman >/dev/null 2>&1
}

web_service_running() {
  cd "${REPO_ROOT}" || return
  "${PODMAN_COMPOSE[@]}" exec -T web true >/dev/null 2>&1
}

web_container_ref() {
  echo "${HPCPERFSTATS_COMPOSE_PROJECT}_web_1"
}

file_sha256() {
  local path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "${path}" | awk '{print $1}'
  else
    shasum -a 256 "${path}" | awk '{print $1}'
  fi
}

# SPA deploy fingerprint: sha256 of machine/index.html (same value as
# spa_static_root_heal.spa_shell_fingerprint), or "unknown" when missing.
# Never grep chunk names: Next/Turbopack chunk naming changes across releases.
frontend_build_fingerprint() {
  local index_html="$1"
  [[ -f "${index_html}" ]] && file_sha256 "${index_html}" || echo "unknown"
}

print_deploy_fingerprint() {
  local label="$1"
  local index_html="$2"
  local fingerprint
  fingerprint="$(frontend_build_fingerprint "${index_html}")"
  echo "Deploy fingerprint (${label}): ${fingerprint}"
}

fingerprint_in_container() {
  local service="$1"
  local container_path="$2"
  "${PODMAN_COMPOSE[@]}" exec -T "${service}" sh -lc \
    "sha256sum '${container_path}' 2>/dev/null | cut -d ' ' -f 1 | grep . || echo unknown"
}

print_container_deploy_fingerprint() {
  local label="$1"
  local service="$2"
  local container_path="$3"
  local fingerprint
  fingerprint="$(fingerprint_in_container "${service}" "${container_path}")"
  echo "Deploy fingerprint (${label}): ${fingerprint}"
}

verify_spa_shells() {
  local base_dir="$1"
  local label="${2:-${base_dir}}"
  local missing=()
  local rel

  for rel in "${REQUIRED_SPA_SHELLS[@]}"; do
    if [[ ! -f "${base_dir}/${rel}" ]]; then
      missing+=("${base_dir}/${rel}")
    fi
  done

  if ((${#missing[@]} > 0)); then
    echo "required SPA shell(s) missing under ${label}:" >&2
    for path in "${missing[@]}"; do
      echo "  missing: ${path}" >&2
    done
    return 1
  fi

  echo "Verified SPA shells under ${label}: ${REQUIRED_SPA_SHELLS[*]}"
}

# Fail closed if the built SPA still has the pre-2026-07 job-list date allowlist
# (include_filter_options/host/jid only — drops calendar end_time__date → full job table).
verify_job_list_date_filter_in_spa_build() {
  local base_dir="$1"
  local label="${2:-${base_dir}}"
  local chunks_dir="${base_dir}/_next/static/chunks"
  local hit=""

  if [[ ! -d "${chunks_dir}" ]]; then
    echo "verify_job_list_date_filter_in_spa_build: no chunks under ${label} (${chunks_dir})" >&2
    return 1
  fi

  # Fixed allowlist embeds these keys adjacent in the minified Set initializer.
  hit="$(
    grep -R -l -F 'include_filter_options","host","jid","end_time__date' "${chunks_dir}" 2>/dev/null | head -n 1 || true
  )"
  if [[ -z "${hit}" ]]; then
    echo "verify_job_list_date_filter_in_spa_build: ${label} is missing end_time__date job-list allowlist." >&2
    echo "  Stale SPA serves unfiltered /api/jobs/ for /machine/date/… (hundreds of thousands of rows)." >&2
    echo "  Rebuild with scripts/rebuild_frontend.sh — rebuild_pipeline.sh does NOT refresh the SPA." >&2
    return 1
  fi
  echo "Verified job-list date filter allowlist in SPA build (${label}): $(basename "${hit}")"
}

verify_spa_shells_via_compose() {
  local container_dir="$1"
  local label="$2"
  local rel missing=()
  for rel in "${REQUIRED_SPA_SHELLS[@]}"; do
    if ! "${PODMAN_COMPOSE[@]}" exec -T web bash -lc "[[ -f '${container_dir}/${rel}' ]]"; then
      missing+=("${container_dir}/${rel}")
    fi
  done
  if ((${#missing[@]} > 0)); then
    echo "required SPA shell(s) missing under ${label}:" >&2
    for path in "${missing[@]}"; do
      echo "  missing: ${path}" >&2
    done
    return 1
  fi
  echo "Verified SPA shells under ${label}: ${REQUIRED_SPA_SHELLS[*]}"
}

count_files_under() {
  local root="$1"
  find "${root}" -type f 2>/dev/null | wc -l | tr -d ' '
}

count_files_in_web_container() {
  local container_dir="$1"
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc "find '${container_dir}' -type f 2>/dev/null | wc -l | tr -d ' '"
}

count_files_in_proxy_container() {
  local container_dir="$1"
  "${PODMAN_COMPOSE[@]}" exec -T proxy sh -lc "find '${container_dir}' -type f 2>/dev/null | wc -l | tr -d ' '"
}

copy_host_tar_into_web() {
  local host_tar="$1"
  local container_tar="$2"
  local container_ref="$3"

  cd "${REPO_ROOT}" || return
  if ! podman_cli_available; then
    echo "podman not found on PATH" >&2
    return 1
  fi
  "${PODMAN[@]}" cp "${host_tar}" "${container_ref}:${container_tar}"
  echo "staged deploy tar → web via podman cp (${container_ref})"
}

verify_staged_tar_in_web() {
  local container_tar="$1"
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc "test -s '${container_tar}'"
}

copy_tree_via_staged_tar_from_dir() {
  local host_src_dir="$1"
  local dest="$2"
  local expected_index_html="${3:-}"
  local container_ref host_tar container_tar

  container_ref="$(web_container_ref)"
  host_tar="$(mktemp "${TMPDIR}/hps-frontend-deploy.XXXXXX.tar")"
  container_tar="/run/hps-frontend-deploy.${$}.${RANDOM}.tar"

  echo "creating deploy tar from ${host_src_dir} ..."
  tar -C "${host_src_dir}" -cf "${host_tar}" .
  if ! copy_host_tar_into_web "${host_tar}" "${container_tar}" "${container_ref}"; then
    rm -f "${host_tar}"
    return 1
  fi
  rm -f "${host_tar}"

  echo "verifying staged tar in web container ..."
  if ! verify_staged_tar_in_web "${container_tar}"; then
    echo "staged tar missing or empty in web: ${container_tar}" >&2
    return 1
  fi

  echo "extracting staged tar into web:${dest} ..."
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc \
    "rm -rf '${dest}' && mkdir -p '${dest}' && tar -xf '${container_tar}' -C '${dest}' && rm -f '${container_tar}'"

  if [[ -n "${expected_index_html}" && -f "${expected_index_html}" ]]; then
    verify_container_extract_fingerprint "${dest}" "${dest}" "${expected_index_html}"
  fi
}

verify_container_extract_fingerprint() {
  local dest="$1"
  local label="$2"
  local expected_index_html="$3"
  local host_fp container_fp probe="${dest}/machine/index.html"

  host_fp="$(frontend_build_fingerprint "${expected_index_html}")"
  container_fp="$(fingerprint_in_container web "${probe}")"

  if [[ "${host_fp}" != "${container_fp}" ]]; then
    echo "${label} fingerprint mismatch after extract" >&2
    echo "  expected: ${host_fp}  (${expected_index_html})" >&2
    echo "  container: ${container_fp}  (${probe})" >&2
    return 1
  fi

  echo "Verified extract fingerprint for ${label} (${container_fp})"
}

copy_tree_into_container_from_dir() {
  local host_src_dir="$1"
  local dest="$2"
  local expected_index_html="${3:-}"

  if ! podman_cli_available; then
    echo "podman not found on PATH; cannot deploy into web" >&2
    return 1
  fi

  echo "copying via staged tar + compose exec extract → ${dest}"
  copy_tree_via_staged_tar_from_dir "${host_src_dir}" "${dest}" "${expected_index_html}"
}

extract_container_dir_to_host() {
  local container_src="$1"
  local host_dest="$2"
  local container_ref

  mkdir -p "${host_dest}"
  rm -rf "${host_dest:?}/"*

  cd "${REPO_ROOT}" || return
  container_ref="$(web_container_ref)"

  if ! podman_cli_available; then
    echo "cannot extract from web container: podman not on PATH" >&2
    return 1
  fi

  local host_tar container_tar
  host_tar="$(mktemp "${TMPDIR}/hps-frontend-export.XXXXXX.tar")"
  container_tar="/run/hps-frontend-export.${$}.${RANDOM}.tar"

  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc \
    "tar -C '${container_src}' -cf '${container_tar}' ."
  "${PODMAN[@]}" cp "${container_ref}:${container_tar}" "${host_tar}"
  tar -xf "${host_tar}" -C "${host_dest}"
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc "rm -f '${container_tar}'" || true
  rm -f "${host_tar}"
}

sha256_in_web_container() {
  local container_path="$1"
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc \
    "if [[ ! -f '${container_path}' ]]; then exit 2; fi; sha256sum '${container_path}' | awk '{print \$1}'"
}

sha256_in_proxy_container() {
  local container_path="$1"
  "${PODMAN_COMPOSE[@]}" exec -T proxy sh -lc \
    "if [[ ! -f '${container_path}' ]]; then exit 2; fi; sha256sum '${container_path}' | awk '{print \$1}'"
}

publish_web_static_tree_to_ram() {
  echo "Publishing STATIC_ROOT onto tmpfs for nginx (proxy /srv/static) ..."
  "${PODMAN_COMPOSE[@]}" exec -T web /usr/local/bin/python3 \
    -m hpcperfstats.site.lib.staticfiles_ram_publish --kind static
}

refresh_proxy_spa_csp() {
  # The proxy builds its CSP Report-Only header from the served HTML at start;
  # rewrite it for the new SPA and reload nginx, or say how to when the
  # running proxy image predates the refresh mode.
  if ! "${PODMAN_COMPOSE[@]}" exec -T proxy \
    grep -q -- "--refresh-csp" /usr/local/bin/proxy_entrypoint.sh; then
    echo "WARN proxy image has no --refresh-csp; its CSP Report-Only header" >&2
    echo "  is stale until: ${PODMAN_COMPOSE[*]} restart proxy" >&2
    return 0
  fi
  echo "Refreshing proxy SPA CSP includes and reloading nginx ..."
  "${PODMAN_COMPOSE[@]}" exec -T proxy \
    /usr/local/bin/proxy_entrypoint.sh --refresh-csp
}

verify_proxy_frontend_matches_web() {
  local web_probe="${CONTAINER_STATIC_ROOT_FRONTEND}/machine/index.html"
  local proxy_probe="${PROXY_STATIC_ROOT_FRONTEND}/machine/index.html"
  local web_sha proxy_sha

  web_sha="$(sha256_in_web_container "${web_probe}")"
  proxy_sha="$(sha256_in_proxy_container "${proxy_probe}")"

  if [[ -z "${proxy_sha}" ]]; then
    echo "proxy nginx volume missing ${proxy_probe}" >&2
    return 1
  fi

  if [[ "${web_sha}" != "${proxy_sha}" ]]; then
    echo "proxy nginx volume does not match web STATIC_ROOT" >&2
    echo "  web:   ${web_sha}  (${web_probe})" >&2
    echo " proxy: ${proxy_sha}  (${proxy_probe})" >&2
    return 1
  fi

  echo "Verified proxy nginx volume matches web (${proxy_probe})"
}

verify_proxy_file_count_matches_web() {
  local web_count proxy_count

  web_count="$(count_files_in_web_container "${CONTAINER_STATIC_ROOT_FRONTEND}")"
  proxy_count="$(count_files_in_proxy_container "${PROXY_STATIC_ROOT_FRONTEND}")"

  if [[ "${web_count}" != "${proxy_count}" ]]; then
    echo "proxy file count mismatch (web ${web_count}, proxy ${proxy_count})" >&2
    return 1
  fi

  echo "Verified proxy nginx volume file count matches web (${web_count} files)"
}

print_podman_deploy_fallback() {
  local static_root_frontend="${1:-${CONTAINER_STATIC_ROOT_FRONTEND}}"
  cat <<EOF >&2
manual podman fallback (from git checkout):
  tar -cf "\${TMPDIR}/hps-frontend.tar" -C hpcperfstats/site/hpcperfstats_site/static/frontend .
  podman cp "\${TMPDIR}/hps-frontend.tar" ${HPCPERFSTATS_COMPOSE_PROJECT}_web_1:/run/hps-frontend.tar
  podman-compose --project-name ${HPCPERFSTATS_COMPOSE_PROJECT} exec web bash -lc 'rm -rf ${static_root_frontend} && mkdir -p ${static_root_frontend} && tar -xf /run/hps-frontend.tar -C ${static_root_frontend} && rm -f /run/hps-frontend.tar'
EOF
}

wait_for_web_http() {
  local url="${1:-http://web:8000/}"
  local timeout_s="${2:-600}"
  local sleep_s="${3:-5}"
  local waited=0

  echo "Waiting for web at ${url} (timeout ${timeout_s}s) ..."
  while (( waited < timeout_s )); do
    if "${PODMAN_COMPOSE[@]}" exec -T web sh -lc \
      "curl -s -o /dev/null -w '%{http_code}' '${url}'" 2>/dev/null | grep -qE '^[23]'; then
      echo "web responded at ${url}"
      return 0
    fi
    sleep "${sleep_s}"
    waited=$((waited + sleep_s))
  done
  echo "timed out waiting for web at ${url}" >&2
  return 1
}

# Set to 1 when compose_recreate_web_after_image_refresh removed proxy (podman path).
COMPOSE_PROXY_WAS_RUNNING="${COMPOSE_PROXY_WAS_RUNNING:-0}"

compose_service_running() {
  local service="$1"
  local name="${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_1"
  cd "${REPO_ROOT}" || return
  [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${name}" 2>/dev/null)" == "true" ]]
}

# True if the project container exists (running or stopped). Podman refuses
# ``rm`` of web while proxy still exists as a dependent — stop alone is not enough
# (hpcperfstats01 2026-09-14: dependent container must be removed).
compose_service_container_exists() {
  local service="$1"
  local name="${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_1"
  cd "${REPO_ROOT}" || return
  "${PODMAN[@]}" container exists "${name}" >/dev/null 2>&1
}

# Tag locally built images to the names podman-compose expects for this project.
# Retags every alias after each build: an alias left on the previous build would
# keep starting the old image.
compose_ensure_local_stack_image_tags() {
  local project canonical alias
  project="${HPCPERFSTATS_COMPOSE_PROJECT:-hpcperfstats}"
  while read -r canonical alias; do
    [[ -n "${canonical}" ]] || continue
    if ! podman image exists "${canonical}"; then
      echo "compose_ensure_local_stack_image_tags: stack image missing before compose up: ${canonical} (build images first)" >&2
      return 1
    fi
    if [[ "${canonical}" != "${alias}" ]]; then
      podman tag "${canonical}" "${alias}" || return 1
    fi
  done <<EOF
hpcperfstats:latest ${project}_web:latest
hpcperfstats:latest ${project}_pipeline:latest
hpcperfstats-proxy:latest ${project}_proxy:latest
hpcperfstats-db:guard1 ${project}_db_pg18:latest
EOF
}

# podman-compose has no ``rm`` subcommand. Remove stale project containers by
# name/id via Podman so ``up --detach`` can reuse
# fixed project service names. Also wipe ``*_tmp*`` collision leftovers.
compose_podman_rm_service_containers() {
  local service tmp service_name tmp_prefix
  cd "${REPO_ROOT}" || return
  for service in "$@"; do
    service_name="${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_1"
    tmp_prefix="${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_tmp"
    "${PODMAN[@]}" rm -f --depend "${service_name}" >/dev/null 2>&1 || true
    while IFS= read -r tmp; do
      [[ -n "${tmp}" ]] || continue
      "${PODMAN[@]}" rm -f --depend "${tmp}" >/dev/null 2>&1 || true
    done < <("${PODMAN[@]}" ps -a --format '{{.Names}}' 2>/dev/null | grep -E "^${tmp_prefix}" || true)
  done
}

# Always detached + no-deps. Never attach to container logs (operators must not
# have to watch supervisord/gunicorn). Prefer long ``--detach`` over short ``-d``
# (podman-compose has mishandled ``-d`` / waited on depends_on without --no-deps).
compose_up_service_detached() {
  local service="${1:?compose_up_service_detached requires service}"
  shift
  cd "${REPO_ROOT}" || return
  echo "Starting ${service} detached (--detach --no-deps; will not attach logs) ..."
  "${PODMAN_COMPOSE[@]}" up --detach --no-deps "$@" "${service}"
}

compose_recreate_web_after_image_refresh() {
  cd "${REPO_ROOT}" || return
  if [[ "${HPCPERFSTATS_SCRIPT_DRY_RUN:-0}" -eq 1 ]]; then
    echo "[dry-run] podman: rm proxy (depend); podman rm -f web (+ web_tmp*); podman-compose up --detach --no-deps web"
    return 0
  fi

  COMPOSE_PROXY_WAS_RUNNING=0
  # Proxy depends_on web: remove proxy before replacing web, then restore it.
  if compose_service_running proxy || compose_service_container_exists proxy; then
    COMPOSE_PROXY_WAS_RUNNING=1
    echo "Removing proxy (podman: must clear dependent container before web rm) ..."
    "${PODMAN_COMPOSE[@]}" stop proxy >/dev/null 2>&1 || true
    compose_podman_rm_service_containers proxy
  fi
  # Do not intentionally remove pipeline here; recreate it after web.
  echo "Removing stopped web container (and any web_tmp* leftovers) ..."
  compose_podman_rm_service_containers web
  compose_up_service_detached web
}

compose_recreate_pipeline_after_image_refresh() {
  cd "${REPO_ROOT}" || return
  if [[ "${HPCPERFSTATS_SCRIPT_DRY_RUN:-0}" -eq 1 ]]; then
    echo "[dry-run] podman: podman rm -f pipeline (+ pipeline_tmp*); podman-compose up --detach --no-deps pipeline"
    return 0
  fi

  echo "Removing stopped pipeline container (and any pipeline_tmp* leftovers) ..."
  compose_podman_rm_service_containers pipeline
  # --no-deps: pipeline depends_on web; without it podman-compose can wait/attach.
  compose_up_service_detached pipeline
}

# Remove host scratch created for hpcperfstats-pipeline-refresh (preserve dir,
# backup tar, restore dir). rmdir .build only when empty so monitor/other
# sibling trees under .build/ are left intact.
cleanup_pipeline_rebuild_scratch() {
  local preserve_dir="${1:-}"
  local backup_tar="${2:-}"
  local restore_dir="${3:-}"
  local build_root=""
  local restore_base=""

  if [[ -n "${backup_tar}" && -f "${backup_tar}" ]]; then
    rm -f "${backup_tar}"
  fi

  if [[ -n "${restore_dir}" && -d "${restore_dir}" ]]; then
    restore_base="$(basename "${restore_dir}")"
    if [[ "${restore_base}" == hps-pipeline-frontend-restore.* ]]; then
      rm -rf "${restore_dir}"
    fi
  fi

  if [[ -z "${preserve_dir}" ]]; then
    return 0
  fi

  case "${preserve_dir}" in
    */.build/pipeline-rebuild-frontend)
      if [[ -e "${preserve_dir}" ]]; then
        echo "Removing pipeline rebuild scratch ${preserve_dir}"
        rm -rf "${preserve_dir}"
      fi
      build_root="$(dirname "${preserve_dir}")"
      if [[ "$(basename "${build_root}")" == ".build" ]]; then
        rmdir "${build_root}" 2>/dev/null || true
      fi
      ;;
    *)
      echo "cleanup_pipeline_rebuild_scratch: refusing unexpected preserve dir: ${preserve_dir}" >&2
      ;;
  esac
}

compose_restore_proxy_if_was_running() {
  if [[ "${COMPOSE_PROXY_WAS_RUNNING:-0}" -ne 1 ]]; then
    return 0
  fi
  cd "${REPO_ROOT}" || return
  if [[ "${HPCPERFSTATS_SCRIPT_DRY_RUN:-0}" -eq 1 ]]; then
    echo "[dry-run] would start proxy (was running before web recreate)"
    return 0
  fi
  echo "Starting proxy ..."
  compose_up_service_detached proxy
}

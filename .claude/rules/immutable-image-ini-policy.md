---
paths:
  - "**/docker-compose*.yaml"
  - "**/hpcperfstats.ini*"
  - "**/hpcperfstats.ini.example"
  - "docker-compose*/**/*.yaml"
  - "/docker-compose.yaml.example"
  - "docs/DEPLOY*.md"
  - "docs/DEPLOY*/**/*.md"
  - "docs/explanation/pipeline-concurrency.md"
  - "docs/reference/pipeline-configuration.md"
  - "hpcperfstats.ini*/**"
  - "hpcperfstats/hpcperfstats.ini*"
  - "hpcperfstats/hpcperfstats.ini*/**"
  - "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py"
  - "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py"
  - "hpcperfstats/tests/test_dockerfile_python_deps_cache.py"
  - "services-conf/pipeline_web.Dockerfile"
  - "services-conf/resolve_proxy_ssl_certs_dir.py"
  - "services-conf/supervisord.conf"
---
# Immutable Image INI Policy

Enforce immutable-image policy for hpcperfstats.ini (no runtime bind mounts)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

This repository uses an immutable-image deployment policy for `hpcperfstats.ini`.

## Required behavior

- Do not add or keep runtime bind mounts of `hpcperfstats.ini` in compose files.
- Build images so `/home/hpcperfstats/hpcperfstats.ini` is present at image build time.
- Keep `HPCPERFSTATS_INI=/home/hpcperfstats/hpcperfstats.ini` as the runtime path unless explicitly changed project-wide.
- If compose/examples currently mount `./hpcperfstats.ini`, remove those mounts and update docs/tests in the same task.
- Proxy TLS PEMs: settings volume `proxy_ssl_source` (bind `device:` in `docker-compose.yaml`) mounted read-only at `/mnt/ssl-source` on `proxy`. `proxy_entrypoint.sh` runs `resolve_proxy_ssl_certs_dir.py` to copy real PEMs into `/etc/ssl/hpcperfstats` before `nginx -t`. Optional `HPCPERFSTATS_SSL_CERTS_REL` in settings for Let's Encrypt `live/hostname` layouts (mount parent `/etc/letsencrypt`, not the leaf). Do not require `.env`, Compose `additional_contexts`, or build-time host `/` bind. Do not bind PEMs directly at nginx paths (symlink hazard). After Let's Encrypt renew, `docker compose restart proxy` (no image rebuild). Never `rm -rf` paths that might be symlinks into `/etc/letsencrypt`.

## Why

- Runtime behavior should be deterministic from the built image.
- Deployments should not rely on host-local mutable config files for required startup config.
- TLS material is read from the host via the settings volume at container start; nginx paths stay fixed in the image.

## Validation

- Verify startup scripts and Django settings resolve config successfully without host bind mounts.
- After policy changes, run compose startup/health checks and relevant tests that assert compose config contracts.

## Overlap

- Complements `.claude/rules/workspace-guardrails.md`, `.claude/rules/runtime-resource-and-metrics-safety.md`, and `.claude/rules/testing-doc-sync.md`.

# One-shot site_smoke container: the running web image plus Playwright,
# Chromium and pinned jsonschema. tests/run_site_smoke.sh builds it lazily:
#   podman build --pull=never --build-arg WEB_IMAGE=<web image ID> \
#     -t hpcperfstats-site-smoke:<ID[:12]> \
#     -f services-conf/site_smoke.Dockerfile services-conf
# WEB_IMAGE is the image ID of the running web container
# (podman inspect -f '{{.Image}}'), not the hpcperfstats tag, which can move
# ahead of the running container after a build without recreate. The label
# lets the wrapper detect a stale smoke image. The harness code is
# bind-mounted read-only at run time (docker-compose.defaults.yaml service
# site_smoke), so a harness change needs no rebuild. Build context is
# services-conf/ (the requirements file lives outside the dockerignored
# tests/ trees).
ARG WEB_IMAGE
FROM ${WEB_IMAGE}
ARG WEB_IMAGE
LABEL hpcperfstats.web_image=${WEB_IMAGE}

# Root only for the apt-get run by playwright --with-deps and to write the
# bind-mounted report dir.
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

COPY site_smoke-requirements.txt /tmp/site_smoke-requirements.txt

# Same GIL interpreter gunicorn and Django run under in the web image.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  test "$(readlink -f /usr/local/bin/python3)" = /opt/python3.14/bin/python3.14; \
  test "$(command -v python3)" = /usr/local/bin/python3; \
  python3 -m pip install --no-cache-dir -r /tmp/site_smoke-requirements.txt; \
  python3 -m playwright install --with-deps chromium; \
  rm -rf /var/lib/apt/lists/* /tmp/site_smoke-requirements.txt; \
  python3 -c "import django, jsonschema, playwright, requests"'

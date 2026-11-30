"""Early pytest bootstrap for environment-dependent settings."""

import os


# Ensure Django settings import can always read required config keys during
# pytest-django's early initialization phase. Do not override an explicit
# operator/env-provided path (e.g. Docker Compose sets
# HPCPERFSTATS_INI=/home/hpcperfstats/hpcperfstats.ini); overwriting would
# desynchronize conf_parser's cached config from the real archive/queue layout.
if not os.environ.get("HPCPERFSTATS_INI", "").strip():
  os.environ["HPCPERFSTATS_INI"] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "hpcperfstats.ini.example"
  )

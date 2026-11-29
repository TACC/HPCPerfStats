import importlib
import os
import sys

import pytest
from django.conf import settings

pytestmark = pytest.mark.machine_unit_mock


def _reload_wsgi_module():
  module_name = "hpcperfstats.site.hpcperfstats_site.wsgi"
  sys.modules.pop(module_name, None)
  return importlib.import_module(module_name)


def test_wsgi_import_leaves_sys_path_unchanged():
  """gunicorn imports the installed package; wsgi.py must not extend sys.path."""
  before = list(sys.path)
  _reload_wsgi_module()
  assert sys.path == before


def test_wsgi_sets_openblas_threads_from_django_settings(monkeypatch):
  monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
  monkeypatch.delenv("MKL_NUM_THREADS", raising=False)
  monkeypatch.setattr(settings, "OPENBLAS_NUM_THREADS", 7)

  _reload_wsgi_module()

  assert settings.OPENBLAS_NUM_THREADS == 7
  assert os.environ["OPENBLAS_NUM_THREADS"] == "7"
  assert os.environ["MKL_NUM_THREADS"] == "7"


def test_wsgi_preserves_openblas_threads_env_override(monkeypatch):
  monkeypatch.setenv("OPENBLAS_NUM_THREADS", "11")
  monkeypatch.delenv("MKL_NUM_THREADS", raising=False)
  monkeypatch.setattr(settings, "OPENBLAS_NUM_THREADS", 3)

  _reload_wsgi_module()

  assert os.environ["OPENBLAS_NUM_THREADS"] == "11"
  assert os.environ["MKL_NUM_THREADS"] == "3"


def test_wsgi_preserves_mkl_threads_env_override(monkeypatch):
  monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
  monkeypatch.setenv("MKL_NUM_THREADS", "9")
  monkeypatch.setattr(settings, "OPENBLAS_NUM_THREADS", 4)

  _reload_wsgi_module()

  assert os.environ["OPENBLAS_NUM_THREADS"] == "4"
  assert os.environ["MKL_NUM_THREADS"] == "9"

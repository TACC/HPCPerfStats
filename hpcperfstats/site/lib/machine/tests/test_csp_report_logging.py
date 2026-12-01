"""csp_report reads a bounded body and logs one rate-limited line per report."""

import json
import logging

import pytest
from django.test import RequestFactory, override_settings

from hpcperfstats.site.hpcperfstats_site import views

pytestmark = pytest.mark.machine_unit_mock

_LOGGER = "django.security.csp_report"


@pytest.fixture(autouse=True)
def _fresh_rate_limit(monkeypatch):
  monkeypatch.setattr(views, "_csp_log_limiter", views._LogRateLimiter())


def _post(body, content_type="application/csp-report", **extra):
  request = RequestFactory().post(
    "/csp-report/", data=body, content_type=content_type, **extra
  )
  return views.csp_report(request)


def _lines(caplog):
  return [r.getMessage() for r in caplog.records if r.name == _LOGGER]


def _legacy(directive="script-src-elem", blocked="https://evil.test/x.js?t=1"):
  return json.dumps(
    {
      "csp-report": {
        "document-uri": "https://site.test/machine/job/123?secret=tok#frag",
        "violated-directive": "script-src",
        "effective-directive": directive,
        "blocked-uri": blocked,
        "original-policy": "default-src 'none'; leak-marker-policy",
        "script-sample": "leak-marker-sample",
      }
    }
  )


def _reports_api(n=1):
  return json.dumps(
    [
      {
        "type": "csp-violation",
        "age": 1,
        "url": "https://site.test/pub/?q=leak-marker-url",
        "user_agent": "leak-marker-ua",
        "body": {
          "documentURL": "https://site.test/pub/dashboard?x=1",
          "effectiveDirective": "style-src-elem",
          "blockedURL": "inline",
          "sample": "leak-marker-sample",
        },
      }
    ]
    * n
  )


def test_legacy_csp_report_logs_directive_blocked_and_path(caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    response = _post(_legacy())
  assert response.status_code == 204
  assert response.content == b""
  assert _lines(caplog) == [
    "csp violation directive=script-src-elem "
    "blocked=https://evil.test/x.js document_path=/machine/job/123"
  ]


def test_reports_json_logs_one_line_per_csp_violation(caplog):
  body = json.loads(_reports_api(2))
  body.append({"type": "deprecation", "body": {"id": "leak-marker"}})
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    response = _post(json.dumps(body), "application/reports+json")
  assert response.status_code == 204
  assert (
    _lines(caplog)
    == [
      "csp violation directive=style-src-elem blocked=inline "
      "document_path=/pub/dashboard"
    ]
    * 2
  )


def test_no_query_strings_samples_or_other_fields_are_reflected(caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    _post(_legacy())
    _post(_reports_api(), "application/reports+json")
  text = "\n".join(_lines(caplog))
  for marker in ("leak-marker", "secret", "tok", "frag", "t=1", "?"):
    assert marker not in text


def test_hostile_field_values_cannot_inject_log_lines(caplog):
  body = _legacy(
    directive="script-src\nFAKE ERROR line", blocked="java\nscript:" + "a" * 999
  )
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    _post(body)
  (line,) = _lines(caplog)
  assert "\n" not in line and "FAKE" not in line
  assert "directive=invalid" in line
  blocked = line.split("blocked=")[1].split(" ")[0]
  assert len(blocked) <= views.CSP_REPORT_BLOCKED_URI_MAX_CHARS


def test_malformed_json_logs_malformed_and_returns_204(caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    response = _post(b'{"csp-report": {leak-marker')
  assert response.status_code == 204
  assert _lines(caplog) == ["csp report malformed"]


@pytest.mark.parametrize(
  "body", [b"[]", b'"str"', b'{"other": 1}', b"[1, 2]", b"\xff\xfe"]
)
def test_unrecognised_shapes_log_malformed(body, caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    assert _post(body).status_code == 204
  assert _lines(caplog) == ["csp report malformed"]


def test_oversized_declared_length_is_not_read(caplog, monkeypatch):
  request = RequestFactory().post(
    "/csp-report/",
    data=b"x" * (views.CSP_REPORT_MAX_BODY_BYTES + 1),
    content_type="application/csp-report",
  )
  read_sizes = []
  real_read = request.read
  monkeypatch.setattr(
    request, "read", lambda n=-1: read_sizes.append(n) or real_read(n)
  )
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    response = views.csp_report(request)
  assert response.status_code == 204
  assert read_sizes == []
  assert _lines(caplog) == ["csp report oversized"]


def test_oversized_body_without_length_reads_at_most_limit_plus_one(
  caplog, monkeypatch
):
  request = RequestFactory().post(
    "/csp-report/",
    data=b"x" * (views.CSP_REPORT_MAX_BODY_BYTES * 4),
    content_type="application/csp-report",
  )
  del request.META["CONTENT_LENGTH"]
  read_sizes = []
  real_read = request.read
  monkeypatch.setattr(
    request, "read", lambda n=-1: read_sizes.append(n) or real_read(n)
  )
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    assert views.csp_report(request).status_code == 204
  assert read_sizes == [views.CSP_REPORT_MAX_BODY_BYTES + 1]
  assert _lines(caplog) == ["csp report oversized"]


@override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=16)
def test_body_under_limit_parses_even_above_upload_memory_setting(caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    assert _post(_legacy()).status_code == 204
  assert len(_lines(caplog)) == 1


def test_log_lines_are_rate_limited_per_process(caplog, monkeypatch):
  now = [1000.0]
  monkeypatch.setattr(views.time, "monotonic", lambda: now[0])
  limit = views.CSP_REPORT_LOG_MAX_PER_WINDOW
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    for _ in range(limit + 5):
      assert _post(_legacy()).status_code == 204
    assert len(_lines(caplog)) == limit
    now[0] += views.CSP_REPORT_LOG_WINDOW_S
    _post(_legacy())
  lines = _lines(caplog)
  assert lines[limit] == "csp report log suppressed 5 lines in the last window"
  assert lines[limit + 1].startswith("csp violation ")
  assert len(lines) == limit + 2


def test_batched_reports_are_capped_per_request(caplog):
  with caplog.at_level(logging.WARNING, logger=_LOGGER):
    _post(_reports_api(50), "application/reports+json")
  assert len(_lines(caplog)) == views.CSP_REPORT_MAX_REPORTS_PER_REQUEST

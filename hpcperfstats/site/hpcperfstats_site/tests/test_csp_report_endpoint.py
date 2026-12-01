"""CSP report-uri endpoint: must accept browser POSTs without CSRF tokens."""

import pytest
from django.test import Client, override_settings


@pytest.mark.django_db(databases=[])
def test_csp_report_accepts_post_without_csrf_token():
  """Browsers do not send Django CSRF cookies with CSP violation reports."""
  client = Client(enforce_csrf_checks=True)
  response = client.post(
    "/csp-report/",
    data='{"csp-report":{"document-uri":"https://example.test"}}',
    content_type="application/csp-report",
  )
  assert response.status_code == 204


@pytest.mark.django_db(databases=[])
def test_csp_report_large_body_gets_204():
  client = Client(enforce_csrf_checks=True)
  huge = b'{"x":"' + (b"a" * 70000) + b'"}'
  response = client.post(
    "/csp-report/",
    data=huge,
    content_type="application/csp-report",
  )
  assert response.status_code == 204


@pytest.mark.django_db(databases=[])
@override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=1024)
def test_csp_report_body_over_upload_limit_gets_204_not_400():
  """The view reads at most CSP_REPORT_MAX_BODY_BYTES via request.read, never
  request.body, so Django's RequestDataTooBig (400 when the body exceeds
  DATA_UPLOAD_MAX_MEMORY_SIZE) cannot fire."""
  client = Client(enforce_csrf_checks=True)
  response = client.post(
    "/csp-report/",
    data=b"a" * 4096,
    content_type="application/csp-report",
  )
  assert response.status_code == 204

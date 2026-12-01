"""site_smoke redaction: no secret value survives into any written artifact."""

from __future__ import annotations

import io

import pytest

from hpcperfstats.tests.site_smoke_import import install_fake_stack, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import cli, report
from site_smoke.config import Secrets
from site_smoke.finding import Finding
from site_smoke.redact import REDACTED, redact
# isort: on

OPERATOR = "0123456789abcdef" * 4
SESSION = "sessionvalue7x9q2w"
TEST_KEY = "fedcba9876543210" * 4
MINTED = "a1b2c3d4" * 8
HEX_OTHER = "9" * 64


@pytest.mark.parametrize(
  ("text", "secret"),
  [
    (f"X-API-Key: {OPERATOR}", OPERATOR),
    (f"Authorization: Api-Key {SESSION}", SESSION),
    (f"Cookie: sessionid={SESSION}; csrftoken=tok123", SESSION),
    ("Set-Cookie: csrftoken=csrf999; Path=/", "csrf999"),
    ("/oauth_callback/?code=authcode77&state=st88", "authcode77"),
    ("/oauth_callback/?code=authcode77&state=st88", "st88"),
    ("token=x&access_token=at55&refresh_token=rt66", "at55"),
    ("token=x&access_token=at55&refresh_token=rt66", "rt66"),
    (f'{{"raw_key": "{TEST_KEY}"}}', TEST_KEY),
    ('{"sessionid": "s3cr3t"}', "s3cr3t"),
    (f"bare key {HEX_OTHER} in text", HEX_OTHER),
    ("Bearer bearertok1", "bearertok1"),
  ],
)
def test_patterns_remove_secret(text, secret):
  out = redact(text)
  assert secret not in out
  assert REDACTED in out


def test_known_values_removed_and_structures_recursed():
  secrets = Secrets(operator_key="short-op", sessionid=SESSION, test_key=None)
  value = {
    "msg": "used short-op and " + SESSION,
    "nested": [("short-op",), {"sessionid": "anything"}],
    "short-op": 1,
    "count": 3,
    "none": None,
  }
  out = redact(value, secrets)
  flat = repr(out)
  assert "short-op" not in flat and SESSION not in flat
  assert out["count"] == 3 and out["none"] is None
  assert out["nested"][1]["sessionid"] == REDACTED


def test_repro_placeholder_and_benign_text_survive():
  repro = 'curl -H "X-API-Key: $HPCPERFSTATS_API_KEY" https://h/api/jobs/'
  assert redact(repro) == repro
  assert redact("status_code=500 encode=1") == "status_code=500 encode=1"
  assert redact({"state": "ready"}) == {"state": "ready"}


def test_no_secret_in_any_written_artifact(tmp_path, monkeypatch):
  def leaky_check(ctx):
    print(f"debug {OPERATOR} {MINTED}")
    yield Finding(
      "LEAK-PROBE",
      "fail",
      "auth",
      "real-auth",
      message=f"key {OPERATOR} sid {SESSION} test {TEST_KEY} minted {MINTED}",
      url="https://stats.example/oauth_callback/?code=c0de&state=s7a7e",
      expected={"sessionid": SESSION, "X-API-Key": OPERATOR},
      actual=[f"Cookie: sessionid={SESSION}", MINTED],
      body_excerpt=f'{{"raw_key": "{MINTED}"}}',
      request_id="req-1",
      repro=f'curl -H "X-API-Key: {OPERATOR}" https://stats.example/',
      log_window={
        "since": "2026-11-30T15:00:00Z",
        "until": "2026-11-30T15:01:00Z",
      },
      db_queries=[{"sql": "SELECT 1", "params": [OPERATOR]}],
      truth={"api": SESSION},
    )

  install_fake_stack(monkeypatch, minted_key=MINTED, check_fn=leaky_check)
  err = io.StringIO()
  report_dir = tmp_path / "20261130T150000Z"
  cli.main(
    ["--base-url", "https://stats.example", "--report-dir", str(report_dir)],
    stdin=io.StringIO(
      f"OPERATOR_KEY {OPERATOR}\nSESSIONID {SESSION}\nTEST_KEY {TEST_KEY}\n"
      "END\n"
    ),
    stdout=io.StringIO(),
    stderr=err,
  )
  written = [p for p in report_dir.rglob("*") if p.is_file()]
  assert {p.name for p in written} >= {
    "report.json",
    "report.md",
    "log_windows.tsv",
  }
  for secret in (OPERATOR, SESSION, TEST_KEY, MINTED, "c0de", "s7a7e"):
    for path in written:
      assert secret not in path.read_text(), (secret, path.name)
  assert "debug" in err.getvalue()
  assert OPERATOR not in err.getvalue() and MINTED not in err.getvalue()


def test_ctx_log_redacts_stderr(tmp_path):
  ctx = make_ctx(tmp_path, secrets=Secrets(operator_key="op-plain"))
  ctx.minted_key = "minted-plain"
  ctx.log("op-plain minted-plain")
  assert "op-plain" not in ctx.stderr.getvalue()
  assert "minted-plain" not in ctx.stderr.getvalue()


def test_report_redacts_without_cli(tmp_path):
  ctx = make_ctx(tmp_path, secrets=Secrets(test_key="plain-test-key"))
  ctx.emit(Finding("X", "warn", "api", "edge", message="plain-test-key"))
  path = report.write_report(ctx)
  assert "plain-test-key" not in path.read_text()
  assert '"key_prefix": "plain-te"' in path.read_text()


def test_page_state_attributes_are_not_mistaken_for_oauth_state():
  text = "main[data-page-state=error] plot data-plot-state=rendered"
  assert redact(text) == text

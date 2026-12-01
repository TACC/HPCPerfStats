"""The compose proxy TLS fixture must verify strictly for the test hostname.

The site smoke self-test keeps TLS verification on (``--ca-file``) against
``https://servername.domain.edu`` through the compose proxy alias, so the
fixture certificate needs that SAN plus the extensions Python's
``VERIFY_X509_STRICT`` default demands, and the committed test overlay
example must carry the alias.
"""

from __future__ import annotations

import socket
import ssl
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SSL_DIR = ROOT / "tests" / "fixtures" / "proxy-ssl"
OVERLAY_EXAMPLE = ROOT / "tests" / "docker-compose.test-overlay.yaml.example"
TEST_HOST = "servername.domain.edu"


def _handshake(server_hostname: str) -> dict:
  """Serve the fixture on loopback and verify it strictly as a client."""
  server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  server_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  server_ctx.load_cert_chain(SSL_DIR / "fullchain.pem", SSL_DIR / "privkey.pem")
  listener = socket.socket()
  listener.bind(("127.0.0.1", 0))
  listener.listen()
  port = listener.getsockname()[1]

  def serve() -> None:
    conn, _ = listener.accept()
    try:
      server_ctx.wrap_socket(conn, server_side=True).recv(1)
    except ssl.SSLError, OSError:
      pass
    finally:
      conn.close()

  thread = threading.Thread(target=serve, daemon=True)
  thread.start()
  client_ctx = ssl.create_default_context(cafile=str(SSL_DIR / "fullchain.pem"))
  client_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  assert client_ctx.verify_flags & ssl.VERIFY_X509_STRICT
  try:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
      with client_ctx.wrap_socket(raw, server_hostname=server_hostname) as tls:
        return tls.getpeercert()
  finally:
    thread.join(timeout=10)
    listener.close()


def test_fixture_verifies_strictly_for_the_test_hostname():
  cert = _handshake(TEST_HOST)
  assert ("DNS", TEST_HOST) in cert["subjectAltName"]


def test_fixture_rejects_a_hostname_outside_its_sans():
  with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
    _handshake("not-in-the-fixture.example")


def test_overlay_example_aliases_the_proxy_as_the_test_hostname():
  text = OVERLAY_EXAMPLE.read_text()
  proxy = text.split("\n  proxy:\n", 1)[1].split("\n  # PostgreSQL 18 db", 1)[0]
  assert f"aliases:\n          - {TEST_HOST}" in proxy

"""A sealed archive with bytes after the tar end-of-archive marker is readable.

GNU ``tar tf -`` exits 0 once it parses the end-of-archive marker and closes
the pipe, so ``zstd -d -c``, still writing a tail larger than the pipe
buffer, dies of SIGPIPE (``PIPESTATUS 141 0``).
``_tar_readable_via_decompress_tar_pipe`` required zstd rc 0, so
``verify_tar_archive_readable`` called such an archive unreadable (corrupt).
The integrity sweep had the same defect in ``_gnu_tvf_pipeline_rc``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  zstd_cli,
)

pytestmark = pytest.mark.skipif(
  shutil.which("zstd") is None, reason="zstd CLI required"
)


def _zst(tmp_path, tail: bytes) -> str:
  """Write a one-member tar plus ``tail``, compressed to ``.tar.zst``."""
  inner = tmp_path / "raw"
  inner.write_text("1796184598 job1 c642-002\n")
  tar_path = tmp_path / "2026-12-01.tar"
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="c642-002/1796184598")
  with open(tar_path, "ab") as fh:
    fh.write(tail)
  zst = str(tmp_path / "2026-12-01.tar.zst")
  subprocess.run(["zstd", "-q", "-f", str(tar_path), "-o", zst], check=True)
  os.remove(tar_path)
  return zst


@pytest.mark.parametrize(
  "tail", [b"\0" * (2 << 20), os.urandom(2 << 20)], ids=["zeros", "garbage"]
)
def test_trailing_bytes_after_eoa_are_readable(tmp_path, tail):
  """tar rc 0 + zstd SIGPIPE is a complete read, not a corrupt archive."""
  zst = _zst(tmp_path, tail)
  assert zstd_cli.zstd_compressed_archive_pipe_readable(zst, 1)
  assert ah.verify_tar_archive_readable(zst)


def test_truncated_or_garbled_zst_stays_unreadable(tmp_path):
  """A frame cut or corrupted before the end-of-archive marker is unreadable.

  Bytes after the marker are never read, so damage there (like the tail
  itself) does not make the members unreadable.
  """
  zst = _zst(tmp_path, b"")
  data = open(zst, "rb").read()
  truncated = tmp_path / "short.tar.zst"
  truncated.write_bytes(data[: len(data) // 2])
  garbled = tmp_path / "garbled.tar.zst"
  garbled.write_bytes(data[:16] + b"\xff" * 64 + data[80:])
  for path in (truncated, garbled):
    assert not zstd_cli.zstd_compressed_archive_pipe_readable(str(path), 1)
    assert not ah.verify_tar_archive_readable(str(path))


def test_pipeline_rc_fold_is_shared():
  """One fold rule for the sweep listing and the readability pipe."""
  assert ah._gnu_tvf_pipeline_rc is zstd_cli._gnu_tvf_pipeline_rc

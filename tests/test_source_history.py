from __future__ import annotations

import hashlib
import io
import stat
import unittest
import zipfile

from lottery.source_history import (
    SourceHistoryError,
    sha256,
    verify_event_chain,
    verify_prefix_extension,
    verify_zip_bytes,
)
from lottery.subset_model.artifact import canonicalize


def event(event_id: str, previous: str, occurred: str = "2026-12-01T00:00:00+00:00") -> tuple[bytes, str]:
    body = {
        "schema": "lottery.experiment-event/v1",
        "event_id": event_id,
        "event_type": "trial_started",
        "occurred_at_utc": occurred,
        "actor": "test",
        "experiment_id": "a" * 64,
        "attempt_id": event_id,
        "config_sha256": "b" * 64,
        "prev_event_hash": previous,
    }
    digest = sha256(canonicalize(body))
    return canonicalize({**body, "event_hash": digest}) + b"\n", digest


class SourceHistoryVerificationTests(unittest.TestCase):
    def test_verifies_canonical_hash_chained_jsonl(self):
        first, head = event("one", "0" * 64)
        second, _ = event("two", head)
        result = verify_event_chain(first + second)
        self.assertEqual(result["event_count"], 2)
        self.assertEqual(result["event_types"], {"trial_started": 2})

    def test_rejects_tampered_event_and_noncanonical_json(self):
        raw, _ = event("one", "0" * 64)
        with self.assertRaisesRegex(SourceHistoryError, "hash chain"):
            verify_event_chain(raw.replace(b'"actor":"test"', b'"actor":"evil"'))
        with self.assertRaises(SourceHistoryError):
            verify_event_chain(raw.replace(b'{"actor"', b'{ "actor"', 1))

    def test_rejects_duplicate_event_ids_and_non_utc_timestamps(self):
        first, head = event("same", "0" * 64)
        duplicate, _ = event("same", head)
        with self.assertRaisesRegex(SourceHistoryError, "duplicate"):
            verify_event_chain(first + duplicate)
        bad, _ = event("bad-time", "0" * 64, "2026-12-01T00:00:00+08:00")
        with self.assertRaisesRegex(SourceHistoryError, "UTC"):
            verify_event_chain(bad)

    def test_prefix_extension_is_byte_exact(self):
        first, head = event("one", "0" * 64)
        second, _ = event("two", head)
        result = verify_prefix_extension(first, first + second)
        self.assertEqual(result["added_event_count"], 1)
        with self.assertRaisesRegex(SourceHistoryError, "prefix"):
            verify_prefix_extension(first, second)

    def test_zip_digest_length_and_member_content(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("registry/events.jsonl", b"immutable")
        raw = stream.getvalue()
        result = verify_zip_bytes(
            raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
        )
        self.assertEqual(result["registry/events.jsonl"], b"immutable")
        with self.assertRaisesRegex(SourceHistoryError, "mismatch"):
            verify_zip_bytes(raw, expected_sha256="0" * 64, expected_byte_length=len(raw))

    def test_zip_rejects_traversal_and_duplicate_paths(self):
        for names in (("../escape", "safe"), ("same", "same")):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                for name in names:
                    archive.writestr(name, b"x")
            raw = stream.getvalue()
            with self.assertRaises(SourceHistoryError):
                verify_zip_bytes(
                    raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
                )

    def test_zip_rejects_symlinks(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "target")
        raw = stream.getvalue()
        with self.assertRaisesRegex(SourceHistoryError, "symlink"):
            verify_zip_bytes(
                raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
            )


if __name__ == "__main__":
    unittest.main()

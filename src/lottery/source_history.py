"""Independent verification primitives for immutable cross-branch registry history.

This module is deliberately side-effect free: it never imports history, writes
registry events, repairs artifacts, or executes an evaluator.
"""
from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from .subset_model.artifact import canonicalize, parse_json_strict, ArtifactValidationError


class SourceHistoryError(ValueError):
    """Raised when source-history bytes or their declared identity are invalid."""


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def verify_zip_bytes(
    raw: bytes,
    *,
    expected_sha256: str,
    expected_byte_length: int,
    max_members: int = 10_000,
    max_uncompressed_bytes: int = 1_073_741_824,
) -> dict[str, bytes]:
    """Verify transport identity and safely extract a bounded ZIP in memory."""
    if not isinstance(raw, bytes):
        raise TypeError("artifact ZIP must be bytes")
    if not re.fullmatch(r"[0-9a-f]{64}", str(expected_sha256)):
        raise SourceHistoryError("expected ZIP SHA-256 is malformed")
    if type(expected_byte_length) is not int or expected_byte_length < 0:
        raise SourceHistoryError("expected ZIP byte length must be a non-negative integer")
    if len(raw) != expected_byte_length or sha256(raw) != expected_sha256:
        raise SourceHistoryError("artifact ZIP byte length or SHA-256 mismatch")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise SourceHistoryError("artifact is not a valid ZIP archive") from exc

    result: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > max_members:
            raise SourceHistoryError("artifact ZIP exceeds the member-count limit")
        for info in infos:
            name = info.filename
            if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
                raise SourceHistoryError("artifact ZIP contains an invalid member path")
            path = PurePosixPath(name)
            if (path.is_absolute() or any(part in ("", ".", "..") for part in path.parts)
                    or (path.parts and ":" in path.parts[0])):
                raise SourceHistoryError("artifact ZIP contains an unsafe member path")
            normalized = path.as_posix().rstrip("/")
            if not normalized:
                raise SourceHistoryError("artifact ZIP contains an empty member path")
            if normalized in seen:
                raise SourceHistoryError("artifact ZIP contains duplicate member paths")
            seen.add(normalized)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise SourceHistoryError("artifact ZIP symlinks are forbidden")
            if info.flag_bits & 0x1:
                raise SourceHistoryError("encrypted ZIP members are forbidden")
            if info.is_dir():
                continue
            total += info.file_size
            if total > max_uncompressed_bytes:
                raise SourceHistoryError("artifact ZIP exceeds the uncompressed-size limit")
            try:
                payload = archive.read(info)
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                raise SourceHistoryError("artifact ZIP member failed integrity validation") from exc
            if len(payload) != info.file_size:
                raise SourceHistoryError("artifact ZIP member length mismatch")
            result[normalized] = payload
    return result


def verify_event_chain(raw: bytes) -> dict[str, Any]:
    """Verify canonical JSONL bytes, unique IDs, UTC timestamps and hash links."""
    if not isinstance(raw, bytes):
        raise TypeError("source event log must be bytes")
    if raw and not raw.endswith(b"\n"):
        raise SourceHistoryError("source event log must end with exactly one newline")
    lines = raw.splitlines()
    previous = "0" * 64
    seen: set[str] = set()
    event_types: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        if not line:
            raise SourceHistoryError(f"source event log contains an empty line at {number}")
        try:
            event = parse_json_strict(line)
        except ArtifactValidationError as exc:
            raise SourceHistoryError(f"source event line {number} is invalid JSON") from exc
        if not isinstance(event, dict) or canonicalize(event) != line:
            raise SourceHistoryError(f"source event line {number} is not canonical JSON")
        event_id = event.get("event_id")
        if (event.get("schema") != "lottery.experiment-event/v1"
                or not isinstance(event_id, str) or not event_id or event_id in seen):
            raise SourceHistoryError(f"source event line {number} has an invalid or duplicate identity")
        if event.get("prev_event_hash") != previous:
            raise SourceHistoryError(f"source event hash chain failed at line {number}")
        event_hash = event.get("event_hash")
        body = {key: value for key, value in event.items() if key != "event_hash"}
        if not isinstance(event_hash, str) or sha256(canonicalize(body)) != event_hash:
            raise SourceHistoryError(f"source event hash chain failed at line {number}")
        timestamp = event.get("occurred_at_utc")
        try:
            parsed = datetime.fromisoformat(timestamp)
        except (TypeError, ValueError) as exc:
            raise SourceHistoryError(f"source event timestamp is invalid at line {number}") from exc
        if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
            raise SourceHistoryError(f"source event timestamp is not explicit UTC at line {number}")
        event_type = event.get("event_type")
        if not isinstance(event_type, str) or not event_type:
            raise SourceHistoryError(f"source event type is invalid at line {number}")
        seen.add(event_id)
        event_types[event_type] = event_types.get(event_type, 0) + 1
        previous = event_hash
    return {
        "event_count": len(lines),
        "event_types": dict(sorted(event_types.items())),
        "head_event_hash": previous,
        "events_sha256": sha256(raw),
        "byte_length": len(raw),
    }


def verify_prefix_extension(prefix: bytes, extended: bytes) -> dict[str, Any]:
    """Require byte-identical append-only extension, then independently verify both."""
    first = verify_event_chain(prefix)
    second = verify_event_chain(extended)
    if len(extended) < len(prefix) or not extended.startswith(prefix):
        raise SourceHistoryError("source event history is not a byte-identical prefix extension")
    if prefix and len(extended) > len(prefix) and not extended[len(prefix):].startswith(b"{"):
        raise SourceHistoryError("source event extension does not begin at a JSONL record boundary")
    return {"prefix": first, "extended": second, "added_event_count": second["event_count"] - first["event_count"]}

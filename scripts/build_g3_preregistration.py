"""Build an immutable LOT-055 preregistration projection from a verified LOT-064 v2 registry entry."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import tempfile
from typing import Any

from lottery.g3_protocol import project_registered_lot055_preregistration
from lottery.subset_model.artifact import canonicalize


class G3PreregistrationBuildError(ValueError):
    """Raised when a preregistration projection cannot be safely materialized."""


def build_g3_preregistration(
    *, registry_root: Path, experiment_id: str, output_path: Path,
) -> dict[str, Any]:
    projection = project_registered_lot055_preregistration(
        str(registry_root), experiment_id,
    )
    raw = canonicalize(projection) + b"\n"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.is_symlink():
        raise G3PreregistrationBuildError("preregistration output must not be a symlink")
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent,
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, output_path)
        except FileExistsError:
            if output_path.is_symlink() or output_path.read_bytes() != raw:
                raise G3PreregistrationBuildError(
                    "existing preregistration output differs from the verified immutable projection"
                )
        if hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(output_path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return projection


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry-root", type=Path, required=True)
    parser.add_argument("--experiment-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build_g3_preregistration(
        registry_root=args.registry_root,
        experiment_id=args.experiment_id,
        output_path=args.output,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

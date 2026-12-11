"""Lossless LOT-064 v2 to LOT-055 preregistration projection.

The projection is a deterministic view of an immutable, content-addressed
registry specification. It never fills protocol fields from run outputs.
"""
from __future__ import annotations

import hashlib
from typing import Any

from .experiment_registry import (
    EXPERIMENT_SCHEMA_V2,
    ExperimentRegistryError,
    _validate_spec,
)
from .subset_model.artifact import canonicalize


class G3ProtocolError(ValueError):
    """Raised when a LOT-064 spec cannot produce an exact LOT-055 projection."""


def project_lot055_preregistration(spec: dict[str, Any]) -> dict[str, Any]:
    """Derive the closed LOT-055 receipt only from a valid prospective LOT-064 v2 spec."""
    if not isinstance(spec, dict) or spec.get("schema") != EXPERIMENT_SCHEMA_V2:
        raise G3ProtocolError("LOT-055 projection requires a LOT-064 preregistration/v2 spec")
    try:
        _validate_spec(spec)
    except (ExperimentRegistryError, KeyError, TypeError, ValueError) as exc:
        raise G3ProtocolError("LOT-064 v2 specification is not a valid prospective LOT-055 registration") from exc

    protocol = spec["lot055_protocol"]
    experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
    return {
        "schema": "lottery.g3-preregistration/v1",
        "protocol_id": protocol["protocol_id"],
        "experiment_id": experiment_id,
        "experiment_class": spec["experiment_class"],
        "outcomes_observed_at_registration": spec["outcomes_observed"],
        "snapshot_sha256": protocol["snapshot_sha256"],
        "target_manifest_sha256": protocol["target_manifest_sha256"],
        "model_ids": dict(protocol["model_ids"]),
        "bootstrap_replicates": protocol["bootstrap_replicates"],
        "block_length": protocol["block_length"],
        "bootstrap_seed": protocol["bootstrap_seed"],
        "bootstrap_seeds_by_zone": dict(protocol["bootstrap_seeds_by_zone"]),
        "bootstrap_seeds_by_zone_and_comparison": {
            zone: dict(seeds)
            for zone, seeds in protocol["bootstrap_seeds_by_zone_and_comparison"].items()
        },
        "multiplicity_family": list(protocol["multiplicity_family"]),
        "alpha": protocol["alpha"],
        "calibration_method": protocol["calibration_method"],
        "calibration_tolerance": protocol["calibration_tolerance"],
        "holdout_accessed": protocol["holdout_accessed"],
    }


def verify_lot055_preregistration_projection(
    spec: dict[str, Any], projection: dict[str, Any],
) -> None:
    """Reject any projection not byte-semantically identical to the frozen spec view."""
    expected = project_lot055_preregistration(spec)
    if not isinstance(projection, dict) or set(projection) != set(expected):
        raise G3ProtocolError("LOT-055 preregistration projection fields do not match the closed contract")
    if projection != expected:
        raise G3ProtocolError("LOT-055 preregistration projection differs from immutable LOT-064 spec")

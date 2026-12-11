from __future__ import annotations

import copy
import hashlib
import unittest

from lottery.execution_context import execution_context_from_env
from lottery.experiment_registry import EXPERIMENT_SCHEMA_V2, _execution_binding_expectations
from lottery.subset_model.artifact import canonicalize
from lottery.subset_model.rolling_origin_ledger import (
    MODEL_ORDER,
    _normalize_experiment_binding,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def actions_context():
    repository = "Be90nia/Lottery"
    workflow_path = ".github/workflows/subset-research.yml"
    commit = "a" * 40
    ref = "refs/heads/feat/lot-064-g3-runtime-binding-isolated"
    env = {
        "GITHUB_REPOSITORY": repository,
        "GITHUB_REPOSITORY_ID": "1461523125",
        "LOTTERY_WORKFLOW_ID": "423307604",
        "GITHUB_WORKFLOW_REF": f"{repository}/{workflow_path}@{ref}",
        "GITHUB_RUN_ID": "48770000000",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_JOB": "run-evaluation",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": ref,
        "GITHUB_SHA": commit,
        "GITHUB_ACTOR": "research-operator",
    }
    return execution_context_from_env(
        env,
        checked_out_sha=commit,
        expected_repository=repository,
        expected_repository_id="1461523125",
        expected_workflow_id=423307604,
        expected_workflow_path=workflow_path,
    )


def confirmatory_binding():
    config = {
        "zones": ["front", "back"],
        "model_order": list(MODEL_ORDER),
        "target_manifest_sha256": digest("targets"),
        "approval_disposition": "protected_approval",
        "approval_disposition_reason": "Protected pre-execution approval receipt verified.",
        "legacy_parent_issue_url": None,
        "legacy_child_registration_comment_url": None,
        "legacy_child_registration_comment_sha256": None,
        "parent_lineage_disposition": "new_confirmatory_root",
    }
    experiment_id = digest("confirmatory-experiment")
    return {
        "schema": "lottery.experiment-run-binding/v2",
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "experiment_class": "confirmatory",
        "approval_sha256": digest("approval-receipt"),
        "approval_required": True,
        "approval_disposition": "protected_approval",
        "approval_disposition_reason": config["approval_disposition_reason"],
        "legacy_parent_issue_url": None,
        "legacy_child_registration_comment_url": None,
        "legacy_child_registration_comment_sha256": None,
        "parent_lineage_disposition": "new_confirmatory_root",
        "lot055_protocol_sha256": digest("lot055-protocol"),
        "trial_id": hashlib.sha256(canonicalize(config)).hexdigest(),
        "trial_config": config,
        "attempt_id": "confirmatory-attempt-001",
        "execution_context": actions_context(),
    }


class ConfirmatoryRunBindingV2Tests(unittest.TestCase):
    def test_confirmatory_binding_v2_normalizes_and_preserves_protocol_digest(self):
        binding = confirmatory_binding()
        normalized = _normalize_experiment_binding(binding)
        self.assertEqual(normalized["schema"], "lottery.experiment-run-binding/v2")
        self.assertEqual(normalized["lot055_protocol_sha256"], binding["lot055_protocol_sha256"])
        self.assertEqual(normalized["execution_id"], binding["execution_context"]["execution_id"])


    def test_registry_replay_expectations_bind_v2_protocol_digest(self):
        binding = confirmatory_binding()
        protocol = {
            "schema": "lottery.g3-protocol-contract/v1",
            "protocol_id": "LOT-055-v1",
        }
        spec = {
            "schema": EXPERIMENT_SCHEMA_V2,
            "experiment_class": "confirmatory",
            "trial_plan": [binding["trial_config"]],
            "target_draw_ids": ["26131", "26132"],
            "target_manifest_sha256": binding["trial_config"]["target_manifest_sha256"],
            "lot055_protocol": protocol,
        }
        experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
        experiment = {
            "registration": {
                "spec": spec,
                "spec_sha256": experiment_id,
            },
        }
        attempt = {
            "config_sha256": binding["trial_id"],
            "execution_context": binding["execution_context"],
            "approval_sha256": binding["approval_sha256"],
        }
        expected = _execution_binding_expectations(
            experiment_id,
            experiment,
            attempt,
            binding["attempt_id"],
            binding["execution_context"]["execution_id"],
        )
        self.assertEqual(expected["schema"], "lottery.experiment-run-binding/v2")
        self.assertEqual(
            expected["lot055_protocol_sha256"],
            hashlib.sha256(canonicalize(protocol)).hexdigest(),
        )
        self.assertTrue(expected["approval_required"])
        self.assertEqual(expected["approval_disposition"], "protected_approval")

    def test_confirmatory_binding_v2_rejects_each_unbound_or_unsafe_field(self):
        mutations = (
            ("class", lambda b: b.update(experiment_class="exploratory")),
            ("approval_required", lambda b: b.update(approval_required=False)),
            ("approval_missing", lambda b: b.update(approval_sha256=None)),
            ("approval_disposition", lambda b: b.update(approval_disposition="not_required_exploratory")),
            ("protocol_digest", lambda b: b.update(lot055_protocol_sha256="x" * 64)),
            ("legacy_parent", lambda b: b.update(legacy_parent_issue_url="https://example.invalid")),
            ("lineage", lambda b: b.update(parent_lineage_disposition="legacy_child")),
            ("trial_zones", lambda b: b["trial_config"].update(zones=["front"])),
            ("trial_models", lambda b: b["trial_config"].update(model_order=["uniform"])),
            ("target_digest", lambda b: b["trial_config"].update(target_manifest_sha256="bad")),
            ("unknown_field", lambda b: b.update(unreviewed=True)),
        )
        for label, mutate in mutations:
            with self.subTest(field=label):
                binding = copy.deepcopy(confirmatory_binding())
                mutate(binding)
                if "trial_config" in binding:
                    binding["trial_id"] = hashlib.sha256(canonicalize(binding["trial_config"])).hexdigest()
                with self.assertRaises(ValueError):
                    _normalize_experiment_binding(binding)

    def test_v1_exploratory_binding_remains_compatible(self):
        context = actions_context()
        config = {
            "approval_disposition": "not_required_exploratory",
            "approval_disposition_reason": "Historical post-outcome child registration.",
            "legacy_parent_issue_url": "https://github.com/Be90nia/Lottery/issues/18",
            "legacy_child_registration_comment_url": "https://github.com/Be90nia/Lottery/issues/27#issuecomment-7028060751",
            "legacy_child_registration_comment_sha256": digest("legacy-comment"),
            "parent_lineage_disposition": "exploratory_child",
        }
        experiment_id = digest("legacy-experiment")
        binding = {
            "experiment_id": experiment_id,
            "spec_sha256": experiment_id,
            "experiment_class": "exploratory",
            "approval_sha256": None,
            "approval_required": False,
            "approval_disposition": config["approval_disposition"],
            "approval_disposition_reason": config["approval_disposition_reason"],
            "legacy_parent_issue_url": config["legacy_parent_issue_url"],
            "legacy_child_registration_comment_url": config["legacy_child_registration_comment_url"],
            "legacy_child_registration_comment_sha256": config["legacy_child_registration_comment_sha256"],
            "parent_lineage_disposition": config["parent_lineage_disposition"],
            "trial_config": config,
            "trial_id": hashlib.sha256(canonicalize(config)).hexdigest(),
            "attempt_id": "legacy-attempt-001",
            "execution_context": context,
        }
        normalized = _normalize_experiment_binding(binding)
        self.assertNotIn("schema", normalized)
        self.assertEqual(normalized["execution_id"], context["execution_id"])


if __name__ == "__main__":
    unittest.main()

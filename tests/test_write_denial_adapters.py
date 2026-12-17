"""Each profile adapter builds valid policies for its real operator identity."""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import yaml

from sieve_tool.faults.write_denial import policy_manifests

ROOT = Path(__file__).resolve().parents[1]
PROFILES = [
    "cloudnative-pg",
    "opentelemetry-operator",
    "cert-manager",
    "keda",
    "prometheus-operator",
    "external-secrets",
    "argo-rollouts",
    "helm-controller",
    "kustomize-controller",
]


def load_adapter(profile):
    directory = ROOT / "controllers" / profile / "workloads"
    sys.path.insert(0, str(directory))
    saved = {
        name: sys.modules.pop(name) for name in ("workload",) if name in sys.modules
    }
    try:
        spec = spec_from_file_location(
            f"{profile}_denial_target", directory / "denial_target.py"
        )
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.ADAPTER
    finally:
        sys.path.remove(str(directory))
        sys.modules.pop("workload", None)
        sys.modules.update(saved)


def deployments(profile):
    path = ROOT / "controllers" / profile / "deploy" / "operator.yaml"
    return [
        document
        for document in yaml.safe_load_all(path.read_text())
        if document and document.get("kind") == "Deployment"
    ]


@pytest.mark.parametrize("profile", PROFILES)
def test_adapter_matches_the_deployed_operator(profile):
    adapter = load_adapter(profile)
    deployment = next(
        d
        for d in deployments(profile)
        if d["metadata"]["name"] == adapter.operator.deployment
    )
    pod = deployment["spec"]["template"]["spec"]
    namespace = deployment["metadata"].get("namespace", "default")
    assert adapter.operator.namespace == namespace
    assert adapter.operator_username == (
        f"system:serviceaccount:{namespace}:{pod['serviceAccountName']}"
    )
    assert adapter.operator.container in [c["name"] for c in pod["containers"]]


@pytest.mark.parametrize("profile", PROFILES)
def test_adapter_cases_build_policies(profile):
    adapter = load_adapter(profile)
    cases = adapter.cases()
    assert cases
    assert len({case.case_id for case in cases}) == len(cases)
    assert adapter.catalog_case in {case.case_id for case in cases}
    for case in cases:
        policy, binding = policy_manifests(case, adapter.operator_username, "Deny")
        assert binding["spec"]["validationActions"] == ["Deny"]
        assert policy["metadata"]["name"] == case.policy_name


class EmptyApi:
    """Every object is missing."""

    def get(self, kind, name, namespace=None):
        return None


# argo-rollouts and helm-controller describe through their workloads' observe(),
# which calls kubectl directly.
@pytest.mark.parametrize(
    "profile", [p for p in PROFILES if p not in ("argo-rollouts", "helm-controller")]
)
def test_describe_handles_missing_children(profile):
    adapter = load_adapter(profile)
    for case in adapter.cases():
        view = adapter.describe(case, EmptyApi())
        assert isinstance(view, dict) and view

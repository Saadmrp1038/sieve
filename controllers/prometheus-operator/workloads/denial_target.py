"""prometheus-operator adapter for write-denial cases.

The parent is a one-replica Prometheus. The operator creates and updates its
StatefulSet. Reconciled is the parent condition that claims the operator's
writes succeeded; Available can stay true while the old pod runs.
"""

from typing import Any

from workload import (
    NAMESPACE,
    PARENT,
    POD,
    STATEFULSET,
    condition_true,
    pod_ready,
    prometheus_manifest,
    statefulset_ready,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.testing.write_denial import OperatorRef

NEW_RETENTION = "20m"
RULE = {
    "group": "apps",
    "version": "v1",
    "resource": "statefulsets",
    "namespace": NAMESPACE,
    "name": STATEFULSET,
}


def update_case(case_id: str, reason: str) -> DenialCase:
    return DenialCase.model_validate(
        {
            "case_id": case_id,
            "kind": "update",
            "description": (
                f"The StatefulSet update after a retention change is denied "
                f"with reason {reason}."
            ),
            "rules": [{**RULE, "operations": ["UPDATE"]}],
            "probe": {"operation": "UPDATE", "name": STATEFULSET},
            "required": True,
            "reason": reason,
        }
    )


CASES = [
    DenialCase.model_validate(
        {
            "case_id": "statefulset-create",
            "kind": "create-at-start",
            "description": "The StatefulSet cannot be created for a new Prometheus.",
            "rules": [{**RULE, "operations": ["CREATE"]}],
            "probe": {
                "operation": "CREATE",
                "name": STATEFULSET,
                "manifest": {
                    "apiVersion": "apps/v1",
                    "kind": "StatefulSet",
                    "metadata": {"name": STATEFULSET, "namespace": NAMESPACE},
                    "spec": {
                        "serviceName": "prometheus-operated",
                        "selector": {"matchLabels": {"sieve": "probe"}},
                        "template": {
                            "metadata": {"labels": {"sieve": "probe"}},
                            "spec": {
                                "containers": [
                                    {
                                        "name": "probe",
                                        "image": "registry.k8s.io/pause:3.10.1",
                                    }
                                ]
                            },
                        },
                    },
                },
            },
            "required": True,
        }
    ),
    update_case("statefulset-update", "Invalid"),
    update_case("statefulset-update-forbidden", "Forbidden"),
]


def retention(statefulset: dict[str, Any] | None) -> str | None:
    containers = (
        (statefulset or {}).get("spec", {}).get("template", {}).get("spec", {})
    ).get("containers") or []
    for container in containers:
        if container.get("name") == "prometheus":
            for argument in container.get("args") or []:
                if argument.startswith("--storage.tsdb.retention.time="):
                    return str(argument.partition("=")[2])
    return None


class PrometheusAdapter:
    operator_username = "system:serviceaccount:default:prometheus-operator"
    operator = OperatorRef(
        namespace=NAMESPACE,
        deployment="prometheus-operator",
        container="prometheus-operator",
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "statefulset-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        return None

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(prometheus_manifest())

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "prometheuses.monitoring.coreos.com", PARENT, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return condition_true(parent, "Reconciled")

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        parent = self.parent(case, api)
        return (
            condition_true(parent, "Reconciled")
            and condition_true(parent, "Available")
            and statefulset_ready(api.get("statefulset", STATEFULSET, NAMESPACE))
            and pod_ready(api.get("pod", POD, NAMESPACE))
        )

    def trigger(self, case: DenialCase, api: Any) -> None:
        manifest = prometheus_manifest()
        manifest["spec"]["retention"] = NEW_RETENTION
        api.apply(manifest)

    def healthy(self, case: DenialCase, api: Any) -> bool:
        expected = NEW_RETENTION if case.kind == "update" else "15m"
        return self.baseline_ready(case, api) and (
            retention(api.get("statefulset", STATEFULSET, NAMESPACE)) == expected
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        statefulset = api.get("statefulset", STATEFULSET, NAMESPACE)
        return {
            "statefulset": statefulset is not None,
            "statefulsetUID": (statefulset or {}).get("metadata", {}).get("uid"),
            "retention": retention(statefulset),
            "podReady": pod_ready(api.get("pod", POD, NAMESPACE)),
        }


ADAPTER = PrometheusAdapter()

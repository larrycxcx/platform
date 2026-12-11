"""Tests for check_app_layer.py. Run with ``python3 -m unittest discover -s tools``."""

from __future__ import annotations

import copy
import io
import re
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_app_layer as checker  # noqa: E402
import yaml  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NS = "demo"

POD_SPEC: dict[str, Any] = {
    "automountServiceAccountToken": False,
    "enableServiceLinks": False,
    "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
    "containers": [
        {
            "name": "web",
            "image": "localhost:5005/demo:abc1234",
            "resources": {
                "requests": {"cpu": "20m", "memory": "32Mi"},
                "limits": {"cpu": "120m", "memory": "128Mi"},
            },
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
            },
        }
    ],
}


def valid_layer() -> list[dict[str, Any]]:
    """A small application layer that follows every rule."""
    meta = {"namespace": NS}
    return [
        {
            "kind": "Namespace",
            "metadata": {
                "name": NS,
                "labels": {
                    "gateway-access": "true",
                    "pod-security.kubernetes.io/enforce": "restricted",
                },
            },
        },
        {"kind": "ResourceQuota", "metadata": {"name": NS, **meta}, "spec": {}},
        {"kind": "LimitRange", "metadata": {"name": "defaults", **meta}, "spec": {}},
        {
            "kind": "Deployment",
            "metadata": {"name": "web", **meta},
            "spec": {"template": {"spec": copy.deepcopy(POD_SPEC)}},
        },
        {"kind": "Service", "metadata": {"name": "web", **meta}, "spec": {"ports": [{"port": 80}]}},
        {
            "kind": "HTTPRoute",
            "metadata": {"name": "web", **meta},
            "spec": {
                "parentRefs": [{"name": "public", "namespace": "gateway"}],
                "hostnames": ["demo.localhost"],
                "rules": [{"backendRefs": [{"name": "web", "port": 80}]}],
            },
        },
        {
            "kind": "SecurityPolicy",
            "metadata": {"name": "login", **meta},
            "spec": {
                "targetRefs": [
                    {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "web"}
                ],
                "basicAuth": {"users": {"name": "basic-auth"}},
            },
        },
    ]


def find(docs: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    return next(d for d in docs if d["kind"] == kind)


def container(docs: list[dict[str, Any]]) -> dict[str, Any]:
    return find(docs, "Deployment")["spec"]["template"]["spec"]["containers"][0]


class CheckTestCase(unittest.TestCase):
    def assertViolation(self, docs: list[dict[str, Any]], fragment: str, **kwargs: Any) -> None:
        messages = [str(v) for v in checker.check(docs, NS, **kwargs)]
        self.assertTrue(
            any(fragment in m for m in messages), f"{fragment!r} not in {messages}"
        )


class ValidLayerTest(CheckTestCase):
    def test_valid_layer_passes(self) -> None:
        self.assertEqual(checker.check(valid_layer(), NS), [])

    def test_platform_check_app_passes_with_its_deployed_image(self) -> None:
        text = (ROOT / "check" / "app.yaml").read_text(encoding="utf-8")
        deployed = "image: localhost:5005/platform-check:nginx-1.27"
        text = re.sub(r"image: platform-check(?=\s)", deployed, text)
        docs = checker.load_documents(io.StringIO(text))
        self.assertEqual([str(v) for v in checker.check(docs, "platform-check")], [])

    def test_digest_images_and_net_bind_service_are_allowed(self) -> None:
        docs = valid_layer()
        container(docs)["image"] = "nginx@sha256:" + "a" * 64
        container(docs)["securityContext"]["capabilities"]["add"] = ["NET_BIND_SERVICE"]
        self.assertEqual(checker.check(docs, NS), [])

    def test_container_level_security_settings_count(self) -> None:
        docs = valid_layer()
        pod = find(docs, "Deployment")["spec"]["template"]["spec"]
        del pod["securityContext"]
        container(docs)["securityContext"].update(
            {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}}
        )
        self.assertEqual(checker.check(docs, NS), [])


class LayerRulesTest(CheckTestCase):
    def test_platform_kinds_are_rejected(self) -> None:
        for kind in ("Gateway", "GatewayClass", "EnvoyProxy", "ClientTrafficPolicy", "Ingress"):
            docs = valid_layer() + [{"kind": kind, "metadata": {"name": "x", "namespace": NS}}]
            self.assertViolation(docs, "belongs to the platform layer")

    def test_cluster_scoped_kinds_are_rejected(self) -> None:
        docs = valid_layer() + [{"kind": "ClusterRole", "metadata": {"name": "x"}}]
        self.assertViolation(docs, "cluster-scoped ClusterRole")

    def test_daemonset_is_rejected(self) -> None:
        docs = valid_layer() + [{"kind": "DaemonSet", "metadata": {"name": "x", "namespace": NS}}]
        self.assertViolation(docs, "DaemonSet is not allowed")

    def test_objects_must_name_the_project_namespace(self) -> None:
        docs = valid_layer()
        del find(docs, "Service")["metadata"]["namespace"]
        self.assertViolation(docs, "Service/web: must set metadata.namespace 'demo' (missing)")
        docs = valid_layer()
        find(docs, "Service")["metadata"]["namespace"] = "other"
        self.assertViolation(docs, "(found 'other')")

    def test_other_namespaces_are_rejected(self) -> None:
        docs = valid_layer() + [{"kind": "Namespace", "metadata": {"name": "other"}}]
        self.assertViolation(docs, "only the namespace 'demo' may be created")

    def test_namespace_needs_both_labels(self) -> None:
        for key in checker.REQUIRED_NAMESPACE_LABELS:
            docs = valid_layer()
            del find(docs, "Namespace")["metadata"]["labels"][key]
            self.assertViolation(docs, f"needs label {key}")

    def test_namespace_must_exist_once(self) -> None:
        docs = [d for d in valid_layer() if d["kind"] != "Namespace"]
        self.assertViolation(docs, "expected once, found 0 times")

    def test_quota_and_limit_range_are_required(self) -> None:
        for kind in ("ResourceQuota", "LimitRange"):
            docs = [d for d in valid_layer() if d["kind"] != kind]
            self.assertViolation(docs, f"needs a {kind}")

    def test_services_stay_inside_the_cluster(self) -> None:
        for service_type in ("NodePort", "LoadBalancer", "ExternalName"):
            docs = valid_layer()
            find(docs, "Service")["spec"]["type"] = service_type
            self.assertViolation(docs, f"type {service_type} is not allowed")
        docs = valid_layer()
        find(docs, "Service")["spec"]["externalIPs"] = ["1.2.3.4"]
        self.assertViolation(docs, "externalIPs are not allowed")

    def test_claims_use_the_default_storage_class(self) -> None:
        size = {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}
        claim = {"kind": "PersistentVolumeClaim", "metadata": {"name": "data", "namespace": NS}}
        statefulset = {
            "kind": "StatefulSet",
            "metadata": {"name": "postgres", "namespace": NS},
            "spec": {
                "template": {"spec": copy.deepcopy(POD_SPEC)},
                "volumeClaimTemplates": [{"metadata": {"name": "data"}, "spec": dict(size)}],
            },
        }
        docs = valid_layer() + [{**claim, "spec": dict(size)}, statefulset]
        self.assertEqual(checker.check(docs, NS), [])
        # Any value is refused, "" too: it turns dynamic provisioning off.
        for value in ("local-path", "standard", ""):
            docs = valid_layer() + [{**claim, "spec": {**size, "storageClassName": value}}]
            self.assertViolation(docs, "PersistentVolumeClaim/data: storageClassName")
        templated = copy.deepcopy(statefulset)
        templated["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"] = "local-path"
        self.assertViolation(valid_layer() + [templated], "volumeClaimTemplate data: storageClass")
        docs = valid_layer()
        find(docs, "Deployment")["spec"]["template"]["spec"]["volumes"] = [
            {
                "name": "scratch",
                "ephemeral": {"volumeClaimTemplate": {"spec": {"storageClassName": "local-path"}}},
            }
        ]
        self.assertViolation(docs, "volume scratch: storageClassName is not allowed")


class RouteRulesTest(CheckTestCase):
    def test_route_must_attach_to_gateway_public(self) -> None:
        for parent in (
            {"name": "public"},  # namespace missing
            {"name": "other", "namespace": "gateway"},
            {"name": "public", "namespace": "gateway", "kind": "Service"},
        ):
            docs = valid_layer()
            find(docs, "HTTPRoute")["spec"]["parentRefs"] = [parent]
            self.assertViolation(docs, "parentRefs may only name Gateway public")
        docs = valid_layer()
        find(docs, "HTTPRoute")["spec"]["parentRefs"] = []
        self.assertViolation(docs, "needs parentRefs")

    def test_route_must_name_its_hosts(self) -> None:
        docs = valid_layer()
        del find(docs, "HTTPRoute")["spec"]["hostnames"]
        self.assertViolation(docs, "must set hostnames")
        docs = valid_layer()
        find(docs, "HTTPRoute")["spec"]["hostnames"] = ["*.localhost"]
        self.assertViolation(docs, "wildcard hostname '*.localhost'")

    def test_route_policies_target_only_own_routes(self) -> None:
        docs = valid_layer()
        find(docs, "SecurityPolicy")["spec"]["targetRefs"][0]["name"] = "elsewhere"
        self.assertViolation(docs, "targets HTTPRoute 'elsewhere', not in this layer")
        docs = valid_layer()
        find(docs, "SecurityPolicy")["spec"]["targetRefs"] = [
            {"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "public"}
        ]
        self.assertViolation(docs, "may target only HTTPRoutes, not 'Gateway'")
        docs = valid_layer()
        find(docs, "SecurityPolicy")["spec"] = {"targetSelectors": [{"kind": "HTTPRoute"}]}
        self.assertViolation(docs, "not targetSelectors")
        self.assertViolation(docs, "needs targetRefs")

    def test_backend_traffic_policy_follows_the_same_rule(self) -> None:
        docs = valid_layer() + [
            {
                "kind": "BackendTrafficPolicy",
                "metadata": {"name": "limits", "namespace": NS},
                "spec": {"targetRef": {"kind": "HTTPRoute", "name": "web"}},
            }
        ]
        self.assertEqual(checker.check(docs, NS), [])


class CloudRulesTest(CheckTestCase):
    """--cloud: every route is protected by a SecurityPolicy or declared public (§10)."""

    @staticmethod
    def unprotected() -> list[dict[str, Any]]:
        return [d for d in valid_layer() if d["kind"] != "SecurityPolicy"]

    def test_protected_route_passes(self) -> None:
        self.assertEqual(checker.check(valid_layer(), NS, cloud=True), [])

    def test_unprotected_route_fails_only_in_the_cloud(self) -> None:
        docs = self.unprotected()
        self.assertEqual(checker.check(docs, NS), [])
        self.assertViolation(docs, "HTTPRoute/web: needs a SecurityPolicy", cloud=True)

    def test_declared_public_route_passes(self) -> None:
        docs = self.unprotected()
        find(docs, "HTTPRoute")["metadata"]["annotations"] = {
            checker.PUBLIC_ANNOTATION: "static game, no data"
        }
        self.assertEqual(checker.check(docs, NS, cloud=True), [])

    def test_public_annotation_needs_a_reason(self) -> None:
        docs = self.unprotected()
        find(docs, "HTTPRoute")["metadata"]["annotations"] = {checker.PUBLIC_ANNOTATION: " "}
        self.assertViolation(docs, "needs a SecurityPolicy", cloud=True)

    def test_backend_traffic_policy_does_not_protect(self) -> None:
        docs = self.unprotected() + [
            {
                "kind": "BackendTrafficPolicy",
                "metadata": {"name": "limits", "namespace": NS},
                "spec": {"targetRefs": [{"kind": "HTTPRoute", "name": "web"}]},
            }
        ]
        self.assertViolation(docs, "needs a SecurityPolicy", cloud=True)

    def test_command_line_flag(self) -> None:
        text = "---\n".join(yaml.safe_dump(d) for d in self.unprotected())
        self.assertEqual(checker.main(["--namespace", NS], io.StringIO(text)), 0)
        self.assertEqual(checker.main(["--namespace", NS, "--cloud"], io.StringIO(text)), 1)


class PodRulesTest(CheckTestCase):
    def pod(self, docs: list[dict[str, Any]]) -> dict[str, Any]:
        spec: dict[str, Any] = find(docs, "Deployment")["spec"]["template"]["spec"]
        return spec

    def test_pod_settings_of_section_6(self) -> None:
        for field in ("automountServiceAccountToken", "enableServiceLinks"):
            docs = valid_layer()
            del self.pod(docs)[field]
            self.assertViolation(docs, f"pod needs {field}: false")

    def test_host_access_is_rejected(self) -> None:
        for field in ("hostNetwork", "hostPID", "hostIPC"):
            docs = valid_layer()
            self.pod(docs)[field] = True
            self.assertViolation(docs, f"{field} is not allowed")
        docs = valid_layer()
        self.pod(docs)["volumes"] = [{"name": "root", "hostPath": {"path": "/"}}]
        self.assertViolation(docs, "hostPath volume 'root'")
        docs = valid_layer()
        container(docs)["ports"] = [{"containerPort": 80, "hostPort": 80}]
        self.assertViolation(docs, "hostPort is not allowed")

    def test_restricted_profile(self) -> None:
        docs = valid_layer()
        del self.pod(docs)["securityContext"]["runAsNonRoot"]
        self.assertViolation(docs, "needs runAsNonRoot: true")
        docs = valid_layer()
        container(docs)["securityContext"]["runAsUser"] = 0
        self.assertViolation(docs, "must not run as user 0")
        docs = valid_layer()
        self.pod(docs)["securityContext"]["seccompProfile"] = {"type": "Unconfined"}
        self.assertViolation(docs, "needs seccompProfile type RuntimeDefault")
        docs = valid_layer()
        container(docs)["securityContext"]["privileged"] = True
        self.assertViolation(docs, "privileged is not allowed")
        docs = valid_layer()
        del container(docs)["securityContext"]["allowPrivilegeEscalation"]
        self.assertViolation(docs, "needs allowPrivilegeEscalation: false")
        docs = valid_layer()
        container(docs)["securityContext"]["capabilities"] = {"drop": ["NET_RAW"]}
        self.assertViolation(docs, "needs capabilities.drop: [ALL]")
        docs = valid_layer()
        container(docs)["securityContext"]["capabilities"]["add"] = ["SYS_ADMIN"]
        self.assertViolation(docs, "may not add capabilities ['SYS_ADMIN']")

    def test_resources_are_required(self) -> None:
        docs = valid_layer()
        del container(docs)["resources"]["limits"]["memory"]
        self.assertViolation(docs, "needs limits for memory")
        docs = valid_layer()
        del container(docs)["resources"]
        self.assertViolation(docs, "needs requests for cpu, memory")

    def test_images_need_an_explicit_tag(self) -> None:
        for image in ("nginx", "localhost:5005/demo", ""):
            docs = valid_layer()
            container(docs)["image"] = image
            self.assertViolation(docs, "needs an explicit tag or digest")
        docs = valid_layer()
        container(docs)["image"] = "nginx:latest"
        self.assertViolation(docs, "must not use the tag latest")

    def test_init_containers_jobs_and_cronjobs_are_checked(self) -> None:
        docs = valid_layer()
        bad = copy.deepcopy(POD_SPEC["containers"][0])
        bad["name"] = "init"
        del bad["resources"]
        self.pod(docs)["initContainers"] = [bad]
        self.assertViolation(docs, "container init: needs requests")

        job_pod = copy.deepcopy(POD_SPEC)
        del job_pod["enableServiceLinks"]
        cronjob = {
            "kind": "CronJob",
            "metadata": {"name": "backup", "namespace": NS},
            "spec": {"jobTemplate": {"spec": {"template": {"spec": job_pod}}}},
        }
        self.assertViolation(valid_layer() + [cronjob], "CronJob/backup: pod needs enableServiceLinks")


class PartialAndCommandLineTest(CheckTestCase):
    def test_partial_skips_layer_wide_rules(self) -> None:
        job = {
            "kind": "Job",
            "metadata": {"name": "seed", "namespace": NS},
            "spec": {"template": {"spec": copy.deepcopy(POD_SPEC)}},
        }
        self.assertEqual(checker.check([job], NS, partial=True), [])
        self.assertViolation([job], "needs a ResourceQuota")
        del job["metadata"]["namespace"]
        self.assertViolation([job], "must set metadata.namespace", partial=True)

    def run_main(self, text: str, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            code = checker.main(["--namespace", NS, *args], io.StringIO(text))
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        return code, out.getvalue(), err.getvalue()

    def test_main_reports_ok_and_violations(self) -> None:
        import yaml

        good = yaml.safe_dump_all(valid_layer())
        code, out, _ = self.run_main(good)
        self.assertEqual(code, 0)
        self.assertIn("OK: 7 objects", out)

        layer = valid_layer()
        find(layer, "Service")["spec"]["type"] = "NodePort"
        code, out, err = self.run_main(yaml.safe_dump_all(layer))
        self.assertEqual(code, 1)
        self.assertIn("Service/web: type NodePort is not allowed", out)
        self.assertIn("1 violation(s)", err)

    def test_main_rejects_unusable_input(self) -> None:
        self.assertEqual(self.run_main("")[0], 2)
        self.assertEqual(self.run_main("just a string")[0], 2)
        self.assertEqual(self.run_main("a: [unclosed")[0], 2)

    def test_list_objects_are_expanded(self) -> None:
        import yaml

        text = yaml.safe_dump({"kind": "List", "items": valid_layer()})
        self.assertEqual(self.run_main(text)[0], 0)


if __name__ == "__main__":
    unittest.main()

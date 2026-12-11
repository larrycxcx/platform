#!/usr/bin/env python3
"""Check rendered manifests against the application-layer rules of the platform (SPEC §3.1, §6).

Reads one or more YAML documents on standard input, typically the output of ``kubectl kustomize``
for one overlay, and prints every violation. Exit status: 0 when the layer follows the rules, 1
when it does not, 2 on unusable input.

    kubectl kustomize deploy/k8s/overlays/local \\
        | python3 platform/tools/check_app_layer.py --namespace zonebreaker

Manifests applied on their own (for example a seed Job) can be appended to the stream after a
``---`` line; use ``--partial`` to check such files without the namespace, quota and route rules
that only a complete layer can meet. Check the cloud overlay with ``--cloud``: there every
HTTPRoute needs a SecurityPolicy or the annotation ``platform.lcxwork.com/public`` (§10).

Requires Python 3.10+ and PyYAML.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, TextIO

import yaml

Doc = dict[str, Any]

GATEWAY_NAME = "public"
GATEWAY_NAMESPACE = "gateway"
GATEWAY_GROUP = "gateway.networking.k8s.io"
REQUIRED_NAMESPACE_LABELS = {
    "gateway-access": "true",
    "pod-security.kubernetes.io/enforce": "restricted",
}

# Gateway configuration belongs to the platform (§3.1). Only HTTPRoute and route policies may
# appear in an application layer.
PLATFORM_KINDS = {
    "Gateway",
    "GatewayClass",
    "EnvoyProxy",
    "ClientTrafficPolicy",
    "EnvoyPatchPolicy",
    "EnvoyExtensionPolicy",
    "Backend",
    "ReferenceGrant",
    "Ingress",
    "IngressClass",
    "GRPCRoute",
    "TCPRoute",
    "TLSRoute",
    "UDPRoute",
}
ROUTE_POLICY_KINDS = {"SecurityPolicy", "BackendTrafficPolicy"}
# In the cloud, an HTTPRoute without a SecurityPolicy must say why it may be public (§10).
PUBLIC_ANNOTATION = "platform.lcxwork.com/public"
# Cluster-scoped kinds a project could plausibly write; a Namespace other than its own is
# reported separately.
CLUSTER_SCOPED_KINDS = {
    "CustomResourceDefinition",
    "ClusterRole",
    "ClusterRoleBinding",
    "PersistentVolume",
    "StorageClass",
    "PriorityClass",
    "RuntimeClass",
    "MutatingWebhookConfiguration",
    "ValidatingWebhookConfiguration",
    "ValidatingAdmissionPolicy",
    "ValidatingAdmissionPolicyBinding",
    "APIService",
    "CSIDriver",
    "Node",
}
NODE_WIDE_KINDS = {"DaemonSet"}  # one pod per node is not an application concern

ALLOWED_ADDED_CAPABILITIES = {"NET_BIND_SERVICE"}  # the only one the restricted profile allows
TAGGED_IMAGE = re.compile(r"^[^@\s]+:[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
DIGEST_IMAGE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class Violation:
    """One broken rule, with the object it was found on."""

    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.where}: {self.message}"


def label(doc: Doc) -> str:
    """``Kind/name`` for messages."""
    meta = doc.get("metadata") or {}
    return f"{doc.get('kind', '?')}/{meta.get('name', '?')}"


def load_documents(stream: TextIO) -> list[Doc]:
    """All non-empty YAML documents in ``stream``; raises ValueError on other content."""
    docs: list[Doc] = []
    for doc in yaml.safe_load_all(stream):
        if doc is None:
            continue
        if not isinstance(doc, dict) or "kind" not in doc:
            raise ValueError("every document must be a Kubernetes object with a kind")
        if doc["kind"] == "List":
            docs.extend(item for item in doc.get("items") or [] if item)
        else:
            docs.append(doc)
    return docs


# --- layer rules (§3.1) ---------------------------------------------------------------------------


def check_kinds_and_namespaces(docs: list[Doc], namespace: str) -> Iterator[Violation]:
    """No platform or cluster-scoped kinds, and every object in the project's namespace."""
    for doc in docs:
        kind = doc["kind"]
        meta = doc.get("metadata") or {}
        where = label(doc)
        if kind in PLATFORM_KINDS:
            yield Violation(where, f"{kind} belongs to the platform layer")
        elif kind in CLUSTER_SCOPED_KINDS:
            yield Violation(where, f"cluster-scoped {kind} is not allowed")
        elif kind in NODE_WIDE_KINDS:
            yield Violation(where, f"{kind} is not allowed")
        elif kind == "Namespace":
            if meta.get("name") != namespace:
                yield Violation(where, f"only the namespace {namespace!r} may be created")
        elif meta.get("namespace") != namespace:
            found = meta.get("namespace")
            yield Violation(
                where,
                f"must set metadata.namespace {namespace!r}"
                + (f" (found {found!r})" if found else " (missing)"),
            )


def check_namespace_object(docs: list[Doc], namespace: str) -> Iterator[Violation]:
    """Exactly one Namespace, with the gateway and Pod Security labels."""
    found = [d for d in docs if d["kind"] == "Namespace" and d["metadata"].get("name") == namespace]
    if len(found) != 1:
        yield Violation(f"Namespace/{namespace}", f"expected once, found {len(found)} times")
        return
    labels = found[0]["metadata"].get("labels") or {}
    for key, value in REQUIRED_NAMESPACE_LABELS.items():
        if labels.get(key) != value:
            yield Violation(label(found[0]), f"needs label {key}: {value!r}")


def check_quota_and_limits(docs: list[Doc], namespace: str) -> Iterator[Violation]:
    """At least one ResourceQuota and one LimitRange (§8)."""
    kinds = {d["kind"] for d in docs}
    for kind in ("ResourceQuota", "LimitRange"):
        if kind not in kinds:
            yield Violation(f"Namespace/{namespace}", f"needs a {kind}")


def check_services(docs: list[Doc]) -> Iterator[Violation]:
    """Services stay inside the cluster."""
    for doc in docs:
        if doc["kind"] != "Service":
            continue
        spec = doc.get("spec") or {}
        service_type = spec.get("type", "ClusterIP")
        if service_type != "ClusterIP":
            yield Violation(label(doc), f"type {service_type} is not allowed, use ClusterIP")
        if spec.get("externalIPs"):
            yield Violation(label(doc), "externalIPs are not allowed")


def claim_specs(docs: list[Doc]) -> Iterator[tuple[str, Doc]]:
    """Every PersistentVolumeClaim spec: claims, StatefulSet claim templates, ephemeral volumes."""
    for doc in docs:
        spec = doc.get("spec") or {}
        if doc["kind"] == "PersistentVolumeClaim":
            yield label(doc), spec
        if doc["kind"] == "StatefulSet":
            for template in spec.get("volumeClaimTemplates") or []:
                name = (template.get("metadata") or {}).get("name", "?")
                yield f"{label(doc)} volumeClaimTemplate {name}", template.get("spec") or {}
    for where, pod in pod_templates(docs):
        for volume in pod.get("volumes") or []:
            template = (volume.get("ephemeral") or {}).get("volumeClaimTemplate")
            if template is not None:
                yield f"{where} volume {volume.get('name', '?')}", template.get("spec") or {}


def check_storage(docs: list[Doc]) -> Iterator[Violation]:
    """Claims use the cluster's default storage class, so manifests run on any cluster (§6)."""
    for where, spec in claim_specs(docs):
        if "storageClassName" in spec:
            yield Violation(
                where, "storageClassName is not allowed: leave it out for the default storage"
            )


def check_routes(docs: list[Doc]) -> Iterator[Violation]:
    """HTTPRoutes attach only to gateway/public and always name their hosts."""
    for doc in docs:
        if doc["kind"] != "HTTPRoute":
            continue
        spec = doc.get("spec") or {}
        where = label(doc)
        parents = spec.get("parentRefs") or []
        if not parents:
            yield Violation(where, "needs parentRefs to Gateway gateway/public")
        for parent in parents:
            target = (
                parent.get("group", GATEWAY_GROUP),
                parent.get("kind", "Gateway"),
                parent.get("namespace"),
                parent.get("name"),
            )
            if target != (GATEWAY_GROUP, "Gateway", GATEWAY_NAMESPACE, GATEWAY_NAME):
                yield Violation(where, "parentRefs may only name Gateway public in namespace gateway")
        hostnames = spec.get("hostnames") or []
        if not hostnames:
            yield Violation(where, "must set hostnames (a route without them matches every host)")
        for host in hostnames:
            if host.startswith("*"):
                yield Violation(where, f"wildcard hostname {host!r} is not allowed")


def check_route_policies(docs: list[Doc]) -> Iterator[Violation]:
    """SecurityPolicy and BackendTrafficPolicy only on this layer's own HTTPRoutes."""
    routes = {d["metadata"]["name"] for d in docs if d["kind"] == "HTTPRoute"}
    for doc in docs:
        if doc["kind"] not in ROUTE_POLICY_KINDS:
            continue
        spec = doc.get("spec") or {}
        where = label(doc)
        if spec.get("targetSelectors"):
            yield Violation(where, "use targetRefs naming its HTTPRoutes, not targetSelectors")
        refs = list(spec.get("targetRefs") or [])
        if spec.get("targetRef"):
            refs.append(spec["targetRef"])
        if not refs:
            yield Violation(where, "needs targetRefs naming its own HTTPRoutes")
        for ref in refs:
            if ref.get("kind") != "HTTPRoute" or ref.get("group", GATEWAY_GROUP) != GATEWAY_GROUP:
                yield Violation(where, f"may target only HTTPRoutes, not {ref.get('kind')!r}")
            elif ref.get("name") not in routes:
                yield Violation(where, f"targets HTTPRoute {ref.get('name')!r}, not in this layer")


def protected_routes(docs: list[Doc]) -> set[str]:
    """Names of the HTTPRoutes that a SecurityPolicy in ``docs`` targets."""
    names: set[str] = set()
    for doc in docs:
        if doc["kind"] != "SecurityPolicy":
            continue
        spec = doc.get("spec") or {}
        refs = list(spec.get("targetRefs") or [])
        if spec.get("targetRef"):
            refs.append(spec["targetRef"])
        names.update(ref.get("name", "") for ref in refs if ref.get("kind") == "HTTPRoute")
    return names


def check_public_routes(docs: list[Doc]) -> Iterator[Violation]:
    """Cloud: every HTTPRoute has a SecurityPolicy or declares why it may be public (§10)."""
    protected = protected_routes(docs)
    for doc in docs:
        if doc["kind"] != "HTTPRoute" or doc["metadata"].get("name") in protected:
            continue
        annotations = doc["metadata"].get("annotations") or {}
        if not str(annotations.get(PUBLIC_ANNOTATION, "")).strip():
            yield Violation(
                label(doc),
                f"needs a SecurityPolicy, or the annotation {PUBLIC_ANNOTATION} "
                "with the reason it may be public",
            )


# --- pod rules (§5, §6, Pod Security restricted) --------------------------------------------------


def pod_templates(docs: Iterable[Doc]) -> Iterator[tuple[str, Doc]]:
    """Every pod spec in ``docs``, with a label for messages."""
    for doc in docs:
        kind = doc["kind"]
        spec = doc.get("spec") or {}
        if kind == "Pod":
            yield label(doc), spec
        elif kind in ("Deployment", "StatefulSet", "ReplicaSet", "Job", "DaemonSet"):
            yield label(doc), (spec.get("template") or {}).get("spec") or {}
        elif kind == "CronJob":
            job = (spec.get("jobTemplate") or {}).get("spec") or {}
            yield label(doc), (job.get("template") or {}).get("spec") or {}


def containers_of(pod: Doc) -> Iterator[Doc]:
    for key in ("initContainers", "containers", "ephemeralContainers"):
        yield from pod.get(key) or []


def check_pod(where: str, pod: Doc) -> Iterator[Violation]:
    """Pod-level settings of §6 and the restricted Pod Security profile."""
    if pod.get("automountServiceAccountToken") is not False:
        yield Violation(where, "pod needs automountServiceAccountToken: false")
    if pod.get("enableServiceLinks") is not False:
        yield Violation(where, "pod needs enableServiceLinks: false")
    for field in ("hostNetwork", "hostPID", "hostIPC"):
        if pod.get(field):
            yield Violation(where, f"{field} is not allowed")
    for volume in pod.get("volumes") or []:
        if "hostPath" in volume:
            yield Violation(where, f"hostPath volume {volume.get('name')!r} is not allowed")

    pod_security = pod.get("securityContext") or {}
    for container in containers_of(pod):
        yield from check_container(where, container, pod_security)


def check_container(where: str, container: Doc, pod_security: Doc) -> Iterator[Violation]:
    """Container settings: restricted profile, resources and an explicit image tag."""
    name = container.get("name", "?")
    at = f"{where} container {name}"
    security = container.get("securityContext") or {}

    def effective(key: str) -> Any:
        return security[key] if key in security else pod_security.get(key)

    if effective("runAsNonRoot") is not True:
        yield Violation(at, "needs runAsNonRoot: true (pod or container)")
    if effective("runAsUser") == 0:
        yield Violation(at, "must not run as user 0")
    seccomp = (effective("seccompProfile") or {}).get("type")
    if seccomp != "RuntimeDefault":
        yield Violation(at, "needs seccompProfile type RuntimeDefault (pod or container)")
    if security.get("privileged"):
        yield Violation(at, "privileged is not allowed")
    if security.get("allowPrivilegeEscalation") is not False:
        yield Violation(at, "needs allowPrivilegeEscalation: false")
    capabilities = security.get("capabilities") or {}
    if "ALL" not in (capabilities.get("drop") or []):
        yield Violation(at, "needs capabilities.drop: [ALL]")
    added = set(capabilities.get("add") or []) - ALLOWED_ADDED_CAPABILITIES
    if added:
        yield Violation(at, f"may not add capabilities {sorted(added)}")

    for port in container.get("ports") or []:
        if "hostPort" in port:
            yield Violation(at, "hostPort is not allowed")

    resources = container.get("resources") or {}
    for kind in ("requests", "limits"):
        missing = {"cpu", "memory"} - set(resources.get(kind) or {})
        if missing:
            yield Violation(at, f"needs {kind} for {', '.join(sorted(missing))}")

    image = container.get("image", "")
    if not (TAGGED_IMAGE.match(image) or DIGEST_IMAGE.match(image)):
        yield Violation(at, f"image {image!r} needs an explicit tag or digest")
    elif image.endswith(":latest"):
        yield Violation(at, f"image {image!r} must not use the tag latest")


# --- entry points ---------------------------------------------------------------------------------


def check(
    docs: list[Doc], namespace: str, *, partial: bool = False, cloud: bool = False
) -> list[Violation]:
    """All violations in ``docs`` for the project namespace ``namespace``.

    ``partial`` skips the rules only a complete layer can meet (its Namespace, quota and
    LimitRange), for manifests that are applied on their own. ``cloud`` adds the rules for the
    public cloud overlay: every route protected or declared public.
    """
    found = list(check_kinds_and_namespaces(docs, namespace))
    if not partial:
        found += check_namespace_object(docs, namespace)
        found += check_quota_and_limits(docs, namespace)
    found += check_services(docs)
    found += check_storage(docs)
    found += check_routes(docs)
    if not partial:
        found += check_route_policies(docs)
    if cloud:
        found += check_public_routes(docs)
    for where, pod in pod_templates(docs):
        found += check_pod(where, pod)
    return found


def main(argv: list[str] | None = None, stdin: TextIO = sys.stdin) -> int:
    """Command line: read manifests from ``stdin``, print violations, return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--namespace", required=True, help="the project's namespace")
    parser.add_argument(
        "--partial",
        action="store_true",
        help="manifests applied on their own: skip the namespace, quota and route-policy rules",
    )
    parser.add_argument(
        "--cloud",
        action="store_true",
        help=f"the cloud overlay: every HTTPRoute needs a SecurityPolicy or {PUBLIC_ANNOTATION}",
    )
    args = parser.parse_args(argv)

    try:
        docs = load_documents(stdin)
    except (yaml.YAMLError, ValueError) as error:
        print(f"check_app_layer: unusable input: {error}", file=sys.stderr)
        return 2
    if not docs:
        print("check_app_layer: no manifests on standard input", file=sys.stderr)
        return 2

    violations = check(docs, args.namespace, partial=args.partial, cloud=args.cloud)
    for violation in violations:
        print(violation)
    if violations:
        print(f"{len(violations)} violation(s) in {len(docs)} objects.", file=sys.stderr)
        return 1
    print(f"OK: {len(docs)} objects follow the application-layer rules ({args.namespace}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

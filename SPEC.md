# Platform: shared deployment conventions (draft)

Status: draft for review. This document is shared by every project that runs on the platform
(today: order-ops, zonebreaker, chess-coach; later: homepage). Each project's own SPEC refers to
it instead of repeating it. Changes are made here, in the `platform` repository, and then rolled
out to the projects. Sections marked **Open** need a decision before the phase that uses them.

## 1. Goals

- **One structure everywhere.** The local cluster, the CI clusters and the cloud cluster have the
  same layers, the same Kubernetes distribution and version, and the same entry point. Differences
  live only in overlays.
- **Projects are independent tenants.** Each project owns one namespace and can be deployed,
  updated or deleted without touching the others.
- **One owner for shared pieces.** The gateway, its controller and other cluster-wide components
  are defined once, here.

Non-goals for now: multi-node clusters, service mesh, GitOps controllers (Argo CD, Flux),
centralized logging and metrics (noted in §13).

## 2. Environments

| Environment | Cluster | Purpose |
|---|---|---|
| Local | One shared k3d cluster `apps` on the developer machine, all projects in it | Daily development; also the rehearsal of the cloud setup |
| CI | One throwaway k3d cluster per project per run | Deploy smoke test of one project in isolation |
| Cloud | One single-node k3s cluster on an Oracle Cloud Ampere A1 VM (2 OCPU, 12 GB, arm64), all projects in it | Public deployment |

- **Same distribution and version.** k3d runs k3s inside Docker, so all three environments run
  k3s. The k3s version is pinned once in this repository (`K3S_VERSION`, a `v1.36.x+k3s1` release
  at the time of writing) and used for local, CI and cloud. The k3d version is pinned the same way.
- k3s comes with Traefik; it is disabled everywhere (`--disable traefik`) because the platform
  uses Envoy Gateway (§3).
- k3s includes a simple load balancer (ServiceLB). It lets a `type: LoadBalancer` Service work the
  same way locally and on the VM, so the gateway needs no NodePort tricks.

## 3. Layers

| Layer | Contents | Owned and deployed by |
|---|---|---|
| Platform | Envoy Gateway (pinned version), GatewayClass `envoy`, the one Gateway `public` in namespace `gateway`, the local image registry, later cert-manager and the TLS issuer | This repository, once per cluster |
| Application | One namespace per project with its ResourceQuota and LimitRange, Deployments, StatefulSets, Jobs, ClusterIP Services, ConfigMaps, Secrets, PVCs, and HTTPRoutes attached to the `public` Gateway | Each project, in its own repository |

### 3.1 Rules for application layers

An application layer **must not** contain:

- Gateway, GatewayClass, EnvoyProxy, or any other gateway configuration;
- Services of type NodePort or LoadBalancer, or host ports;
- cluster-scoped resources (CRDs, ClusterRoles, PersistentVolumes, namespaces other than its own);
- resources outside its own namespace.

An application layer **must**:

- create exactly one namespace, named after the project (`order-ops`, `zonebreaker`, `chess-coach`,
  `homepage`), labelled `gateway-access: "true"` and with the Pod Security label
  `pod-security.kubernetes.io/enforce: restricted`;
- include a ResourceQuota and a LimitRange for that namespace (§8);
- expose traffic only through HTTPRoutes whose `parentRefs` point to Gateway `public` in
  namespace `gateway`, and that always set `hostnames` (§4). No route may match all hostnames.

These rules are checked by each project's tests (rendering the overlays and inspecting the
objects), as order-ops already does for its manifests.

### 3.2 The Gateway

- One Gateway, `public`, in namespace `gateway`.
- Listeners accept routes only from namespaces labelled `gateway-access: "true"`.
- The Envoy Service is `type: LoadBalancer` (Envoy Gateway's default); ServiceLB publishes it on
  the node's ports 80 (and 443 in the cloud).
- Locally and in CI: one HTTP listener on port 80.
- Cloud: HTTP and HTTPS listeners; HTTP redirects to HTTPS; certificates from Let's Encrypt via
  cert-manager. **Open:** exact listener and certificate layout, decided in the cloud phase.

## 4. Hostnames and ports

| Project | Local | Cloud |
|---|---|---|
| homepage | `localhost` | `<domain>` |
| order-ops | `order-ops.localhost` | `order-ops.<domain>` |
| zonebreaker | `zonebreaker.localhost` | `zonebreaker.<domain>` |
| chess-coach | `chess.localhost` | `chess.<domain>` |

- Locally the cluster entry is `http://<host>:8088`. Port 8088 is published by k3d
  (`8088:80@loadbalancer`); it is a setting (`HOST_HTTP_PORT`) because 8080 is often taken.
- Hostnames are a setting of each project's overlay; the base never hard-codes a domain.
- **Name resolution on Windows.** Browsers and curl resolve `*.localhost` to 127.0.0.1, but the
  Windows resolver does not: Python (httpx, requests) and other programs that use it fail with
  "getaddrinfo failed". Such clients need one line per hostname in the hosts file
  (`C:\Windows\System32\drivers\etc\hosts`, admin rights), for example
  `127.0.0.1 order-ops.localhost`. `make hosts` in this repository prints the lines to add; it
  does not edit the file. Tests and CI use `curl --resolve` or a `Host` header instead.

## 5. Images

- Every image is built for `linux/amd64` and `linux/arm64` (`docker buildx`), because the cloud
  node is arm64 and developer machines are mostly amd64.
- Tag: the git short SHA, plus `-dirty-<epoch>` when the working tree has uncommitted changes.
  Never `latest`, never a fixed tag such as `local` or `dev` in a deployed manifest: a tag that does
  not change does not trigger a rollout.
- Registries:

  | Environment | Registry | How the cluster gets the image |
  |---|---|---|
  | Local | the k3d registry created by this repository | `docker push`, then pulled by the cluster, as in the cloud |
  | CI | the CI cluster's k3d registry, or `k3d image import` | either; CI clusters are throwaway |
  | Cloud | GHCR (`ghcr.io/<owner>/<project>`) | pulled with an image pull secret if the package is private |

  The image reference in manifests is `${REGISTRY}/<project>:<tag>`, filled in by the overlay or
  the deploy command. The local registry's exact name and port are fixed in this repository's
  Phase 1; `k3d image import` is the fallback if the registry causes problems.
- Runtime rules (as in order-ops): slim base, non-root user, read-only root file system, all
  capabilities dropped, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`,
  no secrets in the image.

## 6. Workload standards

- **Probes:** liveness checks only the process; readiness also checks required dependencies (for
  example the database). A dependency outage must make pods unready, not restart them.
- **Resources:** every container sets requests and limits for CPU and memory.
- **Rollouts:** Deployments use `maxUnavailable: 0`, `maxSurge: 1` and a short `preStop` pause.
- **Migrations and one-off tasks:** Jobs, not init containers of the app.
- **State:** each project keeps its own database inside its namespace (for example a PostgreSQL
  StatefulSet with a PVC). Deleting the namespace deletes the project's data. A shared database
  server is a later option (§13), not the default.
- **Secrets:** one Secret per project named `<project>-secrets`. Its keys are documented in the
  project's SPEC and are the same in every environment; only the source differs (§7).

## 7. Project repository layout

```
deploy/
  k8s/
    base/              application layer, environment-neutral (§3.1)
    overlays/
      local/           hostnames *.localhost, local registry, dev Secret from secret.env
      cloud/           hostnames *.<domain>, GHCR, replicas and sizes for the VM
```

- CI uses the `local` overlay with the CI registry; no separate overlay unless needed.
- Local Secrets come from a git-ignored `secret.env` through a Kustomize `secretGenerator`.
  **Open:** cloud Secrets (created by a script from a password manager, Sealed Secrets, or SOPS),
  decided in the cloud phase.

### 7.1 Make targets every project provides

| Target | What it does |
|---|---|
| `make image` | Build the image for the current machine, tagged as in §5 |
| `make image-multiarch` | Build amd64 and arm64 and push to `REGISTRY` |
| `make deploy` | Build, push to the local registry, apply the `local` overlay with the new tag, run migrations, wait for the rollout |
| `make undeploy` | Delete the project's namespace (and with it the project's data) |
| `make status` | Pods, routes and recent events of the project's namespace |

Variables with defaults: `CONTEXT` (`k3d-apps`), `REGISTRY`, `OVERLAY` (`local`). Projects may add
their own targets (for example `make seed`).

### 7.2 Make targets of this repository

| Target | What it does |
|---|---|
| `make up` | Create the k3d cluster `apps` with the pinned k3s, the registry and port 8088, then install the platform layer; does nothing that already exists |
| `make down` | Delete the cluster and the registry |
| `make status` | Nodes, gateway, all routes and all namespaces' quotas |
| `make hosts` | Print the hosts-file lines for the local hostnames (§4) |

## 8. Resource budget

The cloud VM has 2 OCPU (2 cores) and 12 GB. Starting quotas per namespace, tuned later:

| Namespace | CPU requests | Memory requests | CPU limits | Memory limits |
|---|---|---|---|---|
| system and platform (k3s, Envoy, later cert-manager) | ~0.5 | ~1.5 Gi | n/a | n/a |
| order-ops | 500m | 1Gi | 3000m | 2560Mi |
| chess-coach | 600m | 1Gi | 2000m | 3Gi |
| zonebreaker | 100m | 128Mi | 500m | 512Mi |
| homepage | 50m | 64Mi | 250m | 256Mi |

- Each project sizes its quota for the worst moment of a release, not for steady state: the extra
  pod of a rolling update (`maxSurge`), plus an old pod that still counts while it terminates, plus
  any Job that runs at the same time. Otherwise new pods are refused with "exceeded quota". Running
  a migration Job to completion before changing the Deployment keeps the Job and the rollout apart
  (order-ops does this). Each project's SPEC shows its calculation; the table above follows it
  (order-ops: its SPEC §14.3).
- Requests must fit the node (sum of CPU requests ≤ about 1.8 cores). Limits may exceed it; that
  is overcommit, acceptable for low-traffic personal projects.
- chess-coach is CPU-bound (engine analysis) and must cap its own concurrency so it cannot starve
  the others; its quota enforces the upper bound.
- The same quotas apply locally, so a project that does not fit the budget fails locally first.

## 9. CI

Each project's pipeline has:

1. **test**: lint and tests, including the manifest rules of §3.1 on the rendered overlays.
2. **deploy-smoke**: create a throwaway k3d cluster with the pinned k3s, install the platform layer
   from this repository at a pinned tag, deploy the project, and send requests through the gateway
   with `curl --resolve <host>:<port>:127.0.0.1` (§4). Secrets used by the test go to files and
   masked variables, never to the log.
3. **arm64**: build the arm64 image on a GitHub-hosted arm64 runner (`ubuntu-24.04-arm`, available
   to private repositories since January 2026 and counted against the plan's free minutes) and
   start the container once. Running the full deploy-smoke on arm64 is optional.

This repository should be public (it contains no secrets), so project pipelines can check it out
at a tag without a token.

## 10. Cloud

- Oracle Cloud Always Free, Ampere A1 VM: 2 OCPU, 12 GB, Ubuntu 24.04 arm64, k3s at the pinned
  version with `--disable traefik`.
- The VM firewall (iptables in Oracle's Ubuntu image) and the VCN security list allow 80 and 443
  from anywhere and 22 only from the owner's address. The Kubernetes API (6443) is not exposed;
  it is reached through an SSH tunnel, as context `oci` in the developer's kubeconfig.
- Projects deploy with the same targets using `CONTEXT=oci OVERLAY=cloud REGISTRY=ghcr.io/<owner>`.
- **Open:** domain name, TLS layout (§3.2), cloud Secrets (§7), database backups (for example a
  nightly `pg_dump` CronJob to Object Storage), and whether to put an Oracle Network Load
  Balancer in front of the VM.

## 11. Migrating the existing projects

Common checklist for each project:

- [ ] Remove gateway pieces from the manifests (Gateway, GatewayClass, EnvoyProxy, NodePort and
      LoadBalancer Services).
- [ ] Add the namespace labels, ResourceQuota and LimitRange (§3.1, §8).
- [ ] Add HTTPRoutes to `gateway/public` with hostnames (§4).
- [ ] Rename the overlay to `local`, add an empty-shell `cloud` overlay.
- [ ] Tag images as in §5 and deploy through the local registry.
- [ ] Provide the make targets of §7.1.
- [ ] Update tests to enforce §3.1, update CI to §9, update the README.
- [ ] Delete the old per-project kind cluster.

Project notes:

- **order-ops**: today its base contains GatewayClass, Gateway and HTTPRoute, and its kind overlay
  an EnvoyProxy on NodePort 30080; `make kind-*` targets create a kind cluster. The MCP server
  runs on the host and calls the API with httpx, so it needs the hosts-file line for
  `order-ops.localhost` (§4). Its SPEC §14 and deployment tests change accordingly.
- **zonebreaker**: today a NodePort Service on 30090 in its own kind cluster, with image tag
  `local`. Needs a ClusterIP Service, an HTTPRoute, changing tags and a quota.
- **chess-coach**: its kind overlay copied the order-ops gateway pattern; it adopts this structure
  before its first deployment. Its SPEC §12 refers to this document.
- **homepage**: starts with this structure.

Ports: the current kind clusters publish 8088 and 8090. Delete them before `make up`, because the
shared cluster uses 8088.

## 12. Phases of this repository

1. **Local platform**: k3d cluster with pinned k3s and registry, Envoy Gateway, Gateway `public`,
   `make up/down/status/hosts`, a tiny test route proving the gateway works, CI that runs `make up`
   in a throwaway cluster.
2. **First project migrated**: order-ops moved to the new structure; the conventions adjusted
   from what that teaches.
3. **Remaining projects**: zonebreaker, chess-coach, then homepage.
4. **Cloud**: k3s on the A1 VM, cloud overlay of the platform (HTTPS, cert-manager), Secrets,
   backups, first public deployment.

## 13. Later

Shared PostgreSQL server with one database per project; centralized logs and metrics (for example
Loki and Prometheus); GitOps (Argo CD or Flux) for the cloud cluster; NetworkPolicies between
namespaces.

## 14. Open questions

1. Domain name.
2. Cloud Secrets: script from a password manager, Sealed Secrets, or SOPS.
3. TLS listener and certificate layout in the cloud.
4. Database backups and where they are stored.
5. Whether to put a Network Load Balancer in front of the VM.
6. Exact local registry name and port (decided in Phase 1).

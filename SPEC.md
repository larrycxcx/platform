# Platform: shared deployment conventions (draft)

Status: draft, revision 4 (2026-12-11). Revision 4 adds the PostgreSQL template (§6), records
the migration of zonebreaker and chess-coach (§11) and takes in chess-coach's questions for the
cloud phase (§10, §13, §14). Revision 3 recorded LAN mode as built (§4.1) and the
measured gateway timeout (§3.2). Revision 2 took in the requirements written by
chess-coach (`docs/platform-requirements.md`) and zonebreaker (`deploy/zonebreaker-platform-spec.md`)
and what the order-ops migration taught. This document is shared by every project that runs on the
platform (today: order-ops, zonebreaker, chess-coach; later: homepage). Each project's own SPEC
refers to it instead of repeating it. Changes are made here, in the `platform` repository, and then
rolled out to the projects. Sections marked **Open** need a decision before the phase that uses
them.

## 1. Goals

- **One structure everywhere.** The local cluster, the CI clusters and the cloud cluster have the
  same layers, the same Kubernetes distribution and version, and the same entry point. Differences
  live only in overlays.
- **Projects are independent tenants.** Each project owns one namespace and can be deployed,
  updated or deleted without touching the others.
- **One owner for shared pieces.** The gateway, its controller and other cluster-wide components
  are defined once, here. So are the checks that keep application layers inside their limits.

Non-goals for now: multi-node clusters, service mesh, GitOps controllers (Argo CD, Flux),
centralized logging and metrics (noted in §13).

## 2. Environments

| Environment | Cluster | Purpose |
|---|---|---|
| Local | One shared k3d cluster `apps` on the developer machine, all projects in it | Daily development; also the rehearsal of the cloud setup |
| CI | One throwaway k3d cluster per project per run | Deploy smoke test of one project in isolation |
| Cloud | One single-node k3s cluster on an Oracle Cloud Ampere A1 VM (2 OCPU, 12 GB, arm64), all projects in it | Public deployment |

- **Same distribution and version.** k3d runs k3s inside Docker, so all three environments run
  k3s. The k3s version is pinned once in this repository and used for local, CI and cloud:
  `rancher/k3s:v1.36.6-k3s1` (in `k3d/cluster.yaml`; k3d's own default is older, so the pin
  matters).
- **Projects target Kubernetes, not k3s.** k3s is a certified Kubernetes distribution; project
  manifests use only the standard Kubernetes API and must not depend on what k3s bundles
  (ServiceLB, Traefik, the `local-path` storage class). The platform layer deals with those, so a
  project would run unchanged on another cluster (for example OKE) if the platform moved.
- **k3d version:** v5.9.0, pinned in this repository's CI. On Windows install it with
  `winget install k3d.k3d` and check `k3d version`; project Makefiles call `k3d` only through the
  platform's `make up`, with `K3D=<path>` when it is not on the `PATH` yet.
- k3s comes with Traefik; it is disabled everywhere (`--disable traefik`) because the platform
  uses Envoy Gateway (§3).
- k3s includes a simple load balancer (ServiceLB). It lets a `type: LoadBalancer` Service work the
  same way locally and on the VM, so the gateway needs no NodePort tricks.

## 3. Layers

| Layer | Contents | Owned and deployed by |
|---|---|---|
| Platform | Envoy Gateway (v1.10.0), GatewayClass `envoy`, the one Gateway `public` in namespace `gateway` with its listeners and certificates, the local image registry, the ConfigMap `gateway/platform-info`, later cert-manager and the TLS issuer | This repository, once per cluster |
| Application | One namespace per project with its ResourceQuota and LimitRange, Deployments, StatefulSets, Jobs, CronJobs, ClusterIP Services, ConfigMaps, Secrets, PVCs, HTTPRoutes attached to the `public` Gateway, and policies on those routes (§3.1) | Each project, in its own repository |

### 3.1 Rules for application layers

An application layer **must not** contain:

- Gateway, GatewayClass, EnvoyProxy, ClientTrafficPolicy, EnvoyPatchPolicy,
  EnvoyExtensionPolicy, or any policy that targets a Gateway or a listener;
- Services of type NodePort or LoadBalancer, host ports or `hostNetwork`;
- cluster-scoped resources (CRDs, ClusterRoles, PersistentVolumes, namespaces other than its own);
- resources outside its own namespace.

An application layer **may** contain Envoy Gateway **route policies**: `SecurityPolicy` (for
example basic auth or OIDC in front of a project that has no accounts yet) and
`BackendTrafficPolicy` (for example rate limits). Each must target, through `targetRefs`, only
HTTPRoutes of the same application layer. Secrets they use (an htpasswd file, OIDC client
credentials) live in the project's namespace.

An application layer **must**:

- create exactly one namespace, named after the project (`order-ops`, `zonebreaker`, `chess-coach`,
  `homepage`), labelled `gateway-access: "true"` and with the Pod Security label
  `pod-security.kubernetes.io/enforce: restricted`;
- include a ResourceQuota and a LimitRange for that namespace (§8);
- expose traffic only through HTTPRoutes whose `parentRefs` point to Gateway `public` in
  namespace `gateway`, and that always set `hostnames` (§4). No route may match all hostnames.
  A route may set its own `timeouts` (for example for large downloads).

**Checking the rules.** This repository provides `tools/check_app_layer.py`, which reads rendered
manifests on standard input and reports every violation of this section and of the pod rules of
§6:

```bash
kubectl kustomize deploy/k8s/overlays/local | python3 platform/tools/check_app_layer.py --namespace zonebreaker
```

It needs Python 3.10+ and PyYAML (preinstalled on GitHub's Ubuntu runners). Every project runs it
on each of its overlays in CI, from a checkout of this repository at the pinned tag (§9). Projects
add their own checks on top (quota fit, probe paths, engine memory); order-ops keeps its pytest
versions of the same rules. The cloud overlay is checked with `--cloud` as well, which adds the
public-route rule of §10.

### 3.2 The Gateway

- One Gateway, `public`, in namespace `gateway`.
- Listeners accept routes only from namespaces labelled `gateway-access: "true"`.
- The Envoy Service is `type: LoadBalancer` (Envoy Gateway's default); ServiceLB publishes it on
  the node's ports 80 and 443.
- **Listeners:**

  | Environment | Listeners |
  |---|---|
  | Local and CI | `http`, port 80, published on `127.0.0.1:8088` |
  | Local, LAN mode on (§4.1) | also `lan`, HTTPS, port 443, hostname `*.<lan-domain>`, published on `0.0.0.0:8443` |
  | Cloud | HTTP and HTTPS; HTTP redirects to HTTPS; certificates from Let's Encrypt via cert-manager. **Open:** exact listener and certificate layout, decided in the cloud phase |

- **The gateway passes traffic through unchanged.** It adds no response headers (in particular no
  COOP/COEP, which zonebreaker's single-threaded web export does not need), does not cache, does
  not rewrite `Content-Type` or compress, and passes every method and body as sent (chess-coach's
  Apple sign-in callback is a cross-site form POST). Projects set their own headers in their
  responses. A header for every project would be a decision recorded here first.
- **Timeouts and sizes:** static downloads of tens of MB (zonebreaker's `.wasm` and `.pck`) must
  complete on a slow phone connection. **Measured in Phase 3:** Envoy Gateway ends every response
  15 s after the request by default (Envoy's route timeout; access log `response_timeout`, flag
  `UT`), so a 50 MB file at 1 MB/s was cut. The platform keeps that default: a project whose route
  serves large files raises the timeout on that route's rule (`timeouts.request`, for example
  `300s`), as the check app does. `make verify-lan` downloads 50 MB at 1 MB/s to prove it.

## 4. Hostnames and ports

| Project | Local | Local, LAN mode | Cloud |
|---|---|---|---|
| homepage | `localhost` | `home.<lan-domain>` | `<domain>` |
| order-ops | `order-ops.localhost` | (not needed) | `order-ops.<domain>` |
| zonebreaker | `zonebreaker.localhost` | `zonebreaker.<lan-domain>` | `zonebreaker.<domain>` |
| chess-coach | `chess.localhost` | `chess.<lan-domain>` | `chess.<domain>` |

- **Cloud domain: `lcxwork.com`** (decided 2026-12-11, §14 Q1), so `<domain>` above is
  `lcxwork.com`: `chess.lcxwork.com`, `zonebreaker.lcxwork.com`, `order-ops.lcxwork.com`, and
  the apex for homepage. Registered at Namecheap with WHOIS privacy and auto-renew; DNS is
  hosted on Cloudflare's free plan (nameservers `emely` and `gerald.ns.cloudflare.com`). Each
  project's cloud overlay sets its own hostname; nothing else hard-codes the domain.
- Locally the cluster entry is `http://<host>:8088`. Port 8088 is published by k3d
  (`127.0.0.1:8088:80@loadbalancer`, reachable only from this machine); it is a setting
  (`HOST_HTTP_PORT`) because 8080 is often taken.
- `http://*.localhost` is a secure context in browsers, so features that need one (service
  workers, the Godot web loader, fullscreen) work on the developer's machine without HTTPS.
- Hostnames are a setting of each project's overlay; the base never hard-codes a domain.
- **Name resolution on Windows.** Browsers and curl resolve `*.localhost` to 127.0.0.1, but the
  Windows resolver does not: Python (httpx, requests) and other programs that use it fail with
  "getaddrinfo failed". Such clients need one line per hostname in the hosts file
  (`C:\Windows\System32\drivers\etc\hosts`, admin rights), for example
  `127.0.0.1 order-ops.localhost`. `make hosts` in this repository prints the lines to add; it
  does not edit the file. Browser-only projects (zonebreaker) need no line. Tests and CI use
  `curl --resolve` or a `Host` header instead.

### 4.1 LAN mode: testing on a phone

Phones cannot reach `127.0.0.1`, and `http://<LAN IP>` is not a secure context, so web apps that
need one (zonebreaker's game, PWAs) do not start there. LAN mode adds an HTTPS entry for the local
network, off by default:

- `make lan` (with `LAN_IP=<address>` if the detected one is wrong):
  - publishes `0.0.0.0:8443 → 443` on k3d's load balancer (`LAN_HTTPS_PORT`);
  - sets the LAN domain to `<ip with dashes>.sslip.io`, for example `192-168-0-17.sslip.io`. Public
    DNS (sslip.io) resolves `zonebreaker.192-168-0-17.sslip.io` to `192.168.0.17`, so routing by
    hostname still works;
  - creates a wildcard certificate `*.<lan-domain>` with [mkcert](https://github.com/FiloSottile/mkcert)
    as Secret `gateway/lan-tls`; the phone trusts it after installing mkcert's root CA once
    (a self-signed certificate is not enough: browsers do not register service workers on
    certificate errors);
  - adds the `lan` listener (§3.2) and writes `lanDomain` to the ConfigMap `gateway/platform-info`
    (which `make up` creates empty).
  - It checks first that the port is free (`LAN_HTTPS_PORT=<port>` chooses another): k3d v5.9.0
    leaves its load balancer stopped when publishing a port fails, which would take 8088 down
    for every project.
- **Ownership.** The platform layer and LAN mode are applied with server-side apply as two field
  managers, `platform` and `platform-lan`. Gateway listeners merge by name, so `make up` keeps the
  `lan` listener and `make lan-off` removes only what LAN mode added.
- `make lan-off` removes the listener, the Secret, the `lanDomain` key and the port.
- `make lan-ca` prints where mkcert's root certificate is; the README describes installing it on
  Android and iOS. `make lan` does not run `mkcert -install` on the host.
- `make verify-lan` serves the check app at `check.<lanDomain>`, connects to the LAN address with
  mkcert's root certificate, and runs the slow download of §3.2. The platform CI runs `make lan`,
  `make up`, `make verify-lan` and `make lan-off`.
- **Projects opt in.** A project that wants phone access reads `lanDomain` from
  `gateway/platform-info` in its `make deploy` and, when it is set, adds `<name>.<lanDomain>` to
  its HTTPRoute's `hostnames`. Projects that do not opt in are not reachable from the LAN.
- The address is then `https://zonebreaker.192-168-0-17.sslip.io:8443`. When the machine's IP
  changes, run `make lan` again and redeploy the opted-in projects (a DHCP reservation avoids
  this).
- **Limits:** use LAN mode only on a trusted network (Windows asks for a firewall rule; allow
  private networks only). Some routers block public DNS answers that point to private addresses
  ("DNS rebinding protection"); there the phone needs another DNS server or a router exception.

## 5. Images

- Local and CI images are built for the machine that builds them. The cloud image is built for
  `linux/arm64` only, natively on an arm64 runner, and published to GHCR by CI's `publish` job
  (§9): the cloud node is the only consumer of GHCR, and it is arm64. Developer machines never
  push to GHCR and need no write token (decided 2026-12-11).
- Tag: the git short SHA, plus `-dirty-<epoch>` when the working tree has uncommitted changes.
  Never `latest`, never a fixed tag such as `local` or `dev` in a deployed manifest: a tag that does
  not change does not trigger a rollout. (A project may keep a placeholder tag in its overlay that
  `make deploy` replaces before applying, as order-ops does.) Every project is a git repository.
- Registries:

  | Environment | Registry | How the cluster gets the image |
  |---|---|---|
  | Local | `localhost:5005` (registry container `apps-registry`, created by `make up`) | `docker push localhost:5005/<image>:<tag>`; the node pulls the same reference through a registry mirror |
  | CI | the same, in the CI cluster made by `make up` | as locally |
  | Cloud | GHCR (`ghcr.io/<owner>/<image>`) | published by CI (§9 `publish`), tag = the commit's short SHA; the node pulls private packages with its own credentials (§14 Q6) |

  The image reference in manifests is `${REGISTRY}/<image>:<tag>`, filled in by the overlay or
  the deploy command. `k3d image import` is the fallback if the registry causes problems.
- A project's build may need steps before `docker build` (zonebreaker exports the Godot game,
  chess-coach builds its frontend); they belong to its `make image`.
- Runtime rules: slim base, non-root user, read-only root file system (writable paths as
  `emptyDir` volumes), all capabilities dropped, `seccompProfile: RuntimeDefault`, no secrets in
  the image.

## 6. Workload standards

- **Pod settings:** `automountServiceAccountToken: false` and `enableServiceLinks: false` on every
  pod (Jobs included). Service links inject a variable per Service, so a Service named
  `chess-coach` produces `CHESS_COACH_PORT=tcp://…`, which collides with settings prefixed
  `CHESS_COACH_` and crashed the pod.
- **Probes:** liveness checks only the process; readiness also checks required dependencies (for
  example the database, or that a bundled engine binary starts). A dependency outage must make pods
  unready, not restart them.
- **Resources:** every container, init containers and Jobs included, sets requests and limits for
  CPU and memory.
- **Rollouts:**
  - Default: `strategy: RollingUpdate` with `maxUnavailable: 0`, `maxSurge: 1`, and a short
    `preStop` pause, so a release has no downtime.
  - Exception: `strategy: Recreate` when the project's SPEC names a **single-writer reason** (for
    example SQLite on one volume, or background work that two pods would run twice), and accepts the
    short outage during a release. The project's SPEC also says what would let it switch back
    (chess-coach: PostgreSQL plus claiming review jobs in the database).
- **Migrations and one-off tasks:** Jobs, not init containers of the app, run by `make deploy`
  before the new version serves:
  - with rolling updates: apply everything except the Deployment, run the Job to completion, then
    apply the Deployment. A failed migration leaves the old pods serving, and migrations must stay
    backward-compatible with the old code (add first, remove later);
  - with `Recreate`: scale the Deployment to zero, run the Job, then apply the Deployment. No old
    code runs on the new schema, so migrations need not be backward-compatible.
- **State:** each project keeps its own database inside its namespace. Deleting the namespace
  deletes the project's data. A shared database server is a later option (§13), not the default.
- **Storage:** PersistentVolumeClaims (also StatefulSet `volumeClaimTemplates` and ephemeral
  volumes) do not set `storageClassName`, not even `""`, so they get the cluster's default storage
  class (`local-path` in k3s today, something else on another cluster). The platform chooses the
  default; `tools/check_app_layer.py` rejects the field.
- **PostgreSQL:** projects copy `templates/postgres.yaml` from this repository (StatefulSet,
  headless Service `postgres`, PVC, `pg_isready` probes, restricted security context, data in a
  subdirectory of the volume) and keep the copy in their base. A copy, not a remote Kustomize
  base, so a project's manifests render offline and it upgrades on its own schedule.
  - Placeholders: `PROJECT_NAMESPACE` (the namespace) and `PROJECT_DB` (database user and name);
    the header of the template shows the `sed` command.
  - The password comes from the project's Secret `<project>-secrets`, key `postgres-password`.
  - Resources: requests 100m / 256Mi, limits 250m / 512Mi. A project may change them in its copy
    to fit its quota (§8). order-ops' copy predates the template (key `POSTGRES_PASSWORD`, limits
    1 CPU / 1Gi); it keeps it.
  - The template fixes the major version (`postgres:16`) for all projects; a major upgrade is done
    here first and then in each project, with a dump and restore.
  - `make test` runs the template through the rule checker; `make verify-postgres` (also in CI)
    starts it in a namespace with the restricted profile and runs a query.
  - In the cloud every database has a nightly backup from `templates/postgres-backup.yaml` (§10).
- **Secrets:** one Secret per project named `<project>-secrets`. Its keys are documented in the
  project's SPEC and are the same in every environment; only the source differs (§7). Optional
  keys are allowed (the app then runs without that feature). Keys are read one by one
  (`secretKeyRef`), not with `envFrom`, so a key that is not a valid variable name, such as
  `.htpasswd` for basic auth (§10), can live in the same Secret.

## 7. Project repository layout

```
deploy/
  k8s/
    base/              application layer, environment-neutral (§3.1)
    overlays/
      local/           hostnames *.localhost, local registry, dev Secret from secret.env
      cloud/           hostnames *.<domain>, GHCR, replicas and sizes for the VM
```

- CI uses the `local` overlay; no separate overlay unless needed.
- Local Secrets come from a git-ignored `secret.env` through a Kustomize `secretGenerator`.
  **Open:** cloud Secrets (created by a script from a password manager, Sealed Secrets, or SOPS),
  decided in the cloud phase.

### 7.1 Make targets every project provides

| Target | What it does |
|---|---|
| `make image` | Build the image for the current machine (with any build steps before it), tagged as in §5 |
| `make deploy` | Build, push to `REGISTRY`, run migrations (§6), apply the overlay with the new tag, wait for the rollout; add the LAN hostname if the project opted in (§4.1) |
| `make undeploy` | Delete the project's namespace (and with it the project's data) |
| `make status` | Pods, routes and recent events of the project's namespace |

Variables with defaults: `CONTEXT` (`k3d-apps`), `REGISTRY` (`localhost:5005`), `OVERLAY`
(`local`). Projects may add their own targets (for example `make deploy-seed`).

With `OVERLAY=cloud`, `make deploy` does not build or push: it deploys
`ghcr.io/<owner>/<image>:<short SHA of HEAD>`, which CI published. It refuses a working tree with
uncommitted changes and a HEAD that is not on `origin/main`, since CI has published no image for
those.

### 7.2 Make targets of this repository

| Target | What it does |
|---|---|
| `make up` | Create the k3d cluster `apps` with the pinned k3s, the registry and port 8088, then install the platform layer; keeps what already exists |
| `make down` | Delete the cluster and the registry |
| `make status` | Nodes, gateway, all routes and all namespaces' quotas |
| `make hosts` | Print the hosts-file lines for the local hostnames (§4) |
| `make test` | Render the platform overlays, run the rule checker's own tests |
| `make verify` | Deploy a check app through the registry and the gateway, check 200 and 404, remove it |
| `make lan` / `make lan-off` | Turn LAN mode on or off (§4.1) |
| `make lan-ca` | Print where mkcert's root certificate is, to install on a phone |
| `make verify-lan` | Check app over the LAN listener plus a slow 50 MB download (§3.2, §4.1) |
| `make verify-postgres` | Run `templates/postgres.yaml` in a restricted namespace, query it, remove it |
| `make verify-basic-auth` | Check app behind `templates/basic-auth.yaml`: 401 without and with a wrong password, 200 with the right one |
| `make verify-backup` | `templates/postgres-backup.yaml` against a stand-in bucket: stored, a refused upload fails, restored over damaged data |
| `make backup-restore-check DUMP=<file>` | The restore drill (§10): a downloaded dump into a throwaway local database, rows per table |
| `make cloud-backup-url PROJECT=<ns> EXPIRES=<date>` | Store the project's bucket URL from a hidden prompt (Secret `postgres-backup`) |
| `make cloud-backup PROJECT=<ns>` | Back the project's database up now, for example before a migration |
| `make cloud-table-counts PROJECT=<ns>` | Rows per table in the cloud, to compare with a drill |
| `make cloud-host` | Cloud VM: firewall, updates and k3s at the pinned version (`cloud/host-setup.sh`, idempotent) |
| `make cloud-reboot` | Reboot the cloud VM and wait until its node is Ready |
| `make cloud-kubeconfig` | Add context `oci` (API through the tunnel) to the developer's kubeconfig |
| `make cloud-tunnel` | SSH tunnel from `127.0.0.1:16443` to the VM's Kubernetes API; keep it running |
| `make cloud-up` | Envoy Gateway, cert-manager and `k8s/overlays/cloud` on context `oci` (idempotent) |
| `make cloud-dns-token` | Store the Cloudflare token for cert-manager from a hidden prompt (`tools/put_secret.py`) |
| `make cloud-ghcr-token` | Node-wide `ghcr.io` credentials in k3s's `registries.yaml` from a hidden prompt; restarts k3s |
| `make cloud-status` | Certificate, Gateway, routes and quotas in the cloud; fails when a database backup is missing or overdue |
| `make cloud-verify` | Check app at `https://check.lcxwork.com`: 200 over HTTPS, 301 over HTTP, 404 for an unknown name, then removed |

## 8. Resource budget

The cloud VM has 2 OCPU (2 cores) and 12 GB (§10). Starting quotas per namespace, tuned later:

| Namespace | CPU requests | Memory requests | CPU limits | Memory limits |
|---|---|---|---|---|
| system and platform (k3s, Envoy, later cert-manager) | ~0.5 | ~1.5 Gi | n/a | n/a |
| order-ops | 500m | 1Gi | 3000m | 2560Mi |
| chess-coach | 600m | 1Gi (cloud: 1152Mi) | 2000m (cloud: 2250m) | 3Gi |
| zonebreaker | 100m | 128Mi | 500m | 512Mi |
| homepage | 50m | 64Mi | 250m | 256Mi |
| **Sum** (cloud) | ~1.75 | ~3.8 Gi | | |

- Each project sizes its quota for the worst moment of a release, not for steady state. Counted
  at that moment:
  - with rolling updates: the extra pod of the rollout (`maxSurge`) **and** an old pod that still
    counts while it terminates;
  - any Job that runs at the same time. Running the migration Job before the rollout (§6) keeps the
    two apart;
  - with `Recreate`: one app pod, or the Job while the app is scaled to zero.

  Otherwise new pods are refused with "exceeded quota". Each project's SPEC shows its calculation
  and its tests check it; the table follows them (order-ops: its SPEC §14.3; chess-coach: its
  platform requirements §3.2; zonebreaker: four pods during a rollout, each requesting 20m / 32Mi
  with limits 120m / 128Mi, so 80m / 128Mi requested and 480m / 512Mi as limits; memory is exactly
  at the quota, so a sidecar or a larger memory limit needs a quota change first).
- **Quotas with no headroom.** Two projects reach their memory-request quota exactly at the worst
  moment of a release, so any larger memory request must raise the quota first:
  - zonebreaker: 128Mi of 128Mi (above);
  - chess-coach, during a rolling update: PostgreSQL 256Mi plus two app pods of 384Mi = 1024Mi
    of 1Gi; CPU 500m of 600m. While the migration Job runs (before the rollout): 400m / 768Mi.
    A nightly backup (§10) at the worst moment adds 100m / 64Mi, with limits 500m / 256Mi, so
    the cloud overlay, the only one with the CronJob, raises the quota to 1152Mi of memory
    requests and 2250m of CPU limits (1750m for the rollout plus 500m).
- Requests must fit the node (sum of CPU requests ≤ about 1.8 cores, today ~1.75). Limits may
  exceed it; that is overcommit, acceptable for low-traffic personal projects.
- chess-coach is CPU-bound (engine analysis) and caps its own concurrency (engine pool size, one
  thread per engine) so it cannot starve the others; its quota enforces the upper bound.
- The same quotas apply locally, so a project that does not fit the budget fails locally first.

## 9. CI

Each project's pipeline has:

1. **test**: lint and tests, plus `tools/check_app_layer.py` on every rendered overlay (§3.1).
2. **deploy-smoke**: check out this repository at a pinned tag (`PLATFORM_REF`), run its
   `make up` to create a throwaway cluster with the pinned k3s, deploy the project with its own
   `make deploy`, and send requests through the gateway with
   `curl --resolve <host>:8088:127.0.0.1` (§4). Secrets used by the test go to files and masked
   variables, never to the log.
3. **arm64**: build the arm64 image on a GitHub-hosted arm64 runner (`ubuntu-24.04-arm`, available
   to private repositories since January 2026 and counted against the plan's free minutes) and
   start the container once. Projects with architecture-specific code add a check that proves it
   works (chess-coach: a fixed `stockfish bench` whose node count must equal the amd64 build's).
   Running the full deploy-smoke on arm64 is optional.
4. **publish**: only on a push to `main`, after the jobs above pass. On `ubuntu-24.04-arm`, build
   the arm64 image and push `ghcr.io/<owner>/<image>:<short SHA>` with the workflow's own
   `GITHUB_TOKEN` (`permissions: packages: write`); no personal token. The package stays private
   unless the project decides otherwise (§14 Q6). The arm64 job may build once and let publish
   push that build.

This repository is public (it contains no secrets), so project pipelines can check it out at a tag
without a token. Tags follow `v<major>.<minor>.<patch>`; a change that breaks a project's
deployment raises the minor version while the platform is below 1.0.

## 10. Cloud

- **The VM** (created 2026-12-11): Oracle Cloud, home region Toronto (`ca-toronto-1`, one
  availability domain), `apps-1`, Ampere A1 with 2 OCPU and 12 GB, Ubuntu 24.04 aarch64, 100 GB
  boot volume, VCN `apps-vcn` with public subnet `apps-public`, reserved public IP
  `140.238.143.247`. All of it is within Always Free. The free-tier account got "out of host
  capacity" for A1 even at 1 OCPU, so the account was upgraded to Pay As You Go, which keeps
  Always Free and has a $1 monthly budget alert; nothing outside Always Free is to be created.
- **VM size and cost.** It ran with 4 OCPU and 24 GB until 2026-12-25. Oracle's pages disagree on
  the free A1 allowance: the Always Free page says 1,500 OCPU-hours and 9,000 GB-hours a month (2
  OCPU, 12 GB), the A1 page and the price list 3,000 and 18,000. The VM is sized for the lower
  one, which it nearly fills (1,488 and 8,928 in 31 days), so no second A1 VM. Cost Analysis shows
  which applies.
- **k3s** at the pinned version (`K3S_VERSION`, the release of `k3d/cluster.yaml`'s image) with
  `--disable=traefik`; ServiceLB stays and binds the Envoy Service to the node's 80 and 443, as
  k3d's load balancer does locally. `make cloud-host` runs `cloud/host-setup.sh` over SSH:
  firewall, package upgrades, daily unattended security updates, k3s.
- **Firewall.** The VCN security list allows 80 and 443 from anywhere and 22 (key-only login)
  from anywhere for now; limiting 22 to the owner's address is open, since a home address
  changes. Oracle's image rejects everything else in iptables, and forwards nothing: the setup
  script adds 80, 443 and the pod and service ranges (10.42.0.0/16, 10.43.0.0/16) before the
  final REJECT and removes the FORWARD REJECT, in `/etc/iptables/rules.v4` and in the live table.
- **Kubernetes API** (6443) is not exposed. `make cloud-tunnel` forwards `127.0.0.1:16443` to it
  over SSH, and `make cloud-kubeconfig` adds context `oci` pointing there.
- **HTTPS** (done 2026-12-11). `make cloud-up` installs the same Envoy Gateway as locally and
  cert-manager (`CERT_MANAGER_VERSION`, v1.21.3), then `k8s/overlays/cloud`: ClusterIssuer
  `letsencrypt` (DNS-01 through Cloudflare, no ACME e-mail), Certificate `gateway/lcxwork` for
  `lcxwork.com` and `*.lcxwork.com` (ECDSA, Secret `lcxwork-tls`, renewed 30 days before expiry),
  and Gateway `public` with two listeners: `https` on 443 with that certificate for every project
  namespace, and `http` on 80 that admits only the redirect route `gateway/https-redirect` (301 to
  HTTPS). Project routes need no `sectionName`: they attach to `https` and are refused by `http`.
  The Cloudflare token is the Secret `cert-manager/cloudflare-api-token`, set with
  `make cloud-dns-token`. DNS: A records for `lcxwork.com` and `*.lcxwork.com` to the reserved IP,
  DNS only. `make cloud-verify` checks it all from the internet with `check-cloud/`.
- Projects deploy with the same targets using `CONTEXT=oci OVERLAY=cloud`, from a pushed commit
  whose image CI has published (§5, §9).
- Apps that need their public address (sign-in callbacks) get it from their cloud overlay, for
  example `https://chess.<domain>`. OAuth providers accept only HTTPS callbacks, so sign-in waits
  for this phase.
- **Every public route is protected or declared public.** In the cloud overlay each HTTPRoute
  either is the target of a `SecurityPolicy` (basic auth or OIDC, §3.1) or carries the annotation
  `platform.lcxwork.com/public` whose value says why it may be open, for example:

  ```yaml
  metadata:
    annotations:
      platform.lcxwork.com/public: "static web game, no user data, no paid backend"
  ```

  Open is right for content meant for anyone with nothing to protect (zonebreaker) or for an app
  with its own authentication (order-ops' API keys, chess-coach's Google sign-in). A project with
  data or a paid backend and no accounts of its own needs a `SecurityPolicy`. `check_app_layer.py --cloud` rejects
  routes that have neither; a `BackendTrafficPolicy` (for example a rate limit) does not count as
  protection but is a good addition to a public route.
- **Decided** (§14): domain `lcxwork.com` on Cloudflare DNS; TLS by cert-manager with a DNS-01
  wildcard certificate; Secrets created by a script, GHCR credentials on the node; no load balancer in
  front of the VM, whose reserved public IP the DNS records point to.
- **Database backups** (§14 Q4). Each project with a database copies `templates/postgres-backup.yaml`
  into its cloud overlay: a CronJob at 08:30 UTC that runs `pg_dump` (custom format), reads the
  dump back with `pg_restore`, and uploads it to the private Object Storage bucket `apps-backups`
  in Toronto, outside the VM.
  - Objects: `<project>/daily/<UTC time>.dump`, and on the first of a month also
    `<project>/monthly/<UTC time>.dump`. Two lifecycle rules per project, each limited to its
    prefix, delete daily dumps after 35 days and monthly ones after 400; they need the IAM policy
    `Allow service objectstorage-ca-toronto-1 to manage object-family in tenancy`. A 30-day
    retention rule on the bucket, not locked, blocks overwriting and deleting; object versioning
    stays off, since a bucket cannot have both.
  - Access: one pre-authenticated request per project that can only write objects below
    `<project>/`. It is the key `url` of the Secret `postgres-backup`, stored with
    `make cloud-backup-url`; it is the platform's, so it is not part of `<project>-secrets`. No
    Oracle credential is in the cluster, and a leaked URL can neither read nor delete a backup. It
    expires; the date is an annotation of the Secret, and a new URL is needed before it.
  - Monitoring: `make cloud-status` fails when a database has no backup, the last success is older
    than 26 hours, or the URL ends within 30 days. Nothing sends a message by itself yet (§13).
  - Drill: download a dump in the Oracle console, `make backup-restore-check DUMP=<file>`, and
    compare with `make cloud-table-counts`. Done once when a project's backup goes live, then every
    quarter; the downloaded file is also a copy outside Oracle.
  - Real restore, only with the owner's approval because it overwrites live data: run
    `make cloud-backup` first, scale the app to zero, then pipe the dump into
    `kubectl exec -i postgres-0 -- pg_restore --clean --if-exists --no-owner --single-transaction`
    with the database's user and name, and scale the app up again. `--clean` keeps tables that did
    not exist at the time of the dump; to go back across a migration, recreate the schema `public`
    first and deploy the app version that matches the dump.
  - Live: chess-coach since 2026-12-25 (UTC), URL valid until 2027-12-24. First drill the same
    day: all 17 tables restored with the same row counts as the live database. Next: March 2027.
  - Up to 24 hours of data can be lost. Run `make cloud-backup` before deploying a migration.
  - Quota: 100m / 64Mi requested (limits 500m / 256Mi) while it runs, possibly during a rollout.
- **Basic auth:** projects copy `templates/basic-auth.yaml` into their cloud overlay
  (placeholders `PROJECT_NAMESPACE` and `PROJECT_ROUTE`). It is a `SecurityPolicy` on the
  project's route that reads users from its Secret `<project>-secrets`, key `.htpasswd` (the name
  Envoy Gateway requires). Envoy accepts only SHA entries (`htpasswd -nbs <user> <password>`,
  unsalted SHA-1), so passwords are long and random and not reused; HTTPS makes them safe on the
  wire. `make verify-basic-auth` (also in CI) checks 401 without and with a wrong password and
  200 with the right one. When a project gets its own accounts, it removes the file and declares
  the route public instead.
- **Planned for the cloud phase:** an OIDC example when a project needs single sign-on.

## 11. Migrating the existing projects

Common checklist for each project:

- [x] Remove gateway pieces from the manifests (Gateway, GatewayClass, EnvoyProxy, NodePort and
      LoadBalancer Services, host ports, the project's own TLS port and certificate).
- [x] Add the namespace labels, ResourceQuota and LimitRange (§3.1, §8).
- [x] Add HTTPRoutes to `gateway/public` with hostnames (§4).
- [x] Pod settings of §6, including `enableServiceLinks: false`.
- [x] Rename the overlay to `local`, add an empty-shell `cloud` overlay.
- [x] Tag images as in §5 and deploy through the local registry.
- [x] Provide the make targets of §7.1.
- [x] Run `tools/check_app_layer.py` in CI, update CI to §9, update the README.
- [x] Delete the old per-project kind cluster.

All three existing projects have completed the list (order-ops 2026-12-10, zonebreaker and
chess-coach 2026-12-11); homepage will start with this structure.

Project notes:

- **order-ops** (done in its Phase 9): application layer only; migrations run before the rollout;
  the MCP server on the host needs the hosts-file line for `order-ops.localhost` (§4). No LAN
  access needed.
- **zonebreaker** (done 2026-12-11): static nginx (`nginx-unprivileged`), no database, no Job,
  no Secret. ClusterIP Service, HTTPRoute with `timeouts.request` for the `.wasm` and `.pck`
  downloads (§3.2), two replicas with a CPU limit of 120m each (§8), and LAN mode (§4.1) for
  phone testing, which replaced its own 8443 port. Its CI exports the game with Godot before
  building the image. For the cloud (decided 2026-12-11): its route is declared public (§10),
  and its image stays private on GHCR, pulled with the node's credentials (§14 Q6), because the image
  bundles the CraftPix assets as files.
- **chess-coach** (done 2026-12-11, in two steps): one FastAPI process with a Stockfish pool.
  First on SQLite with `Recreate`; then PostgreSQL from `templates/postgres.yaml` (identical to
  the template), the SQLite data imported once, Alembic migrations as a Job before the rollout
  (§6), review jobs claimed in the database, and rolling updates. In the cloud its route is
  behind `templates/basic-auth.yaml` (decided 2026-12-11) until its own account system (its SPEC
  §13) exists; then the SecurityPolicy goes and the route is declared public (§10). Backups come
  with the cloud phase. Its LLM provider is the Claude API.
- **homepage**: starts with this structure.


## 12. Phases of this repository

1. **Local platform** (done): k3d cluster with pinned k3s and registry, Envoy Gateway, Gateway
   `public`, `make up/down/status/hosts/test/verify`, CI that runs `make up` in a throwaway
   cluster.
2. **First project migrated**: order-ops moved to the new structure (done), `enableServiceLinks`
   and route policies added to the rules, `tools/check_app_layer.py` with its own tests, first tag
   `v0.1.0`.
3. **LAN mode** (done): `make lan` / `make lan-off` / `make lan-ca` / `make verify-lan`,
   `gateway/platform-info`, mkcert certificate, the large-download check of §3.2 (which found the
   15 s default), documentation for installing the root CA on Android and iOS.
4. **Remaining projects**: zonebreaker (done), chess-coach (done, on PostgreSQL from
   `templates/postgres.yaml` of `v0.3.0`), then homepage.
5. **Cloud**: k3s on the A1 VM (done), cloud overlay of the platform with HTTPS and
   cert-manager (done), the basic-auth template (done, `v0.5.0`), GHCR credentials on the node
   (done), images published by CI (zonebreaker done), Secrets, the backup CronJob template (done), first
   public deployment (zonebreaker at https://zonebreaker.lcxwork.com, 2026-12-11).

## 13. Later

A message when a backup fails or stops (today only `make cloud-status` shows it); shared
PostgreSQL server with one database per project; centralized logs and metrics (for example
Loki and Prometheus); GitOps (Argo CD or Flux) for the cloud cluster; NetworkPolicies between
namespaces, with default-deny egress and an allow list per project, written in each project's SPEC
(chess-coach: `api.anthropic.com` for the Claude API and DNS now; Google's and Apple's sign-in
endpoints later). Plain NetworkPolicies match IP addresses, not hostnames, so an allow list by
name needs an egress proxy or a CNI with DNS-aware policies; deciding that is part of this item.

## 14. Open questions

1. ~~Domain name.~~ **Decided:** `lcxwork.com`, DNS on Cloudflare (§4).
2. ~~Cloud Secrets.~~ **Decided:** a script, not Sealed Secrets or SOPS (one cluster, one
   maintainer). Each project's `make cloud-secret` reads the values from the developer's password
   manager (or prompts for them, without echoing) and applies `<project>-secrets` through the SSH
   tunnel (context `oci`). No secret value is written to git, to the shell history or to a file
   outside the git-ignored local one. `make cloud-secret` is each project's own target;
   the platform fixes only the conventions here. Known keys so far: chess-coach `llm-api-key`,
   `postgres-password` and `.htpasswd` (basic auth, §10); order-ops its two keys (its SPEC). The platform's own secret is the
   Cloudflare API token for cert-manager (Q3). Revisit when there is a second maintainer or a
   second cluster.
3. ~~TLS listener and certificate layout.~~ **Decided:** cert-manager with Let's Encrypt; one
   wildcard certificate `*.lcxwork.com` plus the apex, issued through DNS-01 with a Cloudflare API
   token limited to Zone → DNS → Edit on `lcxwork.com`; one HTTPS listener on Gateway `public`
   using it, and the HTTP listener redirecting to HTTPS. Cloudflare records are "DNS only" (not
   proxied), so TLS ends at Envoy and §3.2's pass-through rule holds; a new project needs only its
   DNS record, no new certificate.
4. ~~Database backups.~~ **Decided:** a nightly `pg_dump` per project to Oracle Object Storage in
   the home region, through a write-only pre-authenticated request (§10). Within Always Free
   (10 GB of Standard storage on a paid account). Not encrypted with a key of our own on top of
   Oracle's encryption: losing that key would lose every backup.
5. ~~Network Load Balancer.~~ **Decided:** none for now. The VM gets a reserved public IP, the
   Cloudflare A records point to it, and k3s's ServiceLB publishes ports 80 and 443 on the VM.
   Reconsider only if the VM needs replacing without a DNS change or a second node is added.
6. ~~Private images.~~ **Decided:** private GHCR packages stay private. The node pulls them with
   one GitHub classic personal access token with only `read:packages` (GHCR does not accept
   fine-grained tokens), set as the `ghcr.io` credentials of k3s's `registries.yaml` by
   `make cloud-ghcr-token` (hidden prompt, file mode 600, restarts k3s; changed on 2026-12-11 from
   a `ghcr-pull` Secret per namespace). Every namespace can then pull, so manifests carry no
   `imagePullSecrets`; with one maintainer and a token that reads all of the account's packages
   anyway, per-namespace secrets would not isolate anything. When the token expires, rerun the
   target. Making a package public instead is the
   project's choice: chess-coach's image contains Stockfish (GPL), so publishing the image means
   publishing the corresponding source too.
7. **Claude API without a stored key (optional).** Instead of an `llm-api-key` Secret, a pod could
   exchange its Kubernetes ServiceAccount token for a short-lived Claude API token (identity
   federation). k3s's token issuer is only reachable inside the cluster, so the cluster's public
   signing key would be registered in the Claude Console by hand. This is a cluster-wide setting;
   whether to do it is decided in the cloud phase, after checking the Claude documentation.

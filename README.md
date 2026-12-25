# Platform

The shared Kubernetes platform for my projects (order-ops, zonebreaker, chess-coach, homepage):
one k3d cluster locally, throwaway k3d clusters in CI, and one k3s cluster in the cloud, all with
the same structure. [SPEC.md](SPEC.md) holds the conventions every project follows
([中文版](SPEC.zh.md)).

```mermaid
flowchart TB
    subgraph host ["Developer machine"]
        browser["browser, curl, MCP clients"]
        docker["docker push"]
    end
    subgraph k3d ["k3d cluster apps (k3s in Docker)"]
        lb["k3d load balancer<br/>127.0.0.1:8088 -> :80"]
        reg[("registry apps-registry<br/>localhost:5005")]
        subgraph gw ["namespace gateway (this repository)"]
            envoy["Envoy Gateway<br/>Gateway public, HTTP :80"]
        end
        subgraph apps ["one namespace per project (each project's repository)"]
            a["order-ops<br/>order-ops.localhost"]
            b["zonebreaker<br/>zonebreaker.localhost"]
            c["chess-coach<br/>chess.localhost"]
        end
    end
    browser --> lb --> envoy
    envoy -- "HTTPRoute by hostname" --> a
    envoy --> b
    envoy --> c
    docker --> reg
    reg -. "images" .-> apps
```

## What is in here

| Path | Contents |
|---|---|
| `k3d/cluster.yaml` | The local cluster: pinned k3s, port 8088, local registry, Traefik disabled |
| `k8s/base/` | Platform layer: namespace `gateway`, GatewayClass `envoy`, Gateway `public`, ConfigMap `platform-info` |
| `k8s/overlays/local` | Local and CI clusters (HTTP only) |
| `k8s/overlays/cloud` | Cloud cluster: HTTPS listener, HTTP redirect, wildcard certificate for lcxwork.com |
| `check-cloud/` | The check app for `make cloud-verify`: public image, `check.lcxwork.com` |
| `k8s/lan/` | LAN mode on and off: the `lan` HTTPS listener and `lanDomain` (SPEC §4.1) |
| `check/` | A minimal application used by `make verify` and `make verify-lan`, with a 50 MB file |
| `tools/check_app_layer.py` | Checks a project's rendered manifests against SPEC §3.1 and §6 |
| `tools/lan_ip.py` | Finds this machine's LAN address for `make lan` |
| `templates/postgres.yaml` | PostgreSQL 16 for projects to copy (SPEC §6) |
| `templates/postgres-backup.yaml` | Nightly backup of that database to Object Storage, for the cloud overlay (SPEC §10) |
| `templates/basic-auth.yaml` | Basic auth (SecurityPolicy) for a project's cloud route (SPEC §10) |
| `cloud/host-setup.sh` | Prepares the cloud VM: firewall, updates, k3s (SPEC §10) |
| `tools/cloud_kubeconfig.py` | Adds the cloud cluster to your kubeconfig as context `oci` |
| `tools/put_secret.py` | Sets one Secret key from a hidden prompt (the Cloudflare token, backup URLs) |
| `tools/backup_status.py` | Reports missing, overdue and expiring backups (`make cloud-status`) |
| `tools/verify_backup.py` | The checks of `make verify-backup` |

## Usage

Requirements: Docker, [k3d](https://k3d.io) (`winget install k3d.k3d`), kubectl, GNU make.

On Windows, run make from Git Bash, or from PowerShell as `& "C:\Program Files\Git\bin\bash.exe"
-lc "make -C /d/Work/platform <target>"`: started directly from PowerShell, make uses cmd and the
recipes fail.

```bash
make up       # cluster "apps", registry localhost:5005, Envoy Gateway, Gateway "public"
make test     # render, test the rule checker, check the check app (no cluster needed)
make verify   # push an image, serve it at check.localhost:8088, check 200 and 404, clean up
make status   # nodes, gateway, routes, quotas
make hosts    # hosts-file lines for the local hostnames
make down     # delete the cluster and the registry (all projects in it go too)
make lan      # LAN mode on: https://<name>.<ip>.sslip.io:8443 for phones (below)
make verify-lan  # check app over the LAN listener, plus a slow 50 MB download
make lan-off  # LAN mode off
make verify-postgres  # run templates/postgres.yaml in a restricted namespace, query it, remove it
make verify-backup  # templates/postgres-backup.yaml: store in a stand-in bucket, refuse, restore
make backup-restore-check DUMP=<file>  # restore a downloaded backup into a throwaway database
make verify-basic-auth  # check app behind templates/basic-auth.yaml: 401 without, 200 with the password
```

`make up` is idempotent: it keeps an existing cluster and re-applies the platform layer. Settings:
`HOST_HTTP_PORT` (8088), `REGISTRY_PORT` (5005), `CLUSTER` (apps), and `K3D=<path>` if k3d is not
on the `PATH` yet.

### The cloud VM

The cloud cluster is k3s on an Oracle Cloud A1 VM (SPEC §10), reached over SSH with the key in
`CLOUD_KEY` (default `~/.ssh/oci_apps`). Its Kubernetes API is not public: keep `make cloud-tunnel`
running in a terminal of its own and use context `oci`.

```bash
make cloud-host        # firewall, updates, k3s on the VM (idempotent)
make cloud-reboot      # after kernel updates: reboot and wait for the node
make cloud-kubeconfig  # add context "oci" to your kubeconfig (once, or after reinstalling k3s)
make cloud-tunnel      # 127.0.0.1:16443 -> the VM's 6443; leave it running
kubectl --context oci get nodes
make cloud-up          # Envoy Gateway, cert-manager, HTTPS listener and certificate (idempotent)
make cloud-dns-token   # once: the Cloudflare DNS token for cert-manager, at a hidden prompt
make cloud-verify      # https://check.lcxwork.com: 200, http 301, unknown name 404, then removed
make cloud-status      # certificate, gateway, routes, quotas, age of the database backups
make cloud-backup-url PROJECT=<ns> EXPIRES=<date>  # once a year: the bucket URL, hidden prompt
make cloud-backup PROJECT=<ns>        # back a database up now, e.g. before a migration
make cloud-table-counts PROJECT=<ns>  # rows per table, to compare with a restored backup
```

Projects need nothing for HTTPS: a route in the cloud overlay with an `*.lcxwork.com` hostname is
served with the wildcard certificate, and plain HTTP redirects to it.

### Hostnames on Windows

Browsers and curl resolve `*.localhost` to 127.0.0.1; the Windows resolver does not, so Python
clients (and other programs using it) need hosts-file lines. `make hosts` prints them; add them
to `C:\Windows\System32\drivers\etc\hosts` as administrator.

### LAN mode: testing on a phone

Phones cannot reach `127.0.0.1`, and plain `http://<LAN IP>` is not a secure context, so web apps
that need one do not start there. `make lan` (SPEC §4.1) adds an HTTPS entry for the local
network:

1. Requirements: [mkcert](https://github.com/FiloSottile/mkcert) (`winget install
   FiloSottile.mkcert`; `MKCERT=<path>` if it is not on the `PATH` yet).
2. `make lan` detects the LAN address (override with `LAN_IP=192.168.0.17`), publishes
   `0.0.0.0:8443`, creates a certificate for `*.<ip-with-dashes>.sslip.io` and adds the `lan`
   listener. It runs again safely; rerun it when the address changes.
   - The port must be free. zonebreaker's old kind cluster publishes 8443 until it moves to this
     platform; until then use `make lan LAN_HTTPS_PORT=9443`.
   - When Windows asks about the firewall, allow **private networks** only.
3. Trust mkcert's root certificate on the phone, once. `make lan-ca` prints where `rootCA.pem`
   is. Copy only that file; never copy `rootCA-key.pem`, which can sign certificates for any
   site.
   - **Android:** copy the file to the phone and rename it `rootCA.crt`. Settings → Security
     (or Security & privacy) → More security settings → Encryption & credentials → Install a
     certificate → CA certificate. Menu names differ between vendors; search Settings for
     "CA certificate". Chrome trusts certificates installed this way.
   - **iOS / iPadOS:** send the file by AirDrop or mail and open it; Settings shows "Profile
     Downloaded" → Install. Then Settings → General → About → Certificate Trust Settings →
     turn on full trust for the mkcert certificate.
   - **This computer's browsers** do not need it for `*.localhost`. `mkcert -install` would add
     the root certificate to the Windows certificate store; that is a choice for the machine's
     owner, not something `make lan` does.
4. Open `https://<name>.<ip-with-dashes>.sslip.io:8443` on the phone, for projects that opt in
   (below). Public DNS (sslip.io) answers with the LAN address. Some routers block such answers
   ("DNS rebinding protection"); then set another DNS server on the phone or add a router
   exception.
5. `make lan-off` removes the listener, the certificate Secret, `lanDomain` and the port.

`make verify-lan` serves the check app at `check.<lan-domain>` and connects to the LAN address
with mkcert's root certificate, then downloads 50 MB at 1 MB/s through the gateway.

### For projects

A project deploys its own namespace and an HTTPRoute to `gateway/public` (SPEC §3.1), pushes
images to `localhost:5005/<project>:<tag>` and uses the same reference in its manifests: the
cluster pulls it through a registry mirror. Its CI checks out this repository at a tag and runs
`make up` to get a throwaway cluster.

Every project checks its manifests with the shared rule checker (Python 3.10+ and PyYAML):

```bash
kubectl kustomize deploy/k8s/overlays/local | python3 platform/tools/check_app_layer.py --namespace <project>
# a manifest applied on its own, e.g. a seed Job: skip the namespace, quota and policy rules
python3 platform/tools/check_app_layer.py --namespace <project> --partial < deploy/k8s/overlays/local/seed-job.yaml
# the cloud overlay: also every route protected by a SecurityPolicy or declared public (SPEC §10)
kubectl kustomize deploy/k8s/overlays/cloud | python3 platform/tools/check_app_layer.py --namespace <project> --cloud
```

It prints one line per violation and exits 1, or prints `OK` and exits 0. In GitHub Actions:

```yaml
- uses: actions/checkout@v4
  with:
    repository: larrycxcx/platform
    ref: v0.1.0
    path: platform
- run: python3 -c "import yaml" 2>/dev/null || python3 -m pip install --user pyyaml
- run: kubectl kustomize deploy/k8s/overlays/local | python3 platform/tools/check_app_layer.py --namespace <project>
```

**Large downloads.** Envoy Gateway ends every response after 15 s by default, so a file of tens
of MB on a slow phone connection is cut. A route that serves such files raises its timeout:

```yaml
rules:
  - timeouts:
      request: 300s
    backendRefs: [...]
```

**LAN mode (opt-in).** A project that wants phone access reads the LAN domain in its
`make deploy` and, when it is set, adds `<name>.<lanDomain>` to its route's `hostnames`:

```bash
lan=$(kubectl --context k3d-apps -n gateway get configmap platform-info -o jsonpath='{.data.lanDomain}')
# empty: LAN mode is off, deploy with the local hostname only
```

**PostgreSQL.** Copy the template into the project's base, filling in the namespace and the
database user and name:

```bash
sed -e 's/PROJECT_NAMESPACE/chess-coach/g' -e 's/PROJECT_DB/chess_coach/g' \
    platform/templates/postgres.yaml > deploy/k8s/base/postgres.yaml
```

The database is then `postgres:5432` inside the namespace. Its password is the key
`postgres-password` of the Secret `<project>-secrets`; resources are 100m / 256Mi requested and
250m / 512Mi as limits, to be counted in the project's quota (SPEC §6, §8).

## License

[MIT](LICENSE)

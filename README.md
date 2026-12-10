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
| `k8s/base/` | Platform layer: namespace `gateway`, GatewayClass `envoy`, Gateway `public` |
| `k8s/overlays/local` | Local and CI clusters (HTTP only) |
| `k8s/overlays/cloud` | Cloud cluster; HTTPS and certificates come in the cloud phase |
| `check/` | A minimal application used by `make verify` |

## Usage

Requirements: Docker, [k3d](https://k3d.io) (`winget install k3d.k3d`), kubectl, GNU make.

```bash
make up       # cluster "apps", registry localhost:5005, Envoy Gateway, Gateway "public"
make verify   # push an image, serve it at check.localhost:8088, check 200 and 404, clean up
make status   # nodes, gateway, routes, quotas
make hosts    # hosts-file lines for the local hostnames
make down     # delete the cluster and the registry (all projects in it go too)
```

`make up` is idempotent: it keeps an existing cluster and re-applies the platform layer. Settings:
`HOST_HTTP_PORT` (8088), `REGISTRY_PORT` (5005), `CLUSTER` (apps), and `K3D=<path>` if k3d is not
on the `PATH` yet.

### Hostnames on Windows

Browsers and curl resolve `*.localhost` to 127.0.0.1; the Windows resolver does not, so Python
clients (and other programs using it) need hosts-file lines. `make hosts` prints them; add them
to `C:\Windows\System32\drivers\etc\hosts` as administrator.

### For projects

A project deploys its own namespace and an HTTPRoute to `gateway/public` (SPEC §3.1), pushes
images to `localhost:5005/<project>:<tag>` and uses the same reference in its manifests: the
cluster pulls it through a registry mirror. Its CI checks out this repository at a tag and runs
`make up` to get a throwaway cluster.

## License

[MIT](LICENSE)

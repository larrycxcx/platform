# The shared platform (SPEC.md). Requires Docker, k3d and kubectl; both tools can be given full
# paths, e.g. make up K3D=C:/path/to/k3d.exe.
K3D ?= k3d
KUBECTL ?= kubectl
CLUSTER ?= apps
CONTEXT = k3d-$(CLUSTER)
KCTL = $(KUBECTL) --context $(CONTEXT)
OVERLAY ?= local
HOST_HTTP_PORT ?= 8088
REGISTRY_PORT ?= 5005
REGISTRY = localhost:$(REGISTRY_PORT)
ENVOY_GATEWAY_VERSION ?= v1.10.0
# k3d's config with the variables above filled in; rewritten on every `make up`, git-ignored.
K3D_CONFIG = .k3d-cluster.yaml
# Local hostnames (SPEC §4); `make hosts` prints hosts-file lines for them.
HOSTS = localhost order-ops.localhost zonebreaker.localhost chess.localhost check.localhost
CHECK_IMAGE = $(REGISTRY)/platform-check:nginx-1.27
CHECK_SOURCE = nginxinc/nginx-unprivileged:1.27-alpine
# python3 where it works (Linux, macOS), python otherwise (Windows has a python3 stub).
PYTHON ?= $(shell python3 -c "" >/dev/null 2>&1 && echo python3 || echo python)
CHECK_LAYER = $(PYTHON) tools/check_app_layer.py
# The check app as it is deployed: the placeholder image replaced by the pushed one.
CHECK_APP = $(KUBECTL) kustomize check | sed 's|image: platform-check$$|image: $(CHECK_IMAGE)|'

.PHONY: help up down status hosts test verify

help:
	@echo "up      - create the k3d cluster, registry and port $(HOST_HTTP_PORT), install the platform layer"
	@echo "down    - delete the cluster and its registry (all projects in it go too)"
	@echo "status  - nodes, gateway, routes and quotas"
	@echo "hosts   - print hosts-file lines for the local hostnames (does not edit the file)"
	@echo "test    - render the overlays, test tools/check_app_layer.py, check the check app (no cluster)"
	@echo "verify  - deploy the check app through the registry and the gateway, then remove it"

# Idempotent: an existing cluster is kept, the platform layer is (re)applied.
up:
	@if $(K3D) cluster get $(CLUSTER) >/dev/null 2>&1; then \
		echo "Cluster $(CLUSTER) already exists."; \
	else \
		sed -e 's/^  name: apps$$/  name: $(CLUSTER)/' \
			-e 's/127.0.0.1:8088:80/127.0.0.1:$(HOST_HTTP_PORT):80/' \
			-e 's/5005/$(REGISTRY_PORT)/g' \
			k3d/cluster.yaml > $(K3D_CONFIG) \
		&& $(K3D) cluster create --config $(K3D_CONFIG) --wait --timeout 300s; \
	fi
	$(KCTL) apply --server-side --force-conflicts \
		-f https://github.com/envoyproxy/gateway/releases/download/$(ENVOY_GATEWAY_VERSION)/install.yaml
	$(KCTL) -n envoy-gateway-system wait --for=condition=Available deployment/envoy-gateway --timeout=300s
	$(KUBECTL) kustomize k8s/overlays/$(OVERLAY) | $(KCTL) apply -f -
	$(KCTL) -n gateway wait --for=condition=Programmed gateway/public --timeout=300s
	@echo "Platform ready: context $(CONTEXT), entry http://<host>:$(HOST_HTTP_PORT), registry $(REGISTRY)"

down:
	$(K3D) cluster delete $(CLUSTER)

status:
	$(KCTL) get nodes -o wide
	$(KCTL) get gateway,httproute -A
	$(KCTL) get resourcequota -A

hosts:
	@echo "# Add to C:\\Windows\\System32\\drivers\\etc\\hosts (as administrator) or /etc/hosts:"
	@for h in $(HOSTS); do echo "127.0.0.1 $$h"; done

test:
	$(KUBECTL) kustomize k8s/overlays/local > /dev/null
	$(KUBECTL) kustomize k8s/overlays/cloud > /dev/null
	$(PYTHON) -m unittest discover -s tools
	$(CHECK_APP) | $(CHECK_LAYER) --namespace platform-check

# Pushes an image to the local registry and serves it through the gateway at check.localhost,
# so a passing run proves the registry mirror, the namespace label selector and the route.
verify:
	docker pull -q $(CHECK_SOURCE)
	docker tag $(CHECK_SOURCE) $(CHECK_IMAGE)
	docker push -q $(CHECK_IMAGE)
	$(CHECK_APP) | $(KCTL) apply -f -
	$(KCTL) -n platform-check rollout status deployment/web --timeout=180s
	@for i in $$(seq 1 30); do \
		code=$$(curl -s -o /dev/null -w '%{http_code}' \
			--resolve check.localhost:$(HOST_HTTP_PORT):127.0.0.1 http://check.localhost:$(HOST_HTTP_PORT)/); \
		if [ "$$code" = 200 ]; then echo "check.localhost answered 200 through the gateway."; break; fi; \
		sleep 2; \
	done; \
	if [ "$$code" != 200 ]; then echo "Gateway check failed (last status $$code)."; exit 1; fi
	@code=$$(curl -s -o /dev/null -w '%{http_code}' \
		--resolve other.localhost:$(HOST_HTTP_PORT):127.0.0.1 http://other.localhost:$(HOST_HTTP_PORT)/); \
	if [ "$$code" = 404 ]; then echo "Unknown hostname gets 404, as expected."; \
	else echo "Unknown hostname returned $$code, expected 404."; exit 1; fi
	$(KCTL) delete namespace platform-check --wait=false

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
# The platform layer is applied server-side as field manager "platform", LAN mode as
# "platform-lan": each removes only its own fields (SPEC §4.1).
APPLY_PLATFORM = $(KCTL) apply --server-side --force-conflicts --field-manager=platform -f -
APPLY_LAN = $(KCTL) apply --server-side --force-conflicts --field-manager=platform-lan -f -

# LAN mode (SPEC §4.1). LAN_IP is detected; give it when the detected address is wrong.
MKCERT ?= mkcert
LAN_IP ?= $(shell $(PYTHON) tools/lan_ip.py)
LAN_DOMAIN = $(subst .,-,$(LAN_IP)).sslip.io
LAN_HTTPS_PORT ?= 8443
LAN_PORT_MAP = 0.0.0.0:$(LAN_HTTPS_PORT):443@loadbalancer
# mkcert's certificate and key for the Secret; git-ignored, overwritten by every `make lan`.
LAN_DIR = .lan
SERVERLB = k3d-$(CLUSTER)-serverlb
# Fails when the port is taken. Checked first because a failed `k3d cluster edit` leaves the
# load balancer stopped (k3d v5.9.0), which takes port 8088 down for every project.
PORT_FREE = $(PYTHON) -c "import socket, sys; socket.socket().bind(('0.0.0.0', int(sys.argv[1])))"
# The lanDomain the cluster has now (empty when LAN mode is off).
CURRENT_LAN_DOMAIN = $(KCTL) -n gateway get configmap platform-info -o jsonpath='{.data.lanDomain}'
# The download check: 50 MB at 1 MB/s takes about 50 s, longer than Envoy's usual 15 s.
SLOW_RATE ?= 1M
BIG_FILE_BYTES = 52428800
# templates/postgres.yaml filled in for a throwaway namespace (make test, make verify-postgres).
PG_CHECK_NS = platform-pg-check
PG_TEMPLATE = sed -e 's/PROJECT_NAMESPACE/$(PG_CHECK_NS)/g' -e 's/PROJECT_DB/check_db/g' \
	templates/postgres.yaml
# templates/postgres-backup.yaml filled in the same way (make test, make verify-backup).
BACKUP_TEMPLATE = sed -e 's/PROJECT_NAMESPACE/$(PG_CHECK_NS)/g' -e 's/PROJECT_DB/check_db/g' \
	templates/postgres-backup.yaml
BACKUP_RENDERED = .postgres-backup-check.yaml
# Exact row counts of the database in postgres-0, whatever its name.
TABLE_COUNTS = exec -i postgres-0 -- sh -c 'psql -qAt -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"' \
	< tools/table_counts.sql
# The form of an Object Storage pre-authenticated request for a whole bucket or prefix.
BACKUP_URL_FORM = https://[^/\s"]+/p/[^/\s"]+/n/[^/\s"]+/b/[^/\s"]+/o/
# templates/basic-auth.yaml filled in for the check app (make test, make verify-basic-auth).
BASIC_AUTH_TEMPLATE = sed -e 's/PROJECT_NAMESPACE/platform-check/g' -e 's/PROJECT_ROUTE/web/g' \
	templates/basic-auth.yaml
# An htpasswd line in the only format Envoy accepts, user:{SHA}base64(sha1(password)).
SHA_HTPASSWD = $(PYTHON) -c "import base64, hashlib, sys; \
	print(sys.argv[1] + ':{SHA}' + base64.b64encode(hashlib.sha1(sys.argv[2].encode()).digest()).decode())"

# The cloud VM (SPEC §10). CLOUD_KEY is the SSH private key; leave it empty to use ssh's own
# configuration. The Kubernetes API stays private: `make cloud-tunnel` forwards CLOUD_API_PORT
# on this machine to the VM's 6443, and context $(CLOUD_CONTEXT) points there.
K3S_VERSION = v1.36.6+k3s1
CLOUD_HOST ?= 140.238.143.247
CLOUD_USER ?= ubuntu
CLOUD_KEY ?= $$HOME/.ssh/oci_apps
CLOUD_CONTEXT ?= oci
CLOUD_API_PORT ?= 16443
CLOUD_SSH = ssh $(if $(CLOUD_KEY),-i $(CLOUD_KEY)) -o BatchMode=yes $(CLOUD_USER)@$(CLOUD_HOST)
CLOUD_KCTL = $(KUBECTL) --context $(CLOUD_CONTEXT)
CLOUD_DOMAIN = lcxwork.com
# The GitHub account whose classic token (read:packages) the node pulls private images with.
GHCR_USER ?= larrycxcx
CERT_MANAGER_VERSION ?= v1.21.3
# curl on Windows (Schannel) fails when it cannot reach a revocation list; elsewhere it is ignored.
CURL_TLS = $(if $(filter Windows_NT,$(OS)),--ssl-no-revoke)

.PHONY: help up down status hosts test verify check-deploy lan lan-off lan-ca verify-lan \
	verify-postgres verify-basic-auth verify-backup pg-check-up backup-restore-check \
	cloud-backup-url cloud-backup cloud-table-counts cloud-host cloud-reboot cloud-kubeconfig cloud-tunnel \
	cloud-up cloud-dns-token cloud-ghcr-token cloud-status cloud-verify

help:
	@echo "up      - create the k3d cluster, registry and port $(HOST_HTTP_PORT), install the platform layer"
	@echo "down    - delete the cluster and its registry (all projects in it go too)"
	@echo "status  - nodes, gateway, routes and quotas"
	@echo "hosts   - print hosts-file lines for the local hostnames (does not edit the file)"
	@echo "test    - render the overlays, test tools/check_app_layer.py, check the check app (no cluster)"
	@echo "verify  - deploy the check app through the registry and the gateway, then remove it"
	@echo "lan     - LAN mode on: HTTPS on 0.0.0.0:$(LAN_HTTPS_PORT) for *.<ip>.sslip.io (LAN_IP=...)"
	@echo "lan-off - LAN mode off: listener, certificate Secret, lanDomain and port removed"
	@echo "lan-ca  - where mkcert's root certificate is, to install on a phone"
	@echo "verify-lan - check app over the LAN listener, plus a slow 50 MB download"
	@echo "verify-postgres - run templates/postgres.yaml in a restricted namespace, query it, remove it"
	@echo "verify-basic-auth - check app behind templates/basic-auth.yaml: 401 without, 200 with the password"
	@echo "verify-backup - back templates/postgres.yaml up to a stand-in bucket and restore it"
	@echo "backup-restore-check - restore DUMP=<file> into a throwaway local database, count its rows"
	@echo "cloud-backup-url - store PROJECT's bucket URL (hidden prompt; EXPIRES=<yyyy-mm-dd>)"
	@echo "cloud-backup - back PROJECT's database up now, for example before a migration"
	@echo "cloud-table-counts - row counts of PROJECT's tables, to compare with a restored backup"
	@echo "cloud-host - firewall, updates and k3s $(K3S_VERSION) on the cloud VM $(CLOUD_HOST) (idempotent)"
	@echo "cloud-reboot - reboot the cloud VM and wait until k3s is ready again"
	@echo "cloud-kubeconfig - add context $(CLOUD_CONTEXT) (through the tunnel) to your kubeconfig"
	@echo "cloud-tunnel - forward 127.0.0.1:$(CLOUD_API_PORT) to the VM's Kubernetes API; keep it running"
	@echo "cloud-up - Envoy Gateway, cert-manager and the cloud overlay on context $(CLOUD_CONTEXT) (idempotent)"
	@echo "cloud-dns-token - store the Cloudflare DNS token for cert-manager (hidden prompt)"
	@echo "cloud-ghcr-token - node-wide ghcr.io credentials for private images (hidden prompt, restarts k3s)"
	@echo "cloud-status - certificate, gateway listeners and routes in the cloud"
	@echo "cloud-verify - check app at https://check.$(CLOUD_DOMAIN): 200 over HTTPS, 301 over HTTP, then removed"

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
	$(KUBECTL) kustomize k8s/overlays/$(OVERLAY) | $(APPLY_PLATFORM)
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
	sed 's/LAN_DOMAIN/192-0-2-1.sslip.io/' k8s/lan/on.yaml \
		| $(PYTHON) -c "import sys, yaml; assert len(list(yaml.safe_load_all(sys.stdin))) == 2"
	$(PYTHON) -c "import sys, yaml; assert len(list(yaml.safe_load_all(sys.stdin))) == 2" < k8s/lan/off.yaml
	$(PG_TEMPLATE) | $(CHECK_LAYER) --namespace $(PG_CHECK_NS) --partial
	@! $(PG_TEMPLATE) | grep -n 'PROJECT_' || { echo "Unreplaced placeholder in the template."; exit 1; }
	$(BACKUP_TEMPLATE) | $(CHECK_LAYER) --namespace $(PG_CHECK_NS) --partial
	@! $(BACKUP_TEMPLATE) | grep -n 'PROJECT_' || { echo "Unreplaced placeholder."; exit 1; }
	{ $(CHECK_APP); echo ---; $(BASIC_AUTH_TEMPLATE); } \
		| $(CHECK_LAYER) --namespace platform-check --cloud
	@! $(BASIC_AUTH_TEMPLATE) | grep -n 'PROJECT_' || { echo "Unreplaced placeholder."; exit 1; }
	$(KUBECTL) kustomize check-cloud | $(CHECK_LAYER) --namespace platform-check --cloud
	@$(KUBECTL) kustomize k8s/overlays/cloud | grep -q 'sectionName: http$$' \
		|| { echo "Cloud redirect route not attached to the http listener."; exit 1; }

# The basic-auth template in front of the check app. The password is random and never printed;
# the Secret holds another key too, as a project's Secret does.
verify-basic-auth: check-deploy
	@pw=$$($(PYTHON) -c "import secrets; print(secrets.token_urlsafe(24))"); \
	$(KCTL) -n platform-check create secret generic platform-check-secrets \
		--from-literal=.htpasswd="$$($(SHA_HTPASSWD) check "$$pw")" --from-literal=other-key=unused \
		--dry-run=client -o yaml | $(KCTL) apply -f - >/dev/null; \
	$(BASIC_AUTH_TEMPLATE) | $(KCTL) apply -f -; \
	url=http://check.localhost:$(HOST_HTTP_PORT)/; resolve=check.localhost:$(HOST_HTTP_PORT):127.0.0.1; \
	for i in $$(seq 1 30); do \
		code=$$(curl -s -o /dev/null -w '%{http_code}' --resolve $$resolve $$url); \
		[ "$$code" = 401 ] && break; sleep 2; \
	done; \
	if [ "$$code" != 401 ]; then echo "Without a password: $$code, expected 401."; exit 1; fi; \
	echo "Without a password: 401."; \
	code=$$(curl -s -o /dev/null -w '%{http_code}' -u "check:wrong-$$pw" --resolve $$resolve $$url); \
	if [ "$$code" != 401 ]; then echo "Wrong password: $$code, expected 401."; exit 1; fi; \
	echo "Wrong password: 401."; \
	code=$$(curl -s -o /dev/null -w '%{http_code}' -u "check:$$pw" --resolve $$resolve $$url); \
	if [ "$$code" != 200 ]; then echo "Right password: $$code, expected 200."; exit 1; fi; \
	echo "Right password: 200."
	$(KCTL) delete namespace platform-check --wait=false

# The PostgreSQL template on the cluster: a namespace with the restricted Pod Security profile
# (so the template's security settings are enforced), a random password, one query, then removed.
pg-check-up:
	@# The throwaway namespace may be left from an interrupted run, with old data in it.
	$(KCTL) delete namespace $(PG_CHECK_NS) --ignore-not-found --timeout=180s
	$(KCTL) create namespace $(PG_CHECK_NS) --dry-run=client -o yaml | $(KCTL) apply -f -
	$(KCTL) label namespace $(PG_CHECK_NS) pod-security.kubernetes.io/enforce=restricted --overwrite
	@$(KCTL) -n $(PG_CHECK_NS) create secret generic $(PG_CHECK_NS)-secrets \
		--from-literal=postgres-password=$$($(PYTHON) -c "import secrets; print(secrets.token_hex(16))") \
		--dry-run=client -o yaml | $(KCTL) apply -f -
	$(PG_TEMPLATE) | $(KCTL) apply -f -
	$(KCTL) -n $(PG_CHECK_NS) rollout status statefulset/postgres --timeout=300s

verify-postgres: pg-check-up
	@result=$$($(KCTL) -n $(PG_CHECK_NS) exec postgres-0 -- \
		psql -U check_db -d check_db -tAc "select current_user || ' ' || split_part(version(), ' ', 2)"); \
	echo "Query answered: $$result"; \
	case "$$result" in "check_db 16."*) ;; *) echo "Unexpected answer."; exit 1;; esac
	$(KCTL) delete namespace $(PG_CHECK_NS) --wait=false

# The backup template against a stand-in for Object Storage: stored, refused, restored (§10).
verify-backup: pg-check-up
	$(BACKUP_TEMPLATE) > $(BACKUP_RENDERED)
	$(PYTHON) tools/verify_backup.py --context $(CONTEXT) --namespace $(PG_CHECK_NS) \
		--template $(BACKUP_RENDERED)
	$(KCTL) delete namespace $(PG_CHECK_NS) --wait=false

# The restore drill (§10): a downloaded dump into a throwaway database on the local cluster.
backup-restore-check:
	@test -f "$(DUMP)" || { echo "Usage: make backup-restore-check DUMP=<downloaded .dump file>"; exit 1; }
	@$(MAKE) --no-print-directory pg-check-up
	$(KCTL) -n $(PG_CHECK_NS) exec -i postgres-0 -- \
		pg_restore --exit-on-error --no-owner --no-privileges -U check_db -d check_db < "$(DUMP)"
	@echo "Restored. Rows per table:"; $(KCTL) -n $(PG_CHECK_NS) $(TABLE_COUNTS)
	$(KCTL) delete namespace $(PG_CHECK_NS) --wait=false

# Pushes an image to the local registry and serves it through the gateway at check.localhost,
# so a passing run proves the registry mirror, the namespace label selector and the route.
check-deploy:
	@# A previous check deletes the namespace without waiting; it must be gone before reuse.
	@$(KCTL) wait --for=delete namespace/platform-check --timeout=180s >/dev/null 2>&1 || true
	docker pull -q $(CHECK_SOURCE)
	docker tag $(CHECK_SOURCE) $(CHECK_IMAGE)
	docker push -q $(CHECK_IMAGE)
	$(CHECK_APP) | $(KCTL) apply -f -
	$(KCTL) -n platform-check rollout status deployment/web --timeout=180s

verify: check-deploy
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

# LAN mode on (SPEC §4.1). Idempotent: rerun it when the machine's address changes. The port is
# added to k3d's load balancer container only; the cluster and its projects keep running.
lan:
	@test -n "$(LAN_IP)" || { echo "No LAN address found; run make lan LAN_IP=<address>."; exit 1; }
	@if docker port $(SERVERLB) 443/tcp 2>/dev/null | grep -q ':$(LAN_HTTPS_PORT)$$'; then \
		echo "Port $(LAN_HTTPS_PORT) is already published."; \
	elif ! $(PORT_FREE) $(LAN_HTTPS_PORT) 2>/dev/null; then \
		echo "Port $(LAN_HTTPS_PORT) is in use; free it or run make lan LAN_HTTPS_PORT=<port>."; \
		exit 1; \
	elif ! $(K3D) cluster edit $(CLUSTER) --port-add $(LAN_PORT_MAP); then \
		docker start $(SERVERLB) >/dev/null; \
		echo "k3d could not publish the port; the load balancer was restarted as it was."; \
		exit 1; \
	fi
	@mkdir -p $(LAN_DIR)
	$(MKCERT) -cert-file $(LAN_DIR)/tls.crt -key-file $(LAN_DIR)/tls.key '*.$(LAN_DOMAIN)'
	$(KCTL) -n gateway create secret tls lan-tls --cert=$(LAN_DIR)/tls.crt --key=$(LAN_DIR)/tls.key \
		--dry-run=client -o yaml | $(APPLY_LAN)
	sed 's/LAN_DOMAIN/$(LAN_DOMAIN)/' k8s/lan/on.yaml | $(APPLY_LAN)
	$(KCTL) -n gateway wait --for=condition=Programmed gateway/public --timeout=120s
	@echo "LAN mode on: https://<name>.$(LAN_DOMAIN):$(LAN_HTTPS_PORT) for projects that opt in."
	@echo "Phones must trust mkcert's root certificate once: make lan-ca."

lan-off:
	$(APPLY_LAN) < k8s/lan/off.yaml
	$(KCTL) -n gateway delete secret lan-tls --ignore-not-found
	@if docker port $(SERVERLB) 443/tcp 2>/dev/null | grep -q ':$(LAN_HTTPS_PORT)$$'; then \
		$(K3D) cluster edit $(CLUSTER) --port-delete $(LAN_PORT_MAP); \
	fi
	@echo "LAN mode off. Redeploy opted-in projects to drop their LAN hostnames."

lan-ca:
	@echo "Install this file on the phone (see README, LAN mode):"
	@echo "$$($(MKCERT) -CAROOT)/rootCA.pem"

# Serves the check app at check.<lanDomain> over the LAN listener, the way projects opt in, and
# connects to the machine's LAN address (not 127.0.0.1), so the 0.0.0.0 binding is tested too.
# --ssl-no-revoke: Windows curl (Schannel) otherwise rejects a certificate without revocation info.
verify-lan: check-deploy
	@lan=$$($(CURRENT_LAN_DOMAIN)); \
	if [ -z "$$lan" ]; then echo "LAN mode is off; run make lan first."; exit 1; fi; \
	$(KCTL) -n platform-check patch httproute web --type=json \
		-p "[{\"op\":\"add\",\"path\":\"/spec/hostnames/-\",\"value\":\"check.$$lan\"}]"; \
	url="https://check.$$lan:$(LAN_HTTPS_PORT)"; \
	ca="$$($(MKCERT) -CAROOT)/rootCA.pem"; \
	resolve="check.$$lan:$(LAN_HTTPS_PORT):$(LAN_IP)"; \
	for i in $$(seq 1 30); do \
		code=$$(curl -s -o /dev/null -w '%{http_code}' --cacert "$$ca" --ssl-no-revoke --resolve "$$resolve" "$$url/"); \
		if [ "$$code" = 200 ]; then echo "$$url answered 200 with a trusted certificate."; break; fi; \
		sleep 2; \
	done; \
	if [ "$$code" != 200 ]; then echo "LAN check failed (last status $$code)."; exit 1; fi; \
	echo "Downloading 50 MB at $(SLOW_RATE)/s through the gateway ..."; \
	result=$$(curl -s -o /dev/null --limit-rate $(SLOW_RATE) -w '%{http_code} %{size_download} %{time_total}' \
		--cacert "$$ca" --ssl-no-revoke --resolve "$$resolve" "$$url/files/big.bin"); \
	echo "status, bytes, seconds: $$result"; \
	set -- $$result; \
	if [ "$$1" != 200 ] || [ "$$2" != $(BIG_FILE_BYTES) ]; then echo "Slow download was cut."; exit 1; fi; \
	echo "Slow download complete: the route's raised timeout lets long downloads finish."; \
	if curl -s -o /dev/null --cacert "$$ca" --ssl-no-revoke --max-time 10 "$$url/"; then \
		echo "Public DNS (sslip.io) resolves check.$$lan from this machine."; \
	else \
		echo "Note: check.$$lan does not resolve through DNS here (router DNS rebinding protection?)."; \
	fi
	$(KCTL) delete namespace platform-check --wait=false

# --- cloud VM (SPEC §10) ---------------------------------------------------------------------

# K3S_VERSION is the release of k3d/cluster.yaml's image: the same k3s locally and in the cloud.
cloud-host:
	$(CLOUD_SSH) 'sudo sh -s $(K3S_VERSION)' < cloud/host-setup.sh

cloud-reboot:
	-$(CLOUD_SSH) 'sudo systemctl reboot'
	@for i in $$(seq 1 60); do sleep 5; \
		$(CLOUD_SSH) -o ConnectTimeout=5 'sudo k3s kubectl wait --for=condition=Ready node --all --timeout=120s' \
			>/dev/null 2>&1 && { echo "VM back, node Ready."; exit 0; }; \
	done; echo "VM not back after 5 minutes."; exit 1

# The file holds the cluster's admin key: piped straight into the merge, never printed or kept.
cloud-kubeconfig:
	$(CLOUD_SSH) 'sudo cat /etc/rancher/k3s/k3s.yaml' \
		| $(PYTHON) tools/cloud_kubeconfig.py --context $(CLOUD_CONTEXT) \
			--server https://127.0.0.1:$(CLOUD_API_PORT)

cloud-tunnel:
	@echo "Forwarding 127.0.0.1:$(CLOUD_API_PORT) to the VM's 6443; Ctrl-C to stop."
	ssh $(if $(CLOUD_KEY),-i $(CLOUD_KEY)) -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
		-L 127.0.0.1:$(CLOUD_API_PORT):127.0.0.1:6443 $(CLOUD_USER)@$(CLOUD_HOST)

# The platform layer in the cloud: the same Envoy Gateway as `make up`, cert-manager, and the cloud
# overlay (HTTPS listener, redirect, wildcard certificate). The certificate is issued once the
# Cloudflare token is stored (`make cloud-dns-token`); until then the https listener has no cert.
cloud-up:
	$(CLOUD_KCTL) apply --server-side --force-conflicts \
		-f https://github.com/envoyproxy/gateway/releases/download/$(ENVOY_GATEWAY_VERSION)/install.yaml
	$(CLOUD_KCTL) apply --server-side --force-conflicts \
		-f https://github.com/cert-manager/cert-manager/releases/download/$(CERT_MANAGER_VERSION)/cert-manager.yaml
	$(CLOUD_KCTL) -n envoy-gateway-system wait --for=condition=Available deployment/envoy-gateway --timeout=300s
	$(CLOUD_KCTL) -n cert-manager wait --for=condition=Available deployment --all --timeout=300s
	$(KUBECTL) kustomize k8s/overlays/cloud \
		| $(CLOUD_KCTL) apply --server-side --force-conflicts --field-manager=platform -f -
	$(CLOUD_KCTL) -n gateway wait --for=condition=Programmed gateway/public --timeout=300s
	@echo "Platform ready on context $(CLOUD_CONTEXT): https://<name>.$(CLOUD_DOMAIN)"

# Typed at a hidden prompt and handed to kubectl on stdin; never in a file or on the screen.
cloud-dns-token:
	$(PYTHON) tools/put_secret.py --context $(CLOUD_CONTEXT) --namespace cert-manager \
		--name cloudflare-api-token --key api-token

# SPEC §14 Q6: one read:packages token on the node serves every namespace.
cloud-ghcr-token:
	$(PYTHON) tools/cloud_ghcr_auth.py --host $(CLOUD_HOST) --ssh-user $(CLOUD_USER) \
		--key "$(CLOUD_KEY)" --user $(GHCR_USER)

cloud-status:
	$(CLOUD_KCTL) get nodes
	$(CLOUD_KCTL) -n gateway get certificate,gateway
	$(CLOUD_KCTL) get httproute -A
	$(CLOUD_KCTL) get resourcequota -A
	$(PYTHON) tools/backup_status.py --context $(CLOUD_CONTEXT)

# Backups (§10). The URL can only write below PROJECT/ in the bucket; it is still a secret.
cloud-backup-url:
	@test -n "$(PROJECT)" && test -n "$(EXPIRES)" \
		|| { echo "Usage: make cloud-backup-url PROJECT=<namespace> EXPIRES=<yyyy-mm-dd>"; exit 1; }
	$(PYTHON) tools/put_secret.py --context $(CLOUD_CONTEXT) --namespace $(PROJECT) \
		--name postgres-backup --key url --pattern '$(BACKUP_URL_FORM)' \
		--annotation platform.lcxwork.com/expires=$(EXPIRES)

cloud-backup:
	@test -n "$(PROJECT)" || { echo "Usage: make cloud-backup PROJECT=<namespace>"; exit 1; }
	@k="$(CLOUD_KCTL) -n $(PROJECT)"; job=postgres-backup-manual-$$(date -u +%Y%m%d%H%M%S); \
	$$k create job $$job --from=cronjob/postgres-backup || exit 1; \
	for i in $$(seq 1 150); do \
		s=$$($$k get job $$job -o jsonpath='{.status.conditions[?(@.status=="True")].type}'); \
		case "$$s" in *Complete*|*Failed*) break;; esac; sleep 2; \
	done; \
	$$k logs job/$$job --all-containers; \
	case "$$s" in *Complete*) echo "Backup complete.";; *) echo "Backup FAILED ($$s)."; exit 1;; esac

cloud-table-counts:
	@test -n "$(PROJECT)" || { echo "Usage: make cloud-table-counts PROJECT=<namespace>"; exit 1; }
	@$(CLOUD_KCTL) -n $(PROJECT) $(TABLE_COUNTS)

cloud-verify:
	@$(CLOUD_KCTL) wait --for=delete namespace/platform-check --timeout=180s >/dev/null 2>&1 || true
	$(CLOUD_KCTL) -n gateway wait --for=condition=Ready certificate/lcxwork --timeout=10s
	$(KUBECTL) kustomize check-cloud | $(CLOUD_KCTL) apply -f -
	$(CLOUD_KCTL) -n platform-check rollout status deployment/web --timeout=300s
	@url=https://check.$(CLOUD_DOMAIN)/; \
	for i in $$(seq 1 30); do \
		code=$$(curl -s $(CURL_TLS) -o /dev/null -w '%{http_code}' $$url); \
		[ "$$code" = 200 ] && break; sleep 2; \
	done; \
	if [ "$$code" != 200 ]; then echo "HTTPS: $$code, expected 200."; exit 1; fi; \
	echo "HTTPS: 200 from $$url, certificate verified by curl."; \
	redirect=$$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://check.$(CLOUD_DOMAIN)/); \
	if [ "$$redirect" != "301 $$url" ]; then echo "HTTP: '$$redirect', expected '301 $$url'."; exit 1; fi; \
	echo "HTTP: 301 to $$url."; \
	code=$$(curl -s $(CURL_TLS) -o /dev/null -w '%{http_code}' https://unknown-host.$(CLOUD_DOMAIN)/); \
	if [ "$$code" != 404 ]; then echo "Unknown hostname: $$code, expected 404."; exit 1; fi; \
	echo "Unknown hostname: 404."
	$(CLOUD_KCTL) delete namespace platform-check --wait=false

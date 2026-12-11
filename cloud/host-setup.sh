#!/bin/sh
# Prepares the cloud VM (Oracle's Ubuntu 24.04 aarch64 image) and installs k3s (SPEC §10).
# Run as root on the VM; `make cloud-host` copies it there and runs it. Safe to run again.
#
#   host-setup.sh <k3s version, e.g. v1.36.6+k3s1>
set -eu

K3S_VERSION="$1"
RULES=/etc/iptables/rules.v4
REJECT_INPUT='-A INPUT -j REJECT --reject-with icmp-host-prohibited'
REJECT_FORWARD='-A FORWARD -j REJECT --reject-with icmp-host-prohibited'

# Oracle's image allows only SSH in and forwards nothing. The platform needs 80 and 443 from
# anywhere (the security list allows them too), and k3s needs pods (10.42.0.0/16) and services
# (10.43.0.0/16) to reach the node and to be forwarded. Each rule goes into the saved rules file,
# before the final REJECT, and into the live table; the file is edited rather than saved from
# the live table so k3s's own chains never end up in it.
allow() {  # allow <iptables match...>
    line="-A INPUT $* -j ACCEPT"
    grep -qxF -- "$line" "$RULES" || sed -i "s|^$REJECT_INPUT\$|$line\n&|" "$RULES"
    iptables -C INPUT "$@" -j ACCEPT 2>/dev/null || {
        position=$(iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" {print $1; exit}')
        iptables -I INPUT "${position:-1}" "$@" -j ACCEPT
    }
}

echo "== firewall"
grep -qxF -- "$REJECT_INPUT" "$RULES" || { echo "Unexpected $RULES: no final INPUT REJECT." >&2; exit 1; }
allow -p tcp -m state --state NEW -m tcp --dport 80
allow -p tcp -m state --state NEW -m tcp --dport 443
allow -s 10.42.0.0/16
allow -s 10.43.0.0/16
sed -i "\|^$REJECT_FORWARD\$|d" "$RULES"
while iptables -D FORWARD -j REJECT --reject-with icmp-host-prohibited 2>/dev/null; do :; done

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get -q update
apt-get -q -y -o Dpkg::Options::=--force-confold upgrade
# Security updates every day (already on in the image; kept here so a rebuilt VM gets it too).
apt-get -q -y install unattended-upgrades
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
    > /etc/apt/apt.conf.d/20auto-upgrades

echo "== k3s $K3S_VERSION"
if k3s --version 2>/dev/null | grep -qF "$K3S_VERSION"; then
    echo "already installed"
else
    # Traefik is replaced by Envoy Gateway (SPEC §3). ServiceLB stays: it binds the Envoy
    # Service to the node's ports 80 and 443, as k3d's load balancer does locally.
    curl -sfL https://get.k3s.io \
        | INSTALL_K3S_VERSION="$K3S_VERSION" sh -s - server --disable=traefik
fi
# The node object appears a few seconds after k3s starts; `wait` fails until it exists.
for i in $(seq 1 60); do
    k3s kubectl get node -o name 2>/dev/null | grep -q . && break
    sleep 3
done
k3s kubectl wait --for=condition=Ready node --all --timeout=180s

if [ -f /var/run/reboot-required ]; then
    echo "== a reboot is required to finish the upgrade (make cloud-reboot)"
fi

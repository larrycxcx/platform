"""Give the cloud node read access to private GHCR images, for every namespace (SPEC §14 Q6).

Prompts (without echo) for a GitHub classic personal access token with only ``read:packages``,
writes it as the ``ghcr.io`` credentials of k3s's /etc/rancher/k3s/registries.yaml on the VM
(mode 600, root only) and restarts k3s, which reads that file only at start. The token travels on
ssh's standard input: it is not in a command line, a local file or this program's output. Run it
again to replace the token. Running pods keep running across the restart; new pulls of
``ghcr.io/...`` images then use the token, so manifests need no ``imagePullSecrets``.

    python tools/cloud_ghcr_auth.py --host 140.238.143.247 --key ~/.ssh/oci_apps --user larrycxcx

Requires Python 3.10+, PyYAML and ssh.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys

import yaml

REGISTRIES = "/etc/rancher/k3s/registries.yaml"
# Written through a temporary file so a failed write never leaves k3s with half a file.
REMOTE = (
    f"sudo sh -c 'umask 077 && cat > {REGISTRIES}.new && mv {REGISTRIES}.new {REGISTRIES}"
    " && systemctl restart k3s && echo restarted'"
)


def registries(user: str, token: str) -> str:
    """The registries.yaml content: credentials for ghcr.io, nothing else."""
    return yaml.safe_dump({"configs": {"ghcr.io": {"auth": {"username": user, "password": token}}}})


def read_token() -> str:
    """The token from a hidden prompt, or from standard input when it is not a terminal."""
    if sys.stdin.isatty():
        return getpass.getpass("GitHub token with read:packages (not shown): ").strip()
    return sys.stdin.readline().strip()


def main(argv: list[str] | None = None) -> int:
    """Command line: prompt, write the file on the VM, restart k3s; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True, help="the VM's address")
    parser.add_argument("--ssh-user", default="ubuntu")
    parser.add_argument("--key", default="", help="SSH private key; empty uses ssh's config")
    parser.add_argument("--user", required=True, help="GitHub user that owns the token")
    args = parser.parse_args(argv)

    token = read_token()
    if not token:
        print("cloud_ghcr_auth: empty token, nothing changed.", file=sys.stderr)
        return 2
    command = ["ssh", "-o", "BatchMode=yes"]
    if args.key:
        command += ["-i", os.path.expanduser(args.key)]
    command += [f"{args.ssh_user}@{args.host}", REMOTE]
    result = subprocess.run(
        command, input=registries(args.user, token), text=True, capture_output=True, check=False
    )
    if result.returncode != 0 or "restarted" not in result.stdout:
        lines = result.stderr.strip().splitlines()
        print(f"cloud_ghcr_auth: failed: {lines[-1] if lines else result.returncode}",
              file=sys.stderr)
        return 1
    print(f"ghcr.io credentials for {args.user} set on {args.host}; k3s restarted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

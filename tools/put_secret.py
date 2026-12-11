"""Create or replace one key of a Secret from a hidden prompt (SPEC §14 Q2).

The value is typed at a prompt that does not echo, or read from standard input when that is not a
terminal, and handed to ``kubectl apply`` on its standard input: it never appears in a command
line, the shell history, a file or this program's output. Other keys of an existing Secret are
replaced too, so use it for Secrets that hold one key (for example the Cloudflare token).

    python tools/put_secret.py --context oci --namespace cert-manager \\
        --name cloudflare-api-token --key api-token

Requires Python 3.10+, PyYAML and kubectl.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import subprocess
import sys

import yaml


def manifest(namespace: str, name: str, key: str, value: str) -> str:
    """The Secret as YAML for ``kubectl apply``."""
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {"name": name, "namespace": namespace},
        "data": {key: base64.b64encode(value.encode()).decode()},
    }
    return yaml.safe_dump(secret)


def read_value(prompt: str) -> str:
    """The value from a hidden prompt, or from standard input when it is not a terminal."""
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline()


def main(argv: list[str] | None = None) -> int:
    """Command line: prompt, apply the Secret, return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--context", required=True, help="kubeconfig context, e.g. oci")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--name", required=True, help="the Secret's name")
    parser.add_argument("--key", required=True, help="the key to set")
    parser.add_argument("--kubectl", default="kubectl")
    args = parser.parse_args(argv)

    value = read_value(f"{args.key} for {args.namespace}/{args.name} (not shown): ").strip()
    if not value:
        print("put_secret: empty value, nothing changed.", file=sys.stderr)
        return 2
    result = subprocess.run(
        [args.kubectl, "--context", args.context, "apply", "-f", "-"],
        input=manifest(args.namespace, args.name, args.key, value),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        # kubectl's error names the object, not the data; print only its last line.
        lines = result.stderr.strip().splitlines()
        print(f"put_secret: kubectl failed: {lines[-1] if lines else result.returncode}",
              file=sys.stderr)
        return 1
    print(f"Secret {args.namespace}/{args.name} key {args.key!r} set ({args.context}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

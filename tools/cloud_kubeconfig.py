"""Merge the cloud cluster's kubeconfig into the developer's own, as context ``oci`` (SPEC §10).

Reads k3s's /etc/rancher/k3s/k3s.yaml on standard input (``make cloud-kubeconfig`` pipes it over
SSH), points it at the local end of the SSH tunnel, renames cluster, user and context to the
context name and replaces any earlier entries of that name in ~/.kube/config (or the first file
of $KUBECONFIG). The current context is left alone. Nothing from the file is printed: it holds
the cluster's admin key.

Requires Python 3.10+ and PyYAML.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, TextIO

import yaml

Config = dict[str, Any]


def kubeconfig_path() -> Path:
    """The file kubectl writes to: the first entry of $KUBECONFIG, else ~/.kube/config."""
    listed = os.environ.get("KUBECONFIG", "").split(os.pathsep)[0]
    return Path(listed) if listed else Path.home() / ".kube" / "config"


def rename(cloud: Config, name: str, server: str) -> Config:
    """The k3s kubeconfig's single cluster, user and context, renamed and re-pointed."""
    if not all(len(cloud.get(key) or []) == 1 for key in ("clusters", "users", "contexts")):
        raise ValueError("expected one cluster, user and context, as k3s writes")
    cluster = cloud["clusters"][0]["cluster"]
    cluster["server"] = server
    return {
        "clusters": [{"name": name, "cluster": cluster}],
        "users": [{"name": name, "user": cloud["users"][0]["user"]}],
        "contexts": [{"name": name, "context": {"cluster": name, "user": name}}],
    }


def merge(own: Config, entries: Config) -> Config:
    """``own`` with every entry of ``entries`` added, replacing those of the same name."""
    for key, new in entries.items():
        names = {entry["name"] for entry in new}
        kept = [entry for entry in own.get(key) or [] if entry.get("name") not in names]
        own[key] = kept + new
    own.setdefault("apiVersion", "v1")
    own.setdefault("kind", "Config")
    return own


def main(argv: list[str] | None = None, stdin: TextIO = sys.stdin) -> int:
    """Command line: merge the kubeconfig on ``stdin``; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--context", default="oci", help="name for cluster, user and context")
    parser.add_argument("--server", required=True, help="API address, the tunnel's local end")
    args = parser.parse_args(argv)

    try:
        entries = rename(yaml.safe_load(stdin) or {}, args.context, args.server)
    except (yaml.YAMLError, ValueError, KeyError, TypeError) as error:
        print(f"cloud_kubeconfig: unusable input: {type(error).__name__}", file=sys.stderr)
        return 2

    path = kubeconfig_path()
    own = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(merge(own or {}, entries), sort_keys=False), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    print(f"Context {args.context!r} written to {path} (server {args.server}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Show the last successful database backup of every project and fail when one is overdue (§10).

Every StatefulSet named ``postgres`` needs a CronJob ``postgres-backup`` in its namespace whose
last success is at most 26 hours old. The pre-authenticated URL the uploads use ends on the day
in the annotation ``platform.lcxwork.com/expires`` of the Secret ``postgres-backup``; the last 30
days before it are reported too. Only that annotation is read from the Secret, never its data.

    python tools/backup_status.py --context oci

Requires Python 3.10+ and kubectl. Exit status: 0 when all is well, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

NAME = "postgres-backup"
MAX_AGE = timedelta(hours=26)
EXPIRY_NOTICE = timedelta(days=30)
EXPIRES_JSONPATH = r"jsonpath={.metadata.annotations.platform\.lcxwork\.com/expires}"


def check_project(cronjob: dict[str, Any] | None, expires: str, now: datetime) -> tuple[bool, str]:
    """Whether one project's backup is in order, and a line that says why."""
    if cronjob is None:
        return False, f"no CronJob {NAME}"
    if (cronjob.get("spec") or {}).get("suspend"):
        return False, "suspended"
    last = (cronjob.get("status") or {}).get("lastSuccessfulTime")
    if not last:
        return False, "never succeeded"
    age = now - datetime.fromisoformat(last.replace("Z", "+00:00"))
    text = f"last success {last} ({age.total_seconds() / 3600:.1f} h ago)"
    ok = age <= MAX_AGE
    if not ok:
        text += ", OVERDUE"
    try:
        end = date.fromisoformat(expires)
    except ValueError:
        return False, text + ", URL EXPIRY UNKNOWN"
    if end <= now.date():
        return False, text + f", URL EXPIRED {end}"
    if end - now.date() <= EXPIRY_NOTICE:
        return False, text + f", RENEW THE URL before {end}"
    return ok, text + f", URL valid until {end}"


def kubectl(command: list[str], *args: str) -> str:
    """kubectl's output; exits with its message when it fails."""
    result = subprocess.run([*command, *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.exit(f"backup_status: {result.stderr.strip()}")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    """Command line: one line per database, return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--context", required=True, help="kubeconfig context, e.g. oci")
    parser.add_argument("--kubectl", default="kubectl")
    args = parser.parse_args(argv)
    command = [args.kubectl, "--context", args.context, "--request-timeout=20s"]

    items = json.loads(kubectl(command, "get", "statefulset,cronjob", "-A", "-o", "json"))["items"]
    found = {(i["kind"], i["metadata"]["name"], i["metadata"]["namespace"]): i for i in items}
    databases = sorted(ns for kind, name, ns in found if (kind, name) == ("StatefulSet", "postgres"))
    if not databases:
        print("Backups: no databases.")
    all_ok = True
    for namespace in databases:
        expires = kubectl(command, "-n", namespace, "get", "secret", NAME, "--ignore-not-found",
                          "-o", EXPIRES_JSONPATH).strip()
        ok, text = check_project(
            found.get(("CronJob", NAME, namespace)), expires, datetime.now(timezone.utc))
        all_ok = all_ok and ok
        print(f"{'OK  ' if ok else 'FAIL'} backup {namespace}: {text}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

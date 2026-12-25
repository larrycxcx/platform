"""Try templates/postgres-backup.yaml against a stand-in for Object Storage (make verify-backup).

Expects the filled-in templates/postgres.yaml running in the namespace. A small nginx accepts PUT
below one path, like a pre-authenticated request. Three jobs are made from the CronJob: as it is,
on the first of a month, and with a URL the store refuses (that one must fail). Then the stored
dump is restored over damaged data, the way SPEC §10 describes it, and the rows compared.

Requires Python 3.10+, PyYAML and kubectl.
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import time
from typing import Any

import yaml

STORE = "backup-store"
BASE = f"http://{STORE}:8080/p/token/n/ns/b/apps-backups/o/"
FILES = "/tmp/data/p/token/n/ns/b/apps-backups/o"
NGINX = """
server {
  listen 8080;
  client_max_body_size 0;
  root /tmp/data;
  location /p/token/ { dav_methods PUT; create_full_put_path on; }
  location / { return 404; }
}
"""
TIMEOUT = 240


def store_manifests(namespace: str) -> str:
    """The stand-in for the bucket: ConfigMap, Pod and Service."""
    labels = {"app.kubernetes.io/name": STORE}
    pod = {
        "automountServiceAccountToken": False,
        "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{
            "name": "nginx",
            "image": "nginxinc/nginx-unprivileged:1.27-alpine",
            "securityContext": {"allowPrivilegeEscalation": False,
                                "capabilities": {"drop": ["ALL"]}},
            "volumeMounts": [{"name": "conf", "mountPath": "/etc/nginx/conf.d"}],
        }],
        "volumes": [{"name": "conf", "configMap": {"name": STORE}}],
    }
    meta = {"name": STORE, "namespace": namespace, "labels": labels}
    return yaml.safe_dump_all([
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta,
         "data": {"default.conf": NGINX}},
        {"apiVersion": "v1", "kind": "Pod", "metadata": meta, "spec": pod},
        {"apiVersion": "v1", "kind": "Service", "metadata": meta,
         "spec": {"selector": labels, "ports": [{"port": 8080}]}},
        {"apiVersion": "v1", "kind": "Secret",
         "metadata": {"name": "postgres-backup", "namespace": namespace},
         "stringData": {"url": BASE, "refused": BASE.replace("/p/token/", "/p/wrong/")}},
    ])


def job_from(cronjob: dict[str, Any], name: str, *, first_of_month: bool = False,
             refused: bool = False) -> dict[str, Any]:
    """A Job from the CronJob's template, changed for one of the cases."""
    spec = copy.deepcopy(cronjob["spec"]["jobTemplate"]["spec"])
    pod = spec["template"]["spec"]
    if first_of_month:
        args = pod["initContainers"][0]["args"]
        changed = [a.replace("+%Y-%m-%dT", "+%Y-%m-01T") for a in args]
        assert changed != args, "the template's date command changed"
        pod["initContainers"][0]["args"] = changed
    if refused:
        spec["backoffLimit"] = 0
        pod["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["key"] = "refused"
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": name, "namespace": cronjob["metadata"]["namespace"]},
            "spec": spec}


class Cluster:
    """kubectl for one context and namespace."""

    def __init__(self, kubectl: str, context: str, namespace: str) -> None:
        self.command = [kubectl, "--context", context, "-n", namespace]

    def run(self, *args: str, stdin: bytes | None = None) -> bytes:
        result = subprocess.run([*self.command, *args], input=stdin, capture_output=True,
                                check=False)
        if result.returncode != 0:
            sys.exit(f"kubectl {' '.join(args[:3])} failed: {result.stderr.decode().strip()}")
        return result.stdout

    def psql(self, sql: str) -> str:
        return self.run("exec", "-i", "postgres-0", "--", "sh", "-c",
                        'psql -v ON_ERROR_STOP=1 -qAt -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                        stdin=sql.encode()).decode().strip()

    def job_result(self, name: str) -> str:
        """``Complete`` or ``Failed``, once the job has ended."""
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            job = json.loads(self.run("get", "job", name, "-o", "json"))
            for condition in (job.get("status") or {}).get("conditions") or []:
                if condition["type"] in ("Complete", "Failed") and condition["status"] == "True":
                    return str(condition["type"])
            time.sleep(1)
        sys.exit(f"Job {name} did not end within {TIMEOUT} s.")


def expect(ok: bool, message: str) -> None:
    """Print a passed check, or stop at a failed one."""
    if not ok:
        sys.exit(f"FAILED: {message}")
    print(f"ok: {message}")


def main(argv: list[str] | None = None) -> int:
    """Command line: run the checks, return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--context", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--template", required=True, help="the filled-in postgres-backup.yaml")
    parser.add_argument("--kubectl", default="kubectl")
    args = parser.parse_args(argv)
    cluster = Cluster(args.kubectl, args.context, args.namespace)

    with open(args.template, "rb") as file:
        template = file.read()
    cluster.run("apply", "-f", "-", stdin=store_manifests(args.namespace).encode())
    cluster.run("apply", "-f", "-", stdin=template)
    cluster.psql("create table notes (id serial primary key, body text not null);"
                 "insert into notes (body) select 'note ' || n from generate_series(1, 500) n;")
    cluster.run("wait", "--for=condition=Ready", f"pod/{STORE}", "--timeout=180s")

    cronjob = json.loads(cluster.run("get", "cronjob", "postgres-backup", "-o", "json"))
    cluster.run("create", "job", "nightly", "--from=cronjob/postgres-backup")
    for job in (job_from(cronjob, "first-of-month", first_of_month=True),
                job_from(cronjob, "refused", refused=True)):
        cluster.run("apply", "-f", "-", stdin=json.dumps(job).encode())
    results = {name: cluster.job_result(name) for name in ("nightly", "first-of-month", "refused")}
    logs = {name: cluster.run("logs", f"job/{name}", "--all-containers").decode()
            for name in results}
    if results != {"nightly": "Complete", "first-of-month": "Complete", "refused": "Failed"}:
        print("\n".join(logs.values()), file=sys.stderr)
    expect(results["nightly"] == "Complete", "the nightly job completes")
    expect(results["first-of-month"] == "Complete", "the job on the first of a month completes")
    expect(results["refused"] == "Failed", "a refused upload fails the job")
    expect("/p/" not in "".join(logs.values()), "the URL is not in the logs")

    nightly = [x.split()[1].rstrip(".") for x in logs["nightly"].splitlines()
               if x.startswith("Uploaded ")]
    first = [x.split()[1].rstrip(".") for x in logs["first-of-month"].splitlines()
             if x.startswith("Uploaded ")]
    folders = [name.rsplit("/", 1)[0] for name in first]
    expect(folders == [f"{args.namespace}/daily", f"{args.namespace}/monthly"],
           "the first of a month is stored under daily/ and monthly/")
    expect(nightly[0].startswith(f"{args.namespace}/daily/"), "the nightly dump is under daily/")
    dump = cluster.run("exec", STORE, "--", "cat", f"{FILES}/{nightly[0]}")
    expect(dump[:5] == b"PGDMP", f"the stored object is a dump ({len(dump)} bytes)")

    cluster.psql("delete from notes where id > 10; update notes set body = 'damaged';"
                 "create table later (id int);")
    cluster.run("exec", "-i", "postgres-0", "--", "sh", "-c",
                'pg_restore --clean --if-exists --no-owner --single-transaction '
                '-U "$POSTGRES_USER" -d "$POSTGRES_DB"', stdin=dump)
    rows = cluster.psql("select count(*), min(body), count(distinct body) from notes;")
    expect(rows == "500|note 1|500", "restoring over damaged data brings every row back")
    expect(cluster.psql("insert into notes (body) values ('new') returning id;") == "501",
           "sequences are restored too")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tests for cloud_kubeconfig.py: renaming k3s's kubeconfig and merging it into one's own."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import cloud_kubeconfig as tool
import yaml


def k3s_config() -> dict[str, Any]:
    """The shape k3s writes to /etc/rancher/k3s/k3s.yaml, with dummy credentials."""
    return {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": "default", "cluster": {"server": "https://127.0.0.1:6443",
                                                    "certificate-authority-data": "Q0E="}}],
        "users": [{"name": "default", "user": {"client-key-data": "S0VZ"}}],
        "contexts": [{"name": "default", "context": {"cluster": "default", "user": "default"}}],
        "current-context": "default",
    }


class RenameAndMergeTest(unittest.TestCase):
    def test_entries_are_renamed_and_pointed_at_the_tunnel(self) -> None:
        entries = tool.rename(k3s_config(), "oci", "https://127.0.0.1:16443")
        self.assertEqual(entries["clusters"][0]["name"], "oci")
        self.assertEqual(entries["clusters"][0]["cluster"]["server"], "https://127.0.0.1:16443")
        self.assertEqual(entries["contexts"][0]["context"], {"cluster": "oci", "user": "oci"})

    def test_merge_replaces_same_name_and_keeps_the_rest(self) -> None:
        own = {
            "clusters": [
                {"name": "k3d-apps", "cluster": {}},
                {"name": "oci", "cluster": {"old": 1}},
            ],
            "users": [{"name": "oci", "user": {"old": 1}}],
            "contexts": [{"name": "k3d-apps", "context": {}}],
            "current-context": "k3d-apps",
        }
        merged = tool.merge(own, tool.rename(k3s_config(), "oci", "https://127.0.0.1:16443"))
        self.assertEqual([c["name"] for c in merged["clusters"]], ["k3d-apps", "oci"])
        self.assertNotIn("old", merged["users"][0]["user"])
        self.assertEqual(merged["current-context"], "k3d-apps")

    def test_unexpected_input_is_refused_without_echoing_it(self) -> None:
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            status = tool.main(["--server", "https://x"], io.StringIO("clusters: []\n"))
        self.assertEqual(status, 2)
        self.assertNotIn("clusters", stderr.getvalue())

    def test_main_writes_the_kubeconfig_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            with mock.patch.dict(os.environ, {"KUBECONFIG": str(path)}), \
                    mock.patch("sys.stdout", io.StringIO()):
                status = tool.main(["--server", "https://127.0.0.1:16443"],
                                   io.StringIO(yaml.safe_dump(k3s_config())))
            self.assertEqual(status, 0)
            written = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual([c["name"] for c in written["contexts"]], ["oci"])
            self.assertNotIn("current-context", written)


if __name__ == "__main__":
    unittest.main()

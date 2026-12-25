"""Tests for put_secret.py: the value goes to kubectl's stdin and nowhere else."""

from __future__ import annotations

import base64
import io
import os
import sys
import unittest
from typing import Any
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import put_secret as tool
import yaml

ARGS = ["--context", "oci", "--namespace", "cert-manager", "--name", "cf", "--key", "api-token"]
VALUE = "not-a-real-token-123"


class PutSecretTest(unittest.TestCase):
    def run_tool(
        self, stdin: str, returncode: int = 0, extra: tuple[str, ...] = ()
    ) -> tuple[int, Any, str, str]:
        completed = mock.Mock(returncode=returncode, stderr="Error from server: denied\n")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", return_value=completed) as run, \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            status = tool.main([*ARGS, *extra])
        return status, run, out.getvalue(), err.getvalue()

    def test_value_goes_to_kubectl_stdin_only(self) -> None:
        status, run, out, err = self.run_tool(VALUE + "\n")
        self.assertEqual(status, 0)
        command = run.call_args.args[0]
        self.assertNotIn(VALUE, " ".join(command))
        self.assertNotIn(VALUE, out + err)
        secret = yaml.safe_load(run.call_args.kwargs["input"])
        self.assertEqual(secret["metadata"], {"name": "cf", "namespace": "cert-manager"})
        self.assertEqual(base64.b64decode(secret["data"]["api-token"]).decode(), VALUE)

    def test_empty_value_changes_nothing(self) -> None:
        status, run, _, _ = self.run_tool("\n")
        self.assertEqual(status, 2)
        run.assert_not_called()

    def test_kubectl_failure_is_reported_without_the_value(self) -> None:
        status, _, out, err = self.run_tool(VALUE + "\n", returncode=1)
        self.assertEqual(status, 1)
        self.assertIn("denied", err)
        self.assertNotIn(VALUE, out + err)

    def test_value_of_the_wrong_form_changes_nothing_and_is_not_shown(self) -> None:
        extra = ("--pattern", "https://.+/o/")
        status, run, out, err = self.run_tool(VALUE + "\n", extra=extra)
        self.assertEqual(status, 2)
        run.assert_not_called()
        self.assertNotIn(VALUE, out + err)
        self.assertEqual(self.run_tool("https://x/p/t/o/\n", extra=extra)[0], 0)

    def test_annotations_are_set(self) -> None:
        _, run, _, _ = self.run_tool(VALUE + "\n", extra=("--annotation", "a/expires=2027-12-24"))
        secret = yaml.safe_load(run.call_args.kwargs["input"])
        self.assertEqual(secret["metadata"]["annotations"], {"a/expires": "2027-12-24"})


if __name__ == "__main__":
    unittest.main()

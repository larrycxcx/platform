"""Tests for cloud_ghcr_auth.py: the token goes to ssh's stdin and nowhere else."""

from __future__ import annotations

import io
import os
import sys
import unittest
from typing import Any
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import cloud_ghcr_auth as tool
import yaml

ARGS = ["--host", "192.0.2.1", "--key", "key-file", "--user", "someone"]
TOKEN = "ghp_not_a_real_token"


class GhcrAuthTest(unittest.TestCase):
    def run_tool(
        self, stdin: str, stdout: str = "restarted\n", code: int = 0
    ) -> tuple[int, Any, str]:
        completed = mock.Mock(returncode=code, stdout=stdout, stderr="ssh: connect refused\n")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", return_value=completed) as run, \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            status = tool.main(ARGS)
        return status, run, out.getvalue() + err.getvalue()

    def test_token_goes_to_ssh_stdin_only(self) -> None:
        status, run, printed = self.run_tool(TOKEN + "\n")
        self.assertEqual(status, 0)
        self.assertNotIn(TOKEN, " ".join(run.call_args.args[0]))
        self.assertNotIn(TOKEN, printed)
        written = yaml.safe_load(run.call_args.kwargs["input"])
        self.assertEqual(
            written, {"configs": {"ghcr.io": {"auth": {"username": "someone", "password": TOKEN}}}}
        )

    def test_remote_command_is_private_and_restarts_k3s(self) -> None:
        self.assertIn("umask 077", tool.REMOTE)
        self.assertIn("systemctl restart k3s", tool.REMOTE)

    def test_empty_token_changes_nothing(self) -> None:
        status, run, _ = self.run_tool("\n")
        self.assertEqual(status, 2)
        run.assert_not_called()

    def test_failure_is_reported_without_the_token(self) -> None:
        status, _, printed = self.run_tool(TOKEN + "\n", stdout="", code=255)
        self.assertEqual(status, 1)
        self.assertIn("connect refused", printed)
        self.assertNotIn(TOKEN, printed)


if __name__ == "__main__":
    unittest.main()

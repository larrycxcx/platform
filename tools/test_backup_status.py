"""Tests for backup_status.py: missing, old and expiring backups are reported."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import backup_status as tool

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
FAR = "2027-12-24"


def cronjob(last: str | None = "2026-12-24T08:30:40Z", suspend: bool = False) -> dict[str, Any]:
    return {"spec": {"suspend": suspend}, "status": {"lastSuccessfulTime": last} if last else {}}


class CheckProjectTest(unittest.TestCase):
    def check(self, job: dict[str, Any] | None, expires: str = FAR) -> tuple[bool, str]:
        return tool.check_project(job, expires, NOW)

    def test_recent_backup_is_ok(self) -> None:
        ok, text = self.check(cronjob())
        self.assertTrue(ok)
        self.assertIn("3.5 h ago", text)

    def test_problems_are_reported(self) -> None:
        cases = {
            "no CronJob": self.check(None),
            "never succeeded": self.check(cronjob(None)),
            "suspended": self.check(cronjob(suspend=True)),
            "OVERDUE": self.check(cronjob("2026-12-23T09:59:00Z")),
            "UNKNOWN": self.check(cronjob(), ""),
            "RENEW": self.check(cronjob(), "2027-01-10"),
            "EXPIRED": self.check(cronjob(), "2026-12-24"),
        }
        for expected, (ok, text) in cases.items():
            with self.subTest(expected):
                self.assertFalse(ok)
                self.assertIn(expected, text)

    def test_one_missed_hour_is_tolerated(self) -> None:
        self.assertTrue(self.check(cronjob("2026-12-23T10:01:00Z"))[0])


class MainTest(unittest.TestCase):
    def test_database_without_backup_fails_and_other_statefulsets_are_ignored(self) -> None:
        items = [
            {"kind": "StatefulSet", "metadata": {"name": "postgres", "namespace": "a"}},
            {"kind": "StatefulSet", "metadata": {"name": "other", "namespace": "b"}},
        ]
        outputs = [mock.Mock(returncode=0, stdout=json.dumps({"items": items})),
                   mock.Mock(returncode=0, stdout="")]
        out = io.StringIO()
        with mock.patch("subprocess.run", side_effect=outputs), contextlib.redirect_stdout(out):
            self.assertEqual(tool.main(["--context", "oci"]), 1)
        self.assertEqual(out.getvalue(), "FAIL backup a: no CronJob postgres-backup\n")


if __name__ == "__main__":
    unittest.main()

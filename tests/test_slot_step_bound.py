"""The slot timeout must allow the action to report failure before cancellation."""

import io
import subprocess
import unittest
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from github_cron_trigger import steps
from github_cron_trigger.github import GH_CALL_MAX_SECONDS, GitHubError, gh_api

NOW = datetime(2026, 9, 28, 6, 36, tzinfo=UTC)
COMMIT = "1" * 40
WORKFLOW = 'name: Backup\non:\n  schedule:\n    - cron: "30 19 * * *"\njobs: {}\n'
DELIVERIES = {
    "schedule": ("--schedule-cron", "30 19 * * *"),
    "repository_dispatch": (
        "--payload-cron",
        "30 19 * * *",
        "--payload-slot",
        "2026-09-27T19:30Z",
    ),
    "workflow_run": (
        "--parent-path",
        ".github/workflows/backup.yml",
        "--parent-sha",
        COMMIT,
        "--parent-event",
        "schedule",
        "--parent-created-at",
        "2026-09-27T19:31:00Z",
    ),
}


class SlotStepBoundTest(unittest.TestCase):
    def test_gh_call_holds_both_wait_budgets_and_every_attempt(self) -> None:
        # The last ordinary attempt can be rate-limited. Charge each attempt's
        # actual timeout and record what the shared policy spends on waits.
        attempts: list[float] = []
        waits: list[float] = []

        def run(
            command: Sequence[str], *, timeout: float, **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            attempts.append(timeout)
            if len(attempts) == 4:
                return subprocess.CompletedProcess(command, 1, "", "gh: HTTP 429")
            raise subprocess.TimeoutExpired(command, timeout)

        with (
            patch.object(subprocess, "run", side_effect=run),
            redirect_stderr(io.StringIO()),
            self.assertRaises(GitHubError) as raised,
        ):
            gh_api(
                ["repos/owner/private-repository"],
                sleep=waits.append,
                operation="read repository",
            )
        self.assertEqual(sum(attempts) + sum(waits), GH_CALL_MAX_SECONDS)
        # The final timeout is reported after the retry budget is exhausted.
        self.assertIn("read repository", str(raised.exception))
        self.assertNotIn("private-repository", str(raised.exception))

    def test_bound_covers_actual_slot_subprocesses_on_each_scheduled_path(self) -> None:
        # An extra workflow or ledger read must increase the bound. Observe
        # subprocesses through the slot command and run the actual yq calls.
        run_real = subprocess.run
        gh_calls: list[Sequence[str]] = []
        yq_timeouts: list[float] = []

        def run(
            command: Sequence[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if command[0] != "gh":
                yq_timeouts.append(kwargs["timeout"])
                return cast(
                    "subprocess.CompletedProcess[str]", run_real(command, **kwargs)
                )
            gh_calls.append(command)
            endpoint = next(part for part in command if part.startswith("repos/"))
            if "/contents/.github/workflows/backup.yml?" in endpoint:
                return subprocess.CompletedProcess(command, 0, WORKFLOW, "")
            if "/git/ref/" in endpoint:
                return subprocess.CompletedProcess(command, 1, "", "gh: HTTP 404")
            raise AssertionError(f"unexpected gh call: {command}")

        for event, fields in DELIVERIES.items():
            gh_calls.clear()
            yq_timeouts.clear()
            with (
                self.subTest(event=event),
                TemporaryDirectory() as directory,
                patch.object(subprocess, "run", side_effect=run),
                redirect_stdout(io.StringIO()),
            ):
                output = Path(directory) / "slot-outputs"
                args = [
                    "--repo",
                    "owner/name",
                    "--workflow-ref",
                    "owner/name/.github/workflows/backup.yml@refs/heads/main",
                    "--workflow-sha",
                    COMMIT,
                    "--event-name",
                    event,
                    "--github-output",
                    str(output),
                    *fields,
                ]
                self.assertEqual(steps.slot_main(args, now=NOW), 0)
                self.assertIn("run=true\n", output.read_text())
                self.assertEqual(len(gh_calls), 2)
                actual_budget = len(gh_calls) * GH_CALL_MAX_SECONDS + sum(yq_timeouts)
                self.assertEqual(actual_budget, steps.SLOT_STEP_MAX_SECONDS)

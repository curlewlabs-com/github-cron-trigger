"""Check that invalid GitHub replies do not expose ledger request data."""

import subprocess
import unittest
from unittest.mock import patch

from github_cron_trigger import slot_ledger
from github_cron_trigger.github import GitHubError


class InvalidReplyTest(unittest.TestCase):
    def test_invalid_object_names_do_not_echo_command_or_response(self) -> None:
        # Even a successful gh process can return an invalid object name.
        # The log must be safe when a reply echoes request or response data.
        repo = "owner/name"
        path = "github-cron-trigger/private-workflow.yml/record"
        response = "private-response"
        reply = subprocess.CompletedProcess("gh", 0, response, "")
        for operation, problem in (
            (lambda: slot_ledger.ref_target(repo, path), "invalid object name"),
            (
                lambda: slot_ledger.create_ref(repo, path, "slot record"),
                "invalid blob object name",
            ),
        ):
            with self.subTest(problem=problem):
                with (
                    patch.object(subprocess, "run", return_value=reply),
                    self.assertRaisesRegex(GitHubError, problem) as raised,
                ):
                    operation()
                self.assertNotIn(path, str(raised.exception))
                self.assertNotIn(response, str(raised.exception))

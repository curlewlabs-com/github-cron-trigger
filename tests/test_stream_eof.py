"""Exercise clock retry admission with gh reading a cut-short HTTP reply."""

import os
import subprocess
import unittest
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from gh_transient import is_transient

from github_cron_trigger import clock, slot_ledger
from github_cron_trigger.clock_marks import mark_for
from github_cron_trigger.cron_slots import parse_cron
from github_cron_trigger.github import GH_TIMEOUT_SECONDS, GitHubError, gh_api

REPO = "owner/name"
SCHEDULE = parse_cron("0 0 * * *")
SLOT = datetime(2026, 1, 2, tzinfo=UTC)
MARK = mark_for("daily.yml", SCHEDULE, SLOT)
BLOB = "a" * 40


def send_reply(
    handler: BaseHTTPRequestHandler,
    status: int,
    body: bytes = b"",
    *,
    truncated: bool = False,
) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body) + truncated))
    handler.end_headers()
    handler.wfile.write(body)


@contextmanager
def github(
    respond: Callable[[BaseHTTPRequestHandler, int], None],
) -> Generator[list[tuple[str, str]]]:
    requests: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requests.append((self.command, self.path))
            respond(self, len(requests))

        do_GET = do_POST = do_DELETE = handle_request

        def log_message(self, format: str, *args: object) -> None:
            pass

    with (
        TemporaryDirectory() as state,
        HTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        thread = Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}/"

        def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
            args = [
                base + value if value.startswith("repos/") else value
                for value in command
            ]
            return subprocess.run(
                args,
                capture_output=True,
                check=False,
                timeout=GH_TIMEOUT_SECONDS,
                encoding="utf-8",
                env={
                    "PATH": os.environ["PATH"],
                    "GH_TOKEN": "fixture",
                    "GH_CONFIG_DIR": state,
                    "XDG_STATE_HOME": state,
                    "GH_NO_UPDATE_NOTIFIER": "1",
                    "GH_TELEMETRY": "false",
                },
            )

        def skip_wait(seconds: float) -> None:
            pass

        api = partial(gh_api, sleep=skip_wait, run=run)
        try:
            with (
                patch.object(clock, "gh_api", api),
                patch.object(slot_ledger, "gh_api", api),
            ):
                yield requests
        finally:
            server.shutdown()
            thread.join()


class StreamEofTest(unittest.TestCase):
    def test_successful_dispatch_returns_actual_http_status(self) -> None:
        # Preserve the reply from gh rather than assuming the documented code.
        for expected in (202, 204):

            def respond(
                handler: BaseHTTPRequestHandler, _: int, status: int = expected
            ) -> None:
                send_reply(handler, status)

            with self.subTest(status=expected), github(respond):
                status = clock.GitHubRemote().dispatch(
                    REPO, "daily.yml", SCHEDULE, SLOT
                )
                self.assertEqual(status, expected)

    def test_cut_reply_after_accepting_dispatch(self) -> None:
        # Every dispatch POST can emit an event, even if the gateway cuts short
        # the reply after GitHub accepted it.
        def respond(handler: BaseHTTPRequestHandler, attempt: int) -> None:
            if attempt == 1:
                send_reply(handler, 502, b'{"message":"Bad Gateway"}', truncated=True)
            else:
                send_reply(handler, 204)

        with github(respond) as requests, self.assertRaises(GitHubError) as caught:
            clock.GitHubRemote().dispatch(REPO, "daily.yml", SCHEDULE, SLOT)
        self.assertEqual(caught.exception.stderr, "unexpected EOF")
        self.assertEqual(requests, [("POST", f"/repos/{REPO}/dispatches")])

    def test_cut_reply_after_deleting_mark_keeps_replacement(self) -> None:
        # Another clock may claim the name after the first deletion applies.
        # A repeated DELETE would delete that clock's mark too.
        for pruning in (False, True):
            with self.subTest(pruning=pruning):
                owner = "original"

                def respond(handler: BaseHTTPRequestHandler, attempt: int) -> None:
                    nonlocal owner
                    if attempt == 1:
                        owner = "replacement"
                        send_reply(
                            handler, 502, b'{"message":"Bad Gateway"}', truncated=True
                        )
                    else:
                        owner = ""
                        send_reply(handler, 204)

                remote = clock.GitHubRemote()
                with (
                    github(respond) as requests,
                    self.assertRaises(GitHubError) as caught,
                ):
                    if pruning:
                        remote.remove(REPO, [MARK])
                    else:
                        remote.release(REPO, MARK)
                self.assertEqual(caught.exception.stderr, "unexpected EOF")
                self.assertEqual(
                    requests, [("DELETE", f"/repos/{REPO}/git/refs/{MARK.path}")]
                )
                self.assertEqual(owner, "replacement")

    def test_complete_gateway_error_still_retries_clock_writes(self) -> None:
        # The words alone could be in a completed HTTP response. A guard
        # that refuses every retry, or matches a substring, loses the retry.
        def respond(handler: BaseHTTPRequestHandler, attempt: int) -> None:
            if attempt == 1:
                send_reply(handler, 502, b'{"message":"upstream unexpected EOF"}')
            else:
                send_reply(handler, 204)

        remote = clock.GitHubRemote()
        operations = (
            ("dispatch", partial(remote.dispatch, REPO, "daily.yml", SCHEDULE, SLOT)),
            ("release", partial(remote.release, REPO, MARK)),
            ("prune", partial(remote.remove, REPO, [MARK])),
        )
        for name, operation in operations:
            with self.subTest(operation=name), github(respond) as requests:
                operation()
                self.assertEqual(len(requests), 2)

    @unittest.skipUnless(
        is_transient("unexpected EOF"),
        "Bare stream EOF becomes retryable in gh-transient v0.7.2",
    )
    def test_cut_read_and_blob_create_keep_the_dependency_retry(self) -> None:
        # Reading and recreating the same content-addressed blob are safe.
        def respond(handler: BaseHTTPRequestHandler, attempt: int) -> None:
            if attempt in (1, 3):
                send_reply(handler, 502, b'{"message":"Bad Gateway"}', truncated=True)
            elif attempt == 2:
                send_reply(handler, 200, b'{"object":{"sha":"' + BLOB.encode() + b'"}}')
            elif attempt == 4:
                send_reply(handler, 201, b'{"sha":"' + BLOB.encode() + b'"}')
            else:
                send_reply(handler, 201, b"{}")

        with github(respond) as requests:
            self.assertEqual(slot_ledger.ref_target(REPO, MARK.path), BLOB)
            self.assertTrue(slot_ledger.create_ref(REPO, MARK.path, "the same blob"))
        self.assertEqual(
            requests,
            [
                ("GET", f"/repos/{REPO}/git/ref/{MARK.path}"),
                ("GET", f"/repos/{REPO}/git/ref/{MARK.path}"),
                ("POST", f"/repos/{REPO}/git/blobs"),
                ("POST", f"/repos/{REPO}/git/blobs"),
                ("POST", f"/repos/{REPO}/git/refs"),
            ],
        )

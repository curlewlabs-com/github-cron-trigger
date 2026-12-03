"""Calls to the GitHub API, through the `gh` CLI.

`gh` carries the token whichever way it arrives - a workflow step's GH_TOKEN,
or an operator's own `gh auth` login on a clock host - and every call here
retries a busy or unreachable API before giving up, because each caller turns a
failure into a red run or a skipped tick. Which failures are GitHub not
answering, and the ladder a call is re-issued on, are gh-transient's
(is_transient, retry_transient); this module runs the call and says what its
failure is raised as.
"""

import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence

from gh_transient import (
    RATE_LIMIT_COOLDOWN_SECONDS,
    RETRY_DELAYS_SECONDS,
    http_failure,
    is_transient,
    retry_transient,
)

# Bound on every `gh` call, so a stalled socket cannot hold a workflow step or an
# unattended clock tick open until an outer timeout kills it without a report.
# A caller sizing a job timeout counts this once per attempt, including the
# attempts from gh-transient's ordinary ladder and separate cooldown.
GH_TIMEOUT_SECONDS = 30

# A call can spend both budgets. Each wait permits another attempt.
GH_CALL_MAX_SECONDS = (
    (1 + len(RETRY_DELAYS_SECONDS) + 1) * GH_TIMEOUT_SECONDS
    + sum(RETRY_DELAYS_SECONDS)
    + RATE_LIMIT_COOLDOWN_SECONDS
)

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


class GitHubError(Exception):
    """A GitHub API call failed in a way the caller must not paper over.

    `stderr` is what `gh` printed, and `transient` whether it says GitHub
    failed to serve the call (gh-transient's is_transient) - the one failure
    gh_api re-issues. The original `stderr` lets retry_transient recognise a rate
    limit and give it the separate cooldown.
    """

    stderr: str = ""
    transient: bool = False


class HttpError(GitHubError):
    """GitHub answered with a non-success status after any retries.

    The ledger inspects the message to distinguish HTTP 422 responses. It can
    contain request or response data, so it stays out of the diagnostic.
    """

    def __init__(self, status: int, message: str, *, operation: str = "gh api") -> None:
        super().__init__(f"`{operation}`: HTTP {status}")
        self.status = status
        self.message = message


def _failure(operation: str, exit_code: int, stderr: str) -> GitHubError:
    for line in stderr.splitlines():
        answered = http_failure(line)
        if answered is not None:
            error: GitHubError = HttpError(*answered, operation=operation)
            break
    else:
        error = GitHubError(f"`{operation}`: gh exited {exit_code}")
    error.stderr = stderr
    error.transient = is_transient(stderr)
    return error


def _run_gh(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        # gh writes UTF-8 whatever the host's locale, and a runner's locale is
        # often C, which would refuse a workflow file's non-ASCII text.
        encoding="utf-8",
        # Raw HTTP headers may contain bytes outside UTF-8, even on success.
        errors="surrogateescape" if "--include" in command[2:] else "strict",
        timeout=GH_TIMEOUT_SECONDS,
        check=False,
    )


def gh_api(
    args: Sequence[str],
    sleep: Callable[[float], None] = time.sleep,
    run: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = _run_gh,
    *,
    operation: str,
    retry_stream_eof: bool = True,
) -> str:
    """Run `gh api` with the given arguments and return its stdout.

    Re-issues a call GitHub failed to serve on gh-transient's ladder and
    independent rate-limit cooldown. Each retry logs to stderr. POSTs are
    re-issued too. A retried ledger write can find its own
    earlier attempt already applied, and slot_ledger.record treats the
    resulting 422 as success. A retried dispatch can send the same slot again
    if GitHub accepted the first request and its reply was lost.

    Use a fixed operation label so diagnostics can distinguish requests without
    exposing their arguments or response text.
    """
    command = ["gh", "api", *args]

    def attempt() -> str:
        try:
            completed = run(command)
        except subprocess.TimeoutExpired:
            # A stalled socket is GitHub not answering, as a 5xx is.
            error = GitHubError(
                f"`{operation}`: gh timed out after {GH_TIMEOUT_SECONDS}s"
            )
            error.transient = True
            raise error from None
        except FileNotFoundError:
            raise GitHubError("the `gh` CLI is not on PATH") from None
        if completed.returncode == 0:
            return completed.stdout
        raise _failure(operation, completed.returncode, completed.stderr.strip())

    def can_retry(error: Exception) -> bool:
        if not isinstance(error, GitHubError) or not error.transient:
            return False
        # Match gh-transient's whole-diagnostic rule. The server can act before
        # the reply is cut short, so replay can dispatch twice or delete a
        # claim another clock took after the first delete.
        return retry_stream_eof or error.stderr.splitlines() != ["unexpected EOF"]

    def say_retry(delay: float, error: Exception) -> None:
        if isinstance(error, HttpError):
            summary = f"HTTP {error.status}"
        else:
            summary = "transient GitHub CLI failure"
        print(f"retrying `{operation}` in {delay}s: {summary}", file=sys.stderr)

    return retry_transient(
        attempt,
        can_retry,
        separate_rate_limit_cooldown=True,
        on_retry=say_retry,
        sleep=sleep,
    )


def check_repo(repo: str) -> str:
    """`repo` itself, once it is known to be in the form owner/name: it becomes
    part of every API path, where a '/' or '..' would address another one."""
    if not _REPO.match(repo):
        raise ValueError(f"repository {repo!r} is not in the form owner/name")
    return repo

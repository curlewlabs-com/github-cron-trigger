# Contributing

Thanks for your interest in improving `github-cron-trigger`. The bar for a
change is whether it keeps every scheduled slot running on time without redoing
work the ledger records done. Bug fixes, sharper refusals of input the tool
cannot resolve exactly, support for another host or runner, and clearer docs are
all welcome.

## Before a large change

Open an issue describing the problem first. The slot rules decide when a run
skips work as done: which delivery a run is, how a late `schedule` run is
attributed, when the ledger is read and written, and what is refused. A short
discussion up front saves rework.

## Running the checks

Use Git on PATH and a Python 3.12 or newer interpreter with venv and pip
support. Check `python3 --version` and use the path to a supported interpreter
in the venv creation command if the default is older. The README's
[hosting instructions](README.md#hosting-it) explain Ubuntu's venv packages. The
retry tests use the `gh` CLI on PATH to read loopback HTTP replies.
If `.venv` already exists, substitute an unused directory outside the checkout
in both setup commands.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e . -r requirements-dev.txt
python3 -m unittest discover -s tests -t .
mypy
```

The install step fetches gh-transient and the type checker. CI prepares the
same gh-transient release with its action.

The tests parse real YAML with the yq on PATH, which must be mikefarah's at the
version the README's "Requirements" names; Homebrew's `yq` is it. CI also
runs `tests/live_check.py` against GitHub's API, with a token that can write
refs; it cleans up everything it writes.

## Conventions

- **Tests ship with the change.** A bug fix or a feature includes a test in the
  same pull request. A test that guards a failure mode says which one.
- **Real inputs over hand-built ones.** Workflow files in tests are YAML text
  parsed by the real parser, not dictionaries shaped like what a parser might
  return. Only the network calls are replaced.
- **No clock in the tests.** Code that decides on "now" takes it as an
  argument, and tests pass hardcoded UTC instants, including ones whose local
  date differs from their UTC date.
- **Fail closed on invalid input and unreadable required state.** A valid
  backstop delivery uses the slot inferred when its slot command starts.
  A late run can therefore proceed under a newer ledger key.
- **One dependency at runtime, gh-transient.** The actions run with a token that
  can write to the user's repository, so the code they run stays small: the
  standard library, and gh-transient, which owns the catalogue of `gh` failure
  shapes, so a shape learned from one live failure reaches every tool reading
  GitHub through `gh`. Each action takes it as an action pinned by commit, which
  the runner downloads before the job starts, so nothing installs it mid-job.
  Beyond `python3` and `gh`, the one tool the package runs is the host's yq, and
  nothing downloads it.
- **Each action's run step calls a script.** Its `run:` in `action.yml` is one call
  of the `run.sh` beside it, with inputs passed through `env:`, so shellcheck
  reads all of the shell the action runs.
- **Pin dependencies exactly.** Action references and the tools in
  `requirements-dev.txt` are exact versions, so a resolver cannot move them.
  Renovate proposes their updates; a pin written inline in a workflow needs a
  `# renovate:` comment above it saying what the literal is.
- **Comments explain why, not what.**
- **Keep tracked text ASCII.** Use plain hyphens and words instead of Unicode
  punctuation or decorative symbols.

## Compatibility

The dispatch event type and payload keys, the ledger's ref layout, the actions'
inputs and outputs, the command-line interface, and the names the package root
exports are the contract. A clock and the actions in a repository are upgraded
separately, and a ledger outlives any one release, so from 1.0.0 on a change to
any of them is a major version. Before 1.0.0 it is a minor version, and its
release notes say how to move.

## Submitting

Keep each pull request focused on one change, make sure the checks pass, and
describe the why in the pull request body. CI must be green before merge.

## Releasing

A patch or minor release needs no approval: whoever cuts it follows the steps
below in order, on a `main` commit whose required checks have passed. A major
version, a 1.0, or a minor before 1.0 that changes an interface consumers use
needs the maintainer's explicit approval before its tag is pushed.

Every release gets a fixed `vMAJOR.MINOR.PATCH` tag. The repository blocks
updates and deletions of those tags, and publishing the GitHub Release makes
the tag and its assets immutable. The floating `vMAJOR` tag is moved to each new
release in that major series, so workflows on `@v0` get fixes. Never attach a
release to the floating tag, because immutability would stop the next move.

1. Bump `version` in `pyproject.toml` and merge that to `main`.
2. Tag the merge commit `vMAJOR.MINOR.PATCH` and push the tag.
3. Move `vMAJOR` to the same commit and push it.
4. In `notes.md`, put the clock's install command below under an Install
   heading near the top. Replace `<tag>` with the exact fixed tag, including
   its `v` prefix.

   ```sh
   "$HOME/.venvs/github-cron-trigger/bin/python" -m pip install "github-cron-trigger @ git+https://github.com/curlewlabs-com/github-cron-trigger@<tag>"
   ```

5. Publish the fixed tag with
   `gh release create vMAJOR.MINOR.PATCH --notes-file notes.md`.

## License

By submitting a contribution for inclusion in this project, you agree that it
is licensed under the MIT and Apache-2.0 licenses, as the README's License
section describes, without any additional terms or conditions.

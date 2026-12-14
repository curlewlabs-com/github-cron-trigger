# github-cron-trigger

Dispatch due slots for GitHub Actions workflows from an external clock,
with GitHub's own `schedule` trigger as the backstop.

## Why

GitHub starts a `schedule` run when its queue reaches it, which can be hours
after the cron instant, and it drops some runs outright when the queue is deep.
Moving the cron minute off the hour does not help once the queue is backed up.

An external clock can submit an API dispatch as soon as a slot is due. The
clock and GitHub's backstop give a slot two paths to the same workflow, and
replays can add deliveries. A repeat can export another backup, advance a
staged rollout again, or file another issue.

This project has three parts:

- **The clock** (`tick`) runs on any host with a scheduler. It considers each
  enrolled line's newest due slot for a `repository_dispatch` on each tick.
- **The slot action** resolves the slot and checks the ledger. A delivery
  skips the work when it finds a completion record.
- **The done action** writes the completion record after the work succeeds.

A workflow whose repeated runs are harmless (a reconciler) needs only the clock.

## Concepts

- **Slot**: one firing of one `cron:` line, meaning the line and the UTC instant
  it names. For a backstop run, the slot action uses the line and the time
  sampled when the slot command starts ("Once a day per line").
- **Delivery**: a slot reaches a workflow through GitHub's `schedule` event, or
  through a `repository_dispatch` whose event type is
  `github-cron-trigger/<workflow file>` and whose `client_payload` names the
  line as `cron` and the instant as `slot` (`YYYY-MM-DDTHH:MMZ`).
- **Ledger**: one git ref per finished slot,
  `refs/github-cron-trigger/<workflow file>/<cron line>/<YYYYMMDDTHHMMZ>`. A
  ref outside `refs/heads` and `refs/tags` is not a branch or a tag; nothing
  lists it in the UI or fetches it by default. `slot_ledger.py` says why a ref
  is the record and how the line is written into it.
- **Mark**: a clock's claim of a slot, its permission to send it, also a git
  ref, under `refs/github-cron-trigger-clock/`. Marks are how several clocks
  share the work: only the clock whose claim succeeded may send ("The clock").
- **Part**: a run whose legs are recorded separately (one per environment, say)
  records `<slot>.<part>` for each leg. A later delivery can repeat a leg
  whose completion record is missing.

## Enrolling a workflow

Keep the `schedule:` trigger, add the dispatch trigger, and split the workflow
into a slot job, the work, and a record job:

```yaml
on:
  schedule:
    - cron: "30 19 * * *"
  repository_dispatch:
    types: [github-cron-trigger/backup.yml]
  workflow_dispatch:

# Deliveries of one slot can be in flight at once. A shared group runs them
# one after the other, and `queue: max` keeps a third arrival from cancelling
# the one already waiting.
concurrency:
  group: backup
  queue: max
  cancel-in-progress: false

permissions: {}

jobs:
  slot:
    runs-on: ubuntu-latest
    timeout-minutes: 12 # Holds SLOT_STEP_MAX_SECONDS with room for job overhead.
    permissions:
      contents: read
    outputs:
      scheduled: ${{ steps.slot.outputs.scheduled }}
      slot: ${{ steps.slot.outputs.slot }}
      cron: ${{ steps.slot.outputs.cron }}
      run: ${{ steps.slot.outputs.run }}
    steps:
      - id: slot
        uses: curlewlabs-com/github-cron-trigger/slot@v0

  work:
    needs: slot
    if: needs.slot.outputs.run == 'true'
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7.0.1
      - run: ./back-up.sh

  record:
    needs: [slot, work]
    if: needs.slot.outputs.scheduled == 'true' && needs.work.result == 'success'
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: curlewlabs-com/github-cron-trigger/done@v0
        with:
          slot: ${{ needs.slot.outputs.slot }}
          cron: ${{ needs.slot.outputs.cron }}
```

A workflow is **enrolled** when it declares `repository_dispatch` with the type
`github-cron-trigger/<its own file name>`. A copied workflow keeps the old file
name in its type, so the clock refuses it rather than sending its slots under a
type it does not listen to.

**The concurrency group runs a slot's deliveries one at a time** ("One run at a
time" says why, and what other workflows declare).

**Why a separate record job.** Recording needs `contents: write`, a token that
can push to the repository. In its own job, holding nothing else, that grant is
never in reach of the work's steps or of anything they install.

**Add the check action to your pull request checks** ("Checking workflow
files"). A workflow the clock or the slot action refuses otherwise merges green
and then fails on every tick and every scheduled run.

### The slot action's outputs

- `scheduled`: `true` for a `schedule` or `repository_dispatch` delivery, or a
  `workflow_run` from one (see "Chained workflows"). Direct manual and
  pull request runs give `false`. A chained run must first read its parent
  workflow even when the parent was triggered manually.
- `slot` and `cron`: the instant and the line of the slot the run belongs to,
  empty when not scheduled.
- `run`: `false` when the selected record exists. A nonempty `part` selects
  that part's suffixed ref. An empty or omitted `part` selects the
  unsuffixed whole-slot ref.

The action also writes one line to the job summary: the slot, which delivery
brought it, and whether this run does the work.

### Once a day per line

For a `schedule` delivery the slot is the latest instant of the named cron
line at or before the time sampled when the slot command starts. GitHub's
event names the line without its instant. If the slot job starts after the
next instant, it selects that later slot. This is exact only while the delay
is shorter than the line's period, and GitHub's delay runs to hours. So
**each `cron:` line of a workflow that uses the slot action must fire at
most once a day**: a single
minute and a single hour. A `schedule` delivery of a line that fires more often
is refused rather than attributed to whichever of its instants happens to be
latest, and the clock reports such a workflow instead of delivering it. A
dispatched slot is always exact. Both refusals name the lines to write instead,
and the check action catches the mistake before it merges ("Checking workflow
files").

A workflow can carry several lines, each with its own slots. A weekly line and
a daily line that fire in the same minute are separate slots with separate
records.

### Running more often than daily

Write one line per instant of the day instead of one line that fires several
times. GitHub names the line that fired, so each line's late delivery is still
attributable:

```yaml
on:
  schedule:
    # Hourly at :17, one line per hour, because each line must fire at most
    # once a day.
    - cron: "17 0 * * *"
    - cron: "17 1 * * *"
    # ... one line for each hour in between ...
    - cron: "17 23 * * *"
  repository_dispatch:
    types: [github-cron-trigger/probe.yml]
```

These lines name the same due instants as `17 * * * *`. The clock
considers each line separately:

- Each line has its own records in the ledger, and `missed` reports each line
  on its own.
- Nothing can chain off the workflow through `workflow_run`, because a chained
  run cannot tell which of its parent's lines fired ("Chained workflows").

A line that fires every few minutes would need hundreds of lines. A job that
runs that often is usually safe to repeat, and is better enrolled as a
reconciler ("Enrolling a reconciler"), which needs no slot action and may fire
as often as it likes.

### Recording in parts

A job whose legs succeed or fail independently, such as a matrix over
environments, can record each leg as a part. Pass the same `part` to both
actions:

```yaml
- id: slot
  uses: curlewlabs-com/github-cron-trigger/slot@v0
  with:
    part: ${{ matrix.environment }}
```

A later delivery can repeat legs whose part record is missing. The clock's
dispatch gate reads the whole-slot record ("The clock").

### In a reusable workflow

The slot and done steps can live in a reusable workflow that the enrolled
workflow calls from its own repository (`uses: ./.github/workflows/<file>`),
so that several enrolled workflows share one definition of them. A called
workflow runs inside its caller's run, and GitHub names the caller's file and
commit in `GITHUB_WORKFLOW_REF` and `GITHUB_WORKFLOW_SHA` there, so the slot
action resolves the caller's lines and both actions key the ledger by the
caller's file name. The schedule, the enrollment and the concurrency group
stay in the caller, and so does the record job's condition on the caller's own
work.

The check, the clock and the missed-slot report follow such a call into the
called file, so the caller is held to the slot action's rules and its missed
slots are reported. A workflow called from another repository runs the same
way, but none of them can read it: its caller's lines are left to the slot
step's own refusal at run time, and its missed slots go unreported.

## Enrolling a reconciler

A workflow that reads the current state on every run and changes only what is
out of date is harmless to run again, so it needs no slot action, no ledger and
no record job. Declaring the dispatch type and a concurrency group is the whole
enrollment:

```yaml
on:
  schedule:
    - cron: "17 * * * *"
  repository_dispatch:
    types: [github-cron-trigger/release-watch.yml]

concurrency:
  group: release-watch
  cancel-in-progress: false
```

"One run at a time" says why a reconciler needs the group.

Without the slot action, a line may fire more than once a day. Each dispatch
names its exact slot, so nothing has to be attributed by time.

## Chained workflows

A workflow that runs after a scheduled one through `workflow_run`, rather than
on a schedule of its own, uses the same slot action unchanged. A `workflow_run`
run with a scheduled parent uses the latest instant of the parent's cron
line at or before the parent run's creation time. This applies to both
`schedule` and `repository_dispatch` parents. A replay with an older slot
in the parent's dispatch payload can therefore select a newer ledger
key in the child. The child checks its own ledger for that key. For every
`workflow_run`, the action reads and parses the parent workflow file first.
That requires repository read access and yq, even when the parent event
will resolve to an unscheduled run.

A scheduled parent must carry exactly one `cron:` line, because a run does
not say which line fired it. That line must fire at most once a day, for
the same reason as a `schedule` delivery. A parent split into one line per instant
("Running more often than daily") cannot be chained off. Have the work run in
the parent's own jobs instead.

Re-delivering a chained slot through its parent works only while that slot is
still the parent line's newest, because the chained run takes the parent
line's newest slot whatever the parent was sent.

A chained workflow declares a concurrency group as well, as any workflow
running the slot action does ("One run at a time").

## One run at a time

Every enrolled workflow, and every workflow that runs the slot action,
declares a concurrency group its scheduled runs share. Enrolling makes runs
overlap where they rarely did: when GitHub's queue is short, its `schedule` run
and the clock's dispatch of the same slot can start minutes apart, and a slow run
can still be going when the next slot arrives.

- **A workflow running the slot action** needs the group to run a slot's
  deliveries one at a time. The slot check and the record are separate calls, so
  deliveries of one slot running side by side could each find the slot owed and
  each do the work. Serialized, a later delivery starts only after the earlier
  one has finished, and it skips if that one recorded the slot. Declare
  `queue: max` with `cancel-in-progress: false`, as the example under
  "Enrolling a workflow" does: by default a group holds one waiting run and
  cancels it when another arrives, and a cancelled delivery leaves its slot to
  a later delivery, if one is coming.
- **A chained workflow** declares a group as well; the parent's declaration
  does not reach it. The parent's group keeps the parent's deliveries apart,
  but each one starts a chained run as it finishes, and the first chained run
  can still be going when the second one starts.
- **A reconciler** needs one too. A reconciler is harmless to run again, not
  necessarily to run twice at once: two runs that read the same state can both
  act on it, as two that each open the same pull request would.
  `cancel-in-progress: false` on the default queue is enough here, without
  `queue: max`. A waiting run that a newer one replaces loses nothing, because
  the newer one reconciles from later state.

A workflow that also runs on pull requests, where a PR run only verifies or
dry-runs, can key that run by its run id so it never waits in the shared queue.
To cancel superseded PR work, also give every job on the PR path a job-level
group keyed on the PR number, with cancellation enabled only for PR runs. On
other events, key each job's group on the run id so the workflow-level group
alone orders deliveries. Add these concurrency blocks to the workflow and
jobs in "Enrolling a workflow":

```yaml
concurrency:
  group: ${{ github.event_name == 'pull_request' && format('backup-pr-{0}',
    github.run_id) || 'backup' }}
  queue: max
  cancel-in-progress: false

jobs:
  slot:
    concurrency:
      group:
        ${{ github.event_name == 'pull_request' && format('backup-slot-pr-{0}',
        github.event.pull_request.number) || format('backup-slot-run-{0}',
        github.run_id) }}
      cancel-in-progress: ${{ github.event_name == 'pull_request' }}

  work:
    concurrency:
      group:
        ${{ github.event_name == 'pull_request' && format('backup-work-pr-{0}',
        github.event.pull_request.number) || format('backup-work-run-{0}',
        github.run_id) }}
      cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

[GitHub's concurrency rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
refuse `queue: max` beside `cancel-in-progress: true` in the same block, so
deliveries queue at the workflow level and PR jobs supersede at the job level.
Use distinct group names for each workflow and job. For a matrix job, include
the matrix leg's identity in the PR and non-PR group names too, so legs do not
cancel or serialize each other.

Group `slot` as well as the work it gates. GitHub orders a group by when a job
starts waiting on it, rather than when its workflow was dispatched. Grouping
only `work` lets an older run whose `slot` finishes late reach the work group
after the newer run and cancel the newer job. `slot` has no dependencies, so
grouping it starts supersession at the beginning of the chain; carry this
pattern through every job on the PR path. The enrollment example's `record` job
skips PR runs, so it needs no PR group.

A PR run that touches what the deliveries guard, such as a plan that reads a
live state lock, stays in the shared workflow-level group instead.

## Checking workflow files

The clock reads the default branch, and the slot action reads a workflow only
when one of its deliveries arrives. So a workflow either one refuses can merge
green and fail afterwards, on every tick and every scheduled run. The check
action reads the checkout's workflow files with the same parser and the same
rules, and fails the job if there is a problem:

```yaml
on: pull_request

permissions:
  contents: read

jobs:
  cron-trigger:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7.0.1
      - uses: curlewlabs-com/github-cron-trigger/check@v0
```

It names, for each file in `.github/workflows` (or the directory the
`workflows` input gives):

- a file that cannot be read as one workflow;
- in an enrolled workflow, whatever the clock refuses: a dispatch type naming
  another file, no `cron:` line, a refused line, and, when the workflow runs
  the slot action (itself or in a workflow it calls, as "In a reusable
  workflow" says), a line firing more than once a day;
- in a workflow that runs the slot action without enrolling, a line the slot
  action refuses, since GitHub's own `schedule` still delivers it;
- in a chained workflow that runs the slot action, a parent whose line it
  cannot attribute.

It reads nothing from GitHub and needs no token. The same check runs outside
Actions, from a checkout's root, with the package installed (see "Hosting
it"):

```sh
"$HOME/.venvs/github-cron-trigger/bin/github-cron-trigger" check
```

The installed command, unlike `python3 -m`, does not put the checkout on its
import path, so a file there named like one of the package's modules is not
imported in its place.

## The clock

`tick` is the delivering half, run on a short interval by any scheduler outside
GitHub, on one host or several:

```sh
"$HOME/.venvs/github-cron-trigger/bin/github-cron-trigger" tick --repo owner/name --send
```

Each tick reads the workflow files of the repository's default branch through
the API, in a single GraphQL query, so the host needs no clone. It works out
every enrolled `cron:` line's latest due slot in UTC. For a dispatch it
must claim that slot and find its unsuffixed, whole-slot record absent.
With only part records, the clock can still dispatch. Each leg's slot
action checks its own part record. Workflow changes reach the next tick.

### What it remembers, and where

The clock keeps its memory in the repository it serves, not on its host. Before
it sends a slot it claims it, by creating a git ref:

```text
refs/github-cron-trigger-clock/<workflow file>/<cron line>/<YYYYMMDDTHHMMZ>
```

Creating a ref is atomic: when several clocks claim the same slot, exactly one
create succeeds, and only that clock may send. The clock also marks
baselined slots and slots with a whole-slot record, skipping the dispatch.
So:

- **Run it on as many hosts as you like.** One claim, one sender ("Replayed
  sends" says when a slot can still be sent again). While one host is asleep or
  down, another can deliver on time any slot the stopped host had not claimed
  (below).
- **A host keeps nothing.** One can join, leave or be rebuilt with nothing to
  copy, and which slots are marked can be read from the repository.
- **A failed send or ledger read prompts a release attempt.** A later tick
  can try again if the release removed the mark and the slot is still the
  newest due slot. An error response can leave the deletion's outcome
  unknown. A claim that GitHub applied before returning an error is
  recognized when the clock reads back the ref pointing at its own claim
  note. If a clock stops after claiming but before dispatching, GitHub's
  backstop may still deliver the slot.

These marks are not the ledger. The ledger records slots whose work finished,
and the slot action reads it; marks record slots a clock claimed, for every
enrolled workflow, reconcilers included, and only clocks read them. A tick keeps
each line's two newest marks and removes the rest.

### Replayed sends

A slot the clock sends can reach the workflow more than once.
`repository_dispatch` takes no idempotency key, so when the reply to a dispatch
is lost - a complete 502 or 504, a transport failure, a timeout - the clock
cannot tell whether GitHub accepted it, and it can send the slot again: most
such failures are retried. After the final error the clock attempts to
release its claim. If the mark is removed, a later tick can try the slot
again while it is the line's newest due slot and has no whole-slot record. If GitHub accepted an earlier request, each
further send it accepts can deliver the slot again.

The replay is kept deliberately, and a lost reply has two outcomes. If GitHub
never accepted the first request, the replay can still deliver the slot on time;
without it the slot waits for GitHub's `schedule`, which can be hours late or
never run. If GitHub did accept it, a replay it also accepts can be one more
delivery of the slot, the same kind of repeat a `schedule` delivery already
brings: the slot action skips a slot the ledger records done, and a reconciler
is harmless to run again. A replay can redo work when its completion record
is absent ("Failure behavior").

Several clocks serving one repository add one more case. A clock releases its
claim by deleting the mark by name, without checking that the mark is still its
own. If the delete applies, its reply is lost, and another clock claims the same
slot before the retry, the retry can delete that clock's claim, and a later tick
can send the slot again. A repository served by one clock whose ticks never
overlap does not meet this case.

### How it behaves

- **Baselines.** A line no clock has marked is baselined - its latest slot is
  marked without sending - because that slot may have run before anything could
  record it. A workflow that stops being enrolled has its marks removed, so
  enrolling it again baselines it again.
- **Sleep.** After a gap with no clock up, the first tick considers only each
  line's newest due slot, never a burst. Older slots no clock was up for are left to
  GitHub's backstop: late, if it runs them at all.
- **Dry run first.** Without `--send`, a tick reports its plan from the
  workflows and marks. It can update the local workflow cache, and leaves
  the remote state alone. A `would send` entry names a candidate before
  the live claim and whole-slot record checks.
- **What an idle tick costs.** Two small requests: the id of the default
  branch's `.github/workflows` tree, which changes only when a workflow file
  does, and the clock's marks. Workflow files are downloaded and parsed only
  when they change, and then only the changed ones; everything read before is
  reused from a cache under `$XDG_CACHE_HOME/github-cron-trigger` (or
  `~/.cache/github-cron-trigger`), keyed by content id. The cache is only a
  cache: deleting it costs one full read and changes nothing the clock decides.
- **Exit status.** A tick that could not read a workflow, the marks or the
  ledger, or could not send a slot, logs the problem and exits 1, so the
  scheduler running it can report it.

### Hosting it

Any host that can reach `api.github.com` will do, and more than one is better.
Use Python 3.12 or newer with support for creating a virtual environment with
pip. Check `python3 --version` and substitute the path to a supported
interpreter in the setup command if the default is older. For Python installed
from Ubuntu packages, install the matching venv package.
[`python3-venv`](https://packages.ubuntu.com/search?keywords=python3-venv)
matches Ubuntu's default Python. Have Git on PATH when installing. Use an
unused directory for the virtual environment. If
`$HOME/.venvs/github-cron-trigger` already exists, substitute an unused path in
every command, including the crontab entry.

```sh
python3 -m venv "$HOME/.venvs/github-cron-trigger"
```

Choose one install command for that environment. From a source checkout:

```sh
"$HOME/.venvs/github-cron-trigger/bin/python" -m pip install .
```

For a published release, see the
[latest release notes](https://github.com/curlewlabs-com/github-cron-trigger/releases/latest).
If the notes omit the install command, substitute the release tag for `<tag>`
below.

```sh
"$HOME/.venvs/github-cron-trigger/bin/python" -m pip install "github-cron-trigger @ git+https://github.com/curlewlabs-com/github-cron-trigger@<tag>"
```

Then run `tick` every few minutes, once per repository served. A crontab line:

```crontab
*/5 * * * * "$HOME/.venvs/github-cron-trigger/bin/github-cron-trigger" tick --repo owner/name --send >> "$HOME/github-cron-trigger.log" 2>&1
```

Make `gh` and yq available on the scheduler's PATH.

On macOS, a launchd agent with `StartInterval` 300 does the same. On Linux, a
systemd timer with `OnUnitActiveSec=5min` does.

Ticking every few minutes, rather than scheduling one entry per slot, is
deliberate. Slots are UTC instants, and a host scheduler's calendar entries are
local times, which shift against UTC at every daylight saving change.

### The clock's token

The clock calls the API through the `gh` CLI, so it uses whatever `gh` is
logged in as, or `GH_TOKEN` when that is set. A fine-grained personal access
token limited to the enrolled repositories needs:

- **Contents: Read and write.** Sending a `repository_dispatch` requires it,
  and so does creating and removing the clock's marks. Reading the workflow
  files, the marks and the ledger is the read half.
- **Metadata: Read**, which every fine-grained token carries.

## Missed slots

A dropped delivery leaves no run to go red. Completed work can also lack
a record if the write failed. `missed` compares each line's due slots
with the completion records so an operator can investigate gaps:

```sh
"$HOME/.venvs/github-cron-trigger/bin/github-cron-trigger" missed --repo owner/name
```

It checks each workflow that runs the slot action, on the lines it is enrolled
for and, when it chains through `workflow_run`, on each enrolled parent's line.

- A slot counts as due once `GRACE` (12 hours) has passed. The report
  can name a slot whose delivery is still queued or running. Before
  replaying, check the reported workflow and every parent that can trigger
  it for that cron line and slot. The report keeps the first route it found.
  When the workflow's direct schedule already matches, the report can omit
  the `delivered through` label even if parents also match. A child might
  have no run until its parent finishes. Confirm whether the work already
  completed despite an absent record.
- A line is checked only from its oldest record on, so slots from before it
  enrolled are not misses.
- A line with no record at all, one of whose slots fell due inside the window,
  is reported as not judged, and the run does not pass on it: no delivery of
  it has left a current record to check from. That can happen on a newly
  enrolled line, after failed or dropped deliveries, or after a record write
  failed. Once a line records, earlier gaps fall outside the check. A line
  with no slot due in the window, such as a yearly line
  between its slots, is not reported.
- A record of any part of the slot counts as delivered.
- The window reaches back `LOOKBACK` (7 days).

`missed.py`'s header says why each bound is where it is.

A workflow whose records, schedule or parent's line cannot be read is reported
as not judged, never as missing every slot, and the run does not pass on it.
The exit status combines both findings. Bit 1 means a judged line has a
due slot without a record. Bit 2 means the judgment is incomplete,
including unreadable input and lines with no record to start from.
Zero means neither finding. Run it daily from the clock's host or a scheduled
workflow and alert on a non-zero exit.

### Python library

`missed_slots` returns a `Report` with the missed slots, the workflows whose
ledgers were read, the lines judged, and the reasons anything could not be
judged. Use `GRACE` to apply the same due-slot cutoff in a separate ledger
check. For one cron line, `recorded_slots(schedule, record_names)` reads the
UTC instants named by the entries returned by `records`. Import `Report`,
`GRACE`, and `recorded_slots` from `github_cron_trigger` starting in v0.7.1.

## Failure behavior

The slot action fails on rejected input or unreadable required state. A
valid backstop delivery that starts the slot command after another cron
occurrence proceeds under the newer slot's ledger key. It can skip on
that record or run and record the newer slot.

- **The slot action cannot read the ledger or the workflow file, or a
  delivery's slot is missing or malformed.** The slot step fails and the work
  does not run. A later delivery that reaches the slot check still gets its
  turn.
- **A direct delivery's line is missing from its workflow or uses an
  unsupported schedule.** The slot action refuses that delivery. For a
  chain from a scheduled parent, it validates the parent's line.
- **A dispatched slot is more than ten minutes in the future, or older than the
  ledger keeps records.** It is refused.
- **The completion record could not be confirmed.** The record step fails.
  The write may have applied before the final error, or an earlier run
  may have recorded the slot. A later delivery checks the ledger again
  and can repeat the work if the record is missing.
- **Pruning old records fails.** A warning only, because the record itself
  already landed.

The record step prunes its workflow's records older than 60 days
(`RECORD_RETENTION` in `steps.py`), a window far longer than any delivery delay
it has to absorb.

## Accepted cron grammar

GitHub's own: minute, hour, day of month, month (1-12 or JAN-DEC) and day of
week (0-6 or SUN-SAT). Each field is a `*`, a value, a range `a-b`, or a comma
list of those, and any of them can be stepped with `/n`. A step on a single
value runs to the end of the field, so `20/15` is minutes 20, 35 and 50. A line
the parser accepts defines exact UTC instants. `cron_slots.py` documents
the unsupported forms:

- A line restricting day of month and day of week together, where neither is a
  bare `*`. Cron implementations disagree on how such a line fires, and GitHub
  does not say which way it goes.
- A line that can never fire, such as `0 0 30 2 *`.
- A `schedule:` entry that sets `timezone:`. Slots are UTC instants, and GitHub
  does not document when a zoned schedule fires across a daylight saving
  fall-back.
- Anything outside the grammar. That includes the `@daily`-style macros GitHub
  itself does not support; a day of week 7, which some crons read as Sunday but
  GitHub does not document; and a month or weekday name in lower or mixed case,
  where GitHub documents only upper case.

The clock leaves out a workflow that is not enrolled and has a refused line,
and reports an enrolled one that has one. The slot action fails a delivery of a
refused line, GitHub's own `schedule` run included.

GitHub does not run a schedule more often than its documented minimum
interval, and this tool deliberately does not hold a line to that floor. The
clock sends a line's newest due slot on each tick, so how often a reconciler on
an every-minute line runs is set by how often the clock ticks.

## Requirements

- **Runners** (the slot action): Linux or macOS, on x86_64 or arm64, with
  `python3` 3.12 or newer, the `gh` CLI, and
  [mikefarah's yq](https://github.com/mikefarah/yq) v4.53.4 or newer on PATH.
  The done action needs only `python3` and `gh`. Neither action needs a
  checkout. If the runner's default `python3` is older than 3.12, provision
  Python before running the action.
- **gh-transient, in every action.** The package classifies a failed `gh` call
  and re-issues it with
  [gh-transient](https://github.com/curlewlabs-com/gh-transient). Each action's
  first step is gh-transient's own action, pinned by commit, which the runner
  downloads with the rest of the job's actions. The launcher gets its source
  path from the setup step's output and loads that copy under isolated Python.
  The setup preserves the caller's `PYTHONPATH` for later steps.
- **Runners** (the check action): `python3` and yq as above, after a checkout
  of the repository whose workflows it reads. It needs no `gh` and no token.
- **yq, on a self-hosted runner.** Install it once, as you would any tool the
  runner uses: Homebrew's `yq` formula is mikefarah's, and the project's
  releases page has a binary for every platform. The apt package named `yq` on
  Debian and Ubuntu is a different program, and the slot action refuses it by
  name. `MINIMUM_VERSION` in `yq.py` says why the floor sits where it does.
- **The clock's hosts**: `python3`, `gh` and yq as above, Git for installation,
  a scheduler, and a token as described under "The clock's token". The Python
  install brings in gh-transient. Delivery marks live in GitHub refs.

## Versioning

Releases are tagged `vMAJOR.MINOR.PATCH`, and those tags never move. The
`vMAJOR` tag follows the newest release of that major version. Pin an action to
a full commit SHA, or to a fixed tag, for exact reproducibility.

These are the project's contract:

- the dispatch event type and payload keys;
- the ledger's ref layout;
- the actions' inputs and outputs;
- the command-line interface;
- the Python names the package root exports (its `__all__`), for a caller that
  reads the schedule, the ledger or the missed slots in-process. Import them
  from `github_cron_trigger` itself; the modules behind it are not the
  contract.

From 1.0.0 on, they stay compatible within a major version, so a clock and the
actions can be upgraded separately. Before 1.0.0, a minor release may change
them, and its release notes say how; pin a fixed tag if you need them to hold
still.

## Development

[CONTRIBUTING.md](CONTRIBUTING.md#running-the-checks) covers the development
environment, local checks and the live GitHub API check.

## License

Licensed under either of

- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE))
- MIT license ([LICENSE-MIT](LICENSE-MIT))

at your option. Releases published under the MIT license alone may also be used
under either license.

### Contribution

By submitting a contribution for inclusion in this project, you agree that it
is dual licensed as above, without any additional terms or conditions.

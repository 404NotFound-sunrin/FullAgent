# FullAgent

FullAgent is a local Claude + Codex collaboration orchestrator. The FullAgent
repository is only the control plane; generated products always live in a
separate Git repository.

0. Start and detect useful skill tags
1. Brainstorm the real objective
2. Create an isolated git worktree
3. Plan the implementation
4. Design project modules, boundaries, and directory ownership
5. Execute the plan
6. Run TDD-style tests and fixer loops
7. Request code and modularity review
8. Finish the branch, report, and optionally commit or PR

It treats Claude and Codex as separate collaborators working through the same
run directory and git worktree:

- FullAgent Skill Detector classifies the task
- Claude Brainstormer turns vague input into assumptions and direction
- Claude Planner writes `plan.md`
- Claude Architect writes `architecture.md` with the directory tree, module
  ownership, public APIs, dependency direction, composition root, and tests
- Codex Test Writer creates focused tests before implementation when possible
- Codex Implementer edits code in the worktree
- Claude Answerer resolves `QUESTION:` lines raised by Codex mid-stage
- Test Runner executes the configured test command
- Codex Fixer repairs failing tests until the retry limit is reached
- Claude Reviewer approves or blocks the diff
- FullAgent records state, messages, logs, autosave snapshots, diff, review, and a dashboard

Codex may pause with `QUESTION: ...` during test writing, implementation,
test fixing, review fixing, merge conflict resolution, or shard integration.
FullAgent sends the question to Claude Answerer, appends both sides to
`conversation.md`, and re-runs the same Codex stage with the decision. This
can repeat up to `max_question_rounds`; unresolved questions fail the run
instead of allowing an agent to guess. Later agents receive the accumulated
conversation so decisions remain consistent across the run.

FullAgent fails closed after every important stage. Product worktrees must be
writable, Implementer must produce meaningful source changes, at least one
discovered test suite must execute, and Reviewer approval must contain an exact
standalone `APPROVED` line. Empty implementations, missing tests, negative
review wording, and unresolved integration seams cannot become approved runs.

## Setup

Create the first FullAgent commit before running the workflow.

```bash
cp fullagent.example.json fullagent.json
git add README.md fullagent.py fullagent.example.json
git commit -m "Initial FullAgent scaffold"
```

Then edit `fullagent.json` so each command matches the CLIs you actually use.
The default example assumes `claude`, `codex`, `npm`, and `gh` are available.

Run a preflight before sleeping:

```bash
python3 fullagent.py --doctor
```

## Run

```bash
python3 fullagent.py "Build the requested product" --new-project my-product
```

Hackathon overnight mode:

```bash
cp templates/brief.md brief.md
cp templates/design.md design.md
python3 fullagent.py "Build the MVP from our plan" \
  --new-project hackathon-mvp \
  --brief ./brief.md \
  --design ./design.md \
  --overnight
```

Create artifacts and a worktree without running agents:

```bash
python3 fullagent.py "Build the MVP from our plan" --new-project hackathon-mvp \
  --brief ./brief.md --design ./design.md --dry-run
```

List recent runs:

```bash
python3 fullagent.py --list-runs
```

With optional commit and PR creation:

```bash
python3 fullagent.py "Add the requested feature" \
  --target-repo ../projects/existing-product --commit --pr
```

`--new-project NAME` creates or reuses `projects_dir/NAME` as an independent
Git repository. `--target-repo PATH` targets an existing product repository.
FullAgent rejects its own repository as a target. Product branches, commits,
worktrees, and PRs belong exclusively to the target repository; orchestration
logs remain under FullAgent's `runs/`.

```text
vibecodingArchitecture/
├── FullAgent/              # orchestrator source and run reports
├── projects/my-product/    # independent product Git repository
└── worktrees/my-product/   # temporary product worktrees
```

Each run writes artifacts under `runs/<run-id>/`:

- `task.md`
- `brainstorm.md`
- `plan.md`
- `architecture.md`
- `conversation.md` (created when agents need to consult each other)
- `test-plan.md`
- `state.json`
- `index.html`
- `messages/*.md`
- `snapshots/*.patch`
- stage logs
- `diff.patch`
- `review.md`
- `report.md`

Runs can end with `needs_input` when the task is a placeholder; fill out
`templates/brief.md` and re-run with `--brief`.

Open `runs/<run-id>/index.html` in a browser to see the collaboration timeline,
status, review output, and diff preview.
Open `runs/index.html` to browse all runs.

## Collaboration Model

FullAgent keeps agents loosely coupled. Each role gets a prompt file under
`prompts/`, and each command in `fullagent.json` decides how to invoke the
actual model or CLI.

```text
User
  -> FullAgent
      -> Skill Detector
      -> Claude Brainstormer
      -> Git Worktree
      -> Claude Planner
      -> Codex Test Writer
      -> Codex Implementer
      -> Test Runner
      -> Codex Fixer
      -> Claude Reviewer
      -> Codex Review Fixer
      -> Commit / PR
```

The durable run state lives in `state.json`, while human-readable messages live
in `messages/*.md`. This makes the workflow easy to inspect, replay, or wrap in
a UI later.

Each major stage also writes a patch and status file under `snapshots/`. Those
files are lightweight autosaves: they show what changed after worktree creation,
planning, test writing, implementation, fixer attempts, and green tests.

## Hackathon Overnight Flow

The intended use is:

1. Humans write the brief, product direction, acceptance criteria, and design notes.
2. FullAgent saves that context into `task.md`.
3. Claude turns it into assumptions, plan, and review gates.
4. Codex writes tests, implements, and fixes failures.
5. Claude reviews the final diff.
6. If review fails, Codex applies review feedback, tests again, and asks for review again.
7. In the morning, humans open `index.html`, check `report.md`, and decide whether to demo, commit, or PR.

`max_fix_attempts` controls test repair loops. `max_review_attempts` controls
review feedback loops. Keep both finite so an overnight run fails with a useful
report instead of spinning forever.

## Arena Mode (parallel candidates)

```bash
python3 fullagent.py "Build the feature" --new-project arena-demo --candidates 3
```

Arena mode runs the same task as N parallel candidate implementations, each in
its own git worktree with a different approach directive from `approach_hints`
(simplicity-first, robustness-first, test-structure-first by default). Every
candidate goes through the full pipeline — plan, tests, implementation, fix
loops, and review. When all candidates finish, Claude Judge compares their
diffs and gate results (`prompts/claude-judge.md`) and emits `WINNER: <id>`.
If the judge output is unparseable, FullAgent falls back to ranking by status
(`approved` > `review_rejected` > `tests_failed`) and fewest fix attempts.

The arena report lists every candidate and the winner's worktree and branch.
Merge the winning branch manually; `--commit`/`--pr` are ignored in arena mode.
Pass `--cleanup-losers` to delete losing worktrees and branches automatically.
Costs scale with N: three candidates means roughly three times the API usage.

## Shard Mode (divide and conquer)

```bash
python3 fullagent.py "Build the feature set" --new-project shard-demo --shards 3
```

Shard mode is the complement of arena mode: instead of N competing versions of
the same task, Claude Splitter divides the task into up to N independent
shards that must touch disjoint files (`prompts/claude-splitter.md`). Each
shard runs the full pipeline in its own worktree in parallel (with `--fast`,
since the shard spec is already precise). After every shard is test-green,
FullAgent commits each shard branch, merges them into a fresh integration
worktree, resolves conflicts with Codex Merge Fixer if needed, and runs Codex
Integrator to replace deliberate cross-shard stubs with real imports,
registrations, and shared contracts. It then re-runs the test suite on the
combined result and requests one final integration review. A shard whose
individual review was rejected is carried into this integrated gate; failed,
test-failed, or interrupted shards still stop the run. The result lands on a
`codex/<run-id>-integrated` branch.

Failure statuses: `shards_failed` (a shard failed tests, failed, or was interrupted),
`merge_failed` (conflicts could not be resolved). Shard worktrees are cleaned
up automatically after a successful integration.

`--fast` also works standalone: it skips the brainstormer stage when the task
is already a precise spec.

## Agent Q&A Loop

Codex Test Writer and Codex Implementer may ask instead of guessing. When a
stage prints lines matching `question_pattern` (default `QUESTION: ...`),
FullAgent writes them to `questions.md`, runs the `answerer` command (Claude
answers into `answers.md`), and re-runs the questioning stage with the answers
included. `max_question_rounds` caps the back-and-forth per stage. Leave
`commands.answerer` empty to disable the loop entirely.

`default_timeout_seconds` and `stage_timeouts` prevent stalled Claude, Codex, or
test commands from hanging indefinitely. Timed-out stages write logs and still
produce a report.

## Claude Team + Codex

Claude Code supports project subagents in `.claude/agents/`, and its experimental
agent teams can coordinate multiple Claude Code sessions through a shared task
list and direct teammate messages. This project includes hackathon roles for:

- `hackathon-product-lead`
- `hackathon-architect`
- `hackathon-test-lead`
- `codex-bridge`
- `hackathon-reviewer`

The intended split is:

- Claude team: product scope, architecture, test strategy, Codex handoff, review
- Codex: implementation, test writing, fixer loops, review feedback fixes
- FullAgent: worktree creation, stage execution, logs, snapshots, dashboard, report

Use [teams/hackathon-claude-codex.md](teams/hackathon-claude-codex.md) as the
Claude Code team launch prompt. `codex-bridge` is the Claude teammate that turns
team decisions into precise Codex instructions and checks Codex output afterward.

## Command Templates

Command values in `fullagent.json` can use these placeholders:

- `{repo}`
- `{worktree}`
- `{run_dir}`
- `{task_file}`
- `{brainstorm_file}`
- `{plan_file}`
- `{test_plan_file}`
- `{diff_file}`
- `{review_file}`
- `{report_file}`
- `{questions_file}`
- `{answers_file}`
- `{skill_detector_prompt}`
- `{brainstormer_prompt}`
- `{planner_prompt}`
- `{test_writer_prompt}`
- `{implementer_prompt}`
- `{answerer_prompt}`
- `{fixer_prompt}`
- `{reviewer_prompt}`
- `{review_fixer_prompt}`
- `{title}`
- `{quoted_title}`
- `{run_id}`
- `{branch}`
- `{attempt}` for the fixer stage

Commands run inside the generated worktree. Paths are shell-quoted where needed.

## Approval

Reviewer approval is controlled by `approval_pattern` in `fullagent.json`.
The default accepts either `APPROVED` or `승인`.

If the reviewer command exits successfully but does not emit an approval token,
the run finishes as `review_rejected` and still writes a report and dashboard.

## Notes

- The repository needs at least one commit before the first run because
  `git worktree` requires an existing `HEAD`.
- FullAgent does not commit unless `--commit` is passed.
- FullAgent does not create a PR unless `--pr` is passed.
- Generated run artifacts are ignored by git through `.gitignore`.

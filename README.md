# FullAgent

> Obsidian navigation: [FullAgent Knowledge Map](DOCUMENTATION.md)

FullAgent is a local Claude + Codex collaboration orchestrator. The FullAgent
repository is only the control plane; generated products always live in a
separate Git repository.

0. Start and detect useful skill tags
1. Brainstorm the real objective
2. Create an isolated git worktree
3. Plan the implementation
4. Design project modules, boundaries, and directory ownership
5. Inject Codex quality context into the product `AGENTS.md`
6. Execute the plan
7. Run TDD-style tests and bounded root-cause fixer loops
8. Run lint, typecheck, production-build, and static safety gates
9. Enter a closed acceptance loop: refresh browser evidence, run independent
   Codex review, request Claude's decision, repair every blocking source, and
   re-run all affected gates against the new revision
10. Finish the branch with explicit blockers or approval, then optionally commit or PR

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
- FullAgent writes a managed Codex quality block into product `AGENTS.md`
- Test Runner executes the configured test command
- Codex Fixer repairs failing tests until the retry limit is reached
- Codex Independent Reviewer audits the final diff without editing it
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
Transient CLI/network/time-out failures are retried with bounded backoff. A
normal product, test, or review failure is never disguised as infrastructure
and is sent through the appropriate repair loop instead.

See [ARCHITECTURE.md](ARCHITECTURE.md) for state transitions and evidence
ownership, and [OPERATIONS.md](OPERATIONS.md) for preflight, failure diagnosis,
and overnight-run recovery.

## Setup

Create the first FullAgent commit before running the workflow.

```bash
cp fullagent.example.json fullagent.json
git add README.md fullagent.py fullagent.example.json
git commit -m "Initial FullAgent scaffold"
```

Then edit `fullagent.json` so each command matches the CLIs you actually use.
The default example assumes `claude`, `codex`, `npm`, and `gh` are available.
The bundled quality profile uses Claude Sonnet at medium effort for product
reasoning and Codex `gpt-5.4` at high reasoning effort for implementation,
repair, visual verification, and review. Override these per run when latency
or cost matters more than the default completion quality.

Default models live in `fullagent.json`:

```json
"models": {
  "claude": {"name": "sonnet", "effort": "medium"},
  "codex": {"name": "gpt-5.4", "effort": "high"}
}
```

The PM dashboard's **새 작업** screen lets you select both model names and
effort levels per run. The selection is passed as a run-only override and does
not rewrite `fullagent.json`. Arena candidates and shard workers inherit the
same selection. CLI runs can use `--claude-model`, `--claude-effort`,
`--codex-model`, and `--codex-effort` directly.

Run a preflight before sleeping:

```bash
python3 fullagent.py --doctor
```

## Codex Quality Layer

FullAgent maps the high-quality Codex habits into the repeatable pipeline
instead of relying on an interactive chat staying on track:

- `/goal` equivalent: every run pins `task.md`, `plan.md`, `architecture.md`,
  `test-plan.md`, and `conversation.md`, then writes those paths into the
  product worktree's `AGENTS.md`.
- `/plan` equivalent: Claude Planner and Claude Architect produce the plan and
  module map before Codex edits files. Codex also receives a
  `CODEX_QUALITY_PROFILE` prompt that tells it to inspect, plan, implement,
  and verify.
- Product quality skill: `skills/fullagent-product-quality/` is bundled with
  FullAgent and injected into test writing, implementation, fixing, and visual
  audit stages. It routes agents to focused frontend/motion/accessibility,
  backend/security/performance, and release-gate references.
- Claude stages use the same skills: the architect prompt invokes
  `taste-skill`/`frontend-design` (when installed) to write a binding design
  direction into `architecture.md`, and the reviewer prompt uses them to
  judge UI against real design taste — generic "AI default" UI is a blocking
  review finding, not a nit.
- Search: Codex is told to prefer WarpGrep / `@morphllm/morphmcp` when
  available, and to fall back to `rg` / `rg --files`.
- Visual input: when `--design` points at an image file, FullAgent records the
  image in `task.md` and passes it to Codex stages with `codex exec --image`
  through the `{codex_image_args}` command placeholder.
- Release verification: `scripts/run_quality_gates.py` automatically executes
  configured lint, typecheck/check, production build, Python compile, and
  unresolved-merge-marker checks after tests.
- Visual verification: frontend diffs require a configured Codex visual
  auditor. It must start and exercise the app in a real browser and end with
  `VISUAL_APPROVED`; blocked or failed browser evidence prevents approval.
- Review consensus: the read-only Codex review must end with
  `CODEX_REVIEW_CLEAR`, then Claude independently decides whether the complete
  evidence supports `APPROVED`. FullAgent requires both tokens.

Relevant config:

```json
"codex_quality": {
  "enabled": true,
  "write_agents_md": true,
  "use_image_inputs": true,
  "agent_skills": ["fullagent-product-quality", "frontend-design", "taste-skill", "stop-slop"],
  "optional_search_mcp": ["WarpGrep", "@morphllm/morphmcp"],
  "frontend_visual_checks": true,
  "independent_review": true
}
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
- generated or updated product `AGENTS.md` inside the run worktree
- `conversation.md` (created when agents need to consult each other)
- `test-plan.md`
- `visual_report.md` and `visual_screenshots/`
- `codex-review.md`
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
      -> Codex AGENTS.md Context
      -> Codex Test Writer
      -> Codex Implementer
      -> [Test Runner <-> Codex Fixer]
      -> [Static Gates <-> Codex Fixer]
      -> Acceptance Revision
           -> Visual Verifier
           -> Codex Independent Reviewer
           -> Claude Reviewer
           -> Codex Review Fixer
           -> tests + static gates + fresh Acceptance Revision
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
6. If any visual, independent-review, or Claude-review gate fails, Codex receives
   all three reports, repairs the latest revision, and FullAgent refreshes tests,
   static gates, browser evidence, and both reviews.
7. In the morning, humans open `index.html`, check `report.md`, and decide whether to demo, commit, or PR.

`max_fix_attempts` controls deterministic repair loops. `max_review_attempts`
controls complete acceptance-loop revisions. `max_stage_retries` is only for
transient command infrastructure failures such as timeouts, rate limits, and
HTTP 502/503/504 responses. Keep all finite so an overnight run ends with a
useful blocker report instead of spinning forever.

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
test commands from hanging indefinitely. Timed-out and recognized transient
stages are retried up to `max_stage_retries`; every attempt remains in the
stage log. Exhausted retries produce an explicit pipeline error in `state.json`
and `report.md`.

## Visual Verification

Text-only review cannot reliably detect rendered-state bugs such as a CSS rule
that leaves a loading skeleton stuck on screen while the DOM and API are
otherwise correct. FullAgent therefore treats browser evidence as revision
specific, not as a one-time implementation artifact.

For every acceptance-loop revision, the default command runs a Codex Visual
Auditor after tests and deterministic quality gates whenever the diff touches
frontend files (`.html`, `.css`,
`.js`/`.jsx`/`.ts`/`.tsx`, `.vue`, `.svelte`). The auditor starts the product,
uses the available browser capability, checks desktop/mobile journeys,
interaction states, accessibility, console/network failures, and motion, then
writes `visual_report.md`. Missing browser evidence is fail-closed: Claude
Reviewer cannot approve the run unless the report contains a standalone
`VISUAL_APPROVED` line. If a repair changes the frontend, the previous result
is discarded and desktop/mobile evidence is regenerated before review.

`scripts/visual_verify_example.py` remains available for teams that prefer a
deterministic project-specific Playwright command instead of the Codex browser
auditor.

If a `frontend-design`, `taste-skill`, animation-polish, or Figma MCP skill
is installed in your local Claude Code environment, the architect,
implementer, and reviewer prompts already tell agents to use it for UI work
and to match a `--design` reference file when one is provided — FullAgent
does not hard-code those integrations, it just leaves the door open for
whatever skills/tools your `claude` CLI has available.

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
- `{architecture_file}`
- `{test_plan_file}`
- `{diff_file}`
- `{review_file}`
- `{visual_report_file}`
- `{visual_screenshots_dir}`
- `{revision_fingerprint}` (SHA-256 of the exact uncommitted diff under visual review)
- `{codex_review_file}`
- `{tester_log_file}`
- `{quality_gate_log_file}`
- `{product_quality_skill}`
- `{frontend_quality_reference}`
- `{backend_quality_reference}`
- `{release_gates_reference}`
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
- `{claude_model}` / `{claude_effort}`
- `{codex_model}` / `{codex_effort}`
- `{attempt}` for the fixer stage

Commands run inside the generated worktree. Paths are shell-quoted where needed.

## Approval

Reviewer approval is controlled by `approval_pattern` in `fullagent.json`.
The default accepts only an exact standalone `APPROVED` line.

Approval also requires current-revision visual evidence when applicable and a
current-revision `CODEX_REVIEW_CLEAR`. If any condition is missing, the repair
loop continues until its bound; the final report names each unresolved gate.

## Notes

- The repository needs at least one commit before the first run because
  `git worktree` requires an existing `HEAD`.
- FullAgent does not commit unless `--commit` is passed.
- FullAgent does not create a PR unless `--pr` is passed.
- Generated run artifacts are ignored by git through `.gitignore`.

## Related Notes

- [Knowledge map](DOCUMENTATION.md)
- [Architecture](ARCHITECTURE.md)
- [Operations](OPERATIONS.md)
- [Hackathon team workflow](teams/hackathon-claude-codex.md)

# FullAgent Operations Guide

## Before An Overnight Run

1. Run `python3 fullagent.py --doctor` and resolve missing CLIs or commands.
2. Fill `templates/brief.md` and `templates/design.md` with observable acceptance
   criteria, failure states, and a demo path.
3. Confirm the product repository has a valid `HEAD` and a clean enough base to
   distinguish the requested change.
4. Use the default quality profile (Claude medium, Codex high) unless the run is
   deliberately exploratory.
5. Confirm stage timeouts cover dependency installation and production builds.

## Recommended Command

```bash
python3 fullagent.py "Build the described vertical slice" \
  --new-project product-name \
  --brief ./brief.md \
  --design ./design.md \
  --overnight
```

Run `--dry-run` first when validating a new target layout. Use `--fast` only
when the supplied task already contains decisions a brainstorm would normally
make.

## Reading A Failed Run

Start with `report.md` → **Completion Result**. Then inspect `state.json`:

- `failure_summary`: command/configuration/infrastructure exception;
- `test_failure_kind`, `tester.log`: missing or failing tests;
- `quality_gate.log`: lint, typecheck, build, compile, or safety failure;
- `visual_gate_passed`, `visual_report.md`: runtime or browser defect;
- `codex_review_clear`, `codex-review.md`: independent blocking finding;
- `review.md`: final product decision and required change;
- `messages/`: chronological stage and retry history;
- `snapshots/`: recoverable worktree deltas after major stages.

Do not infer success from generated file count. The status is `approved` only
when the latest revision satisfies every applicable gate.
For visual evidence, confirm the report fingerprint matches the value supplied
by the current acceptance revision; FullAgent rejects stale fingerprints.

## Retry And Repair Policy

- `max_stage_retries`: transient process/network failures only.
- `max_fix_attempts`: test and deterministic-quality root-cause repair.
- `max_review_attempts`: full acceptance revisions, including fresh browser and
  independent-review evidence.
- `max_question_rounds`: explicit Claude decisions for blocking ambiguity.

Increasing a bound is useful only when each attempt makes progress. Repeated
identical findings usually mean the fixer lacks context, the acceptance
criterion is contradictory, or the environment cannot run the product.

## Capacity Error Policy

Provider saturation (capacity, overloaded, quota, 429/529) is classified
separately from generic transient failures and is never treated as a quality
failure:

1. First capacity error: one short same-model retry
   (`fallback.capacity_first_retry_delay_seconds`, default 30s).
2. Second consecutive capacity error: stop retrying that executor and switch
   CLI vendors (codex stages re-run through `claude --print`, claude stages
   through `codex exec`) with the same rendered prompt.
3. If the fallback executor also fails on capacity, the run ends with status
   `infra_interrupted` — worktree and artifacts preserved for resume — instead
   of `failed`.
4. Total capacity retry waiting is capped by
   `fallback.capacity_retry_budget_seconds` (default 300s). Waiting longer than
   five minutes is a queueing strategy, not a recovery strategy.

Every stage refreshes `HANDOFF.md` in the run directory (branch, worktree,
last command, failing-test tail, `git status`), so a replacement executor
resumes from the checkpoint plus `git diff` — not from the full conversation.

## Quality Gate Ladder

Each gate must pass before the next runs; a red gate stops the ladder there:

```
static checks → unit tests → integration tests → production build
  → browser verification (visual_verifier) → responsive/visual review
    → final approval (reviewer)
```

Final approval requires all of: zero type/lint errors, all tests passing, a
successful production build, browser-verified core user journeys, external-API
failure states exercised, desktop and mobile visual review, and zero unexpected
console errors. A success verdict without this evidence is a reporting bug.

## Operational Targets

`state.json` records `stage_metrics` per stage (duration, attempts, transient
retries, capacity errors, fallback use). Compare against these targets:

- Detect capacity error → executor switch: within 5 minutes.
- Consecutive same-error retries: at most 2 per executor.
- Handoff to resume: within 10 minutes using `HANDOFF.md` + `git diff`.
- Failing tests triaged by cause (code defect / bad test assumption /
  external dependency / test environment): 100%.
- Core browser journeys skipped in verification: 0.
- Final success verdicts without verification evidence: 0.

## Common Failure Playbook

### `implementation_missing`

Read `implementer.log` and the latest snapshot. Verify the task names actual
product behavior and that the target worktree is writable.

### `tests_missing` or `tests_failed`

Use `tester.log` to confirm discovery and command selection. Add a repository
native test command rather than weakening the fail-closed rule.

### `quality_failed`

Run the exact discovered command locally. Fix source/configuration; do not
remove lint, typecheck, build, or merge-marker checks to obtain green status.
The gate also fails closed for malformed `package.json` files, unavailable
lockfile-selected package runners, committed environment credential files, and
private-key material. Keep shareable defaults in `.env.example`; inject real
credentials through the deployment environment. Repository symlinks are never
followed during source safety scans.

### `review_rejected`

The Completion Result lists which acceptance sources remain blocked. Inspect
all of `visual_report.md`, `codex-review.md`, and `review.md`; Review Fixer is
also given all three. A frontend repair triggers a fresh visual audit on the
next revision.

### `infra_interrupted`

Both executors hit provider capacity within the retry budget. Nothing about
the product is wrong: the worktree, snapshots, and `HANDOFF.md` are the resume
point. Re-run the stage command from `HANDOFF.md` once a provider recovers.

### `failed`

Read `failure_summary` and the final stage log. Recognized transient failures
have already consumed bounded retries, so verify credentials, quotas, network,
CLI versions, and timeout sizing before rerunning.

## Morning Handoff

For approved runs, inspect `diff.patch`, replay the demo path, and then use
`--commit` or manually commit. For rejected runs, preserve the worktree and
snapshots; they are the recovery point, not disposable logs.

## Related Notes

- [Knowledge map](DOCUMENTATION.md)
- [Architecture](ARCHITECTURE.md)
- [README](README.md)
- [Brief template](templates/brief.md)
- [Release gates](skills/fullagent-product-quality/references/release-gates.md)

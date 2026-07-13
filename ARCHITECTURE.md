# FullAgent Architecture

FullAgent is a fail-closed local control plane around an isolated product Git
repository. Generated products never live in the FullAgent repository, and a
run never grants approval from agent prose alone: approval is a conjunction of
revision-specific evidence.

## Design Goals

1. Complete a coherent vertical slice, not merely generate source files.
2. Preserve work after every stage in an inspectable worktree and run directory.
3. Distinguish transient infrastructure failure from product-quality failure.
4. Repair the latest revision using every blocking signal available.
5. Make the terminal state explain what passed, what failed, and where evidence lives.

## Control Plane And Product Plane

- Control plane: `fullagent.py`, prompts, skills, configuration, `runs/<id>/`,
  messages, snapshots, state, logs, dashboards, and reports.
- Product plane: an independent repository plus one isolated worktree per run,
  candidate, or shard.
- The managed FullAgent block in product `AGENTS.md` carries the task and
  quality contract while agents work. It is stripped before commit.

No product branch, commit, dependency, or generated asset is owned by the
control repository.

## State Machine

```text
created
  -> discovery -> worktree -> plan -> architecture -> tests -> implementation
  -> deterministic tests/fixes -> static quality/fixes
  -> acceptance revision 1
       -> visual evidence
       -> independent Codex review
       -> Claude decision
       -> [approved | review repair]
  -> review repair -> deterministic tests -> static quality
  -> acceptance revision N (fresh visual and review evidence)
  -> [approved | explicit terminal blocker]
```

Every state update is persisted in `state.json`. Agent and orchestrator events
are separately written under `messages/`; source progress is captured as patch
and status snapshots.

## Failure Domains

### Infrastructure failures

Timeouts, termination signals, rate limits, connection resets, and HTTP
502/503/504-class failures are retried up to `max_stage_retries` with bounded
backoff. Each attempt is appended to the same stage log. Because an agent may
have edited the worktree before a transport failure, prompts require it to
inspect existing work and continue idempotently.

### Deterministic failures

Test and static-quality failures go to the Codex Fixer with current logs. They
are bounded by `max_fix_attempts`; missing tests fail closed rather than being
treated as green.

### Acceptance failures

The acceptance loop combines three sources: browser evidence, independent
Codex review, and Claude review. Codex Review Fixer receives all of them plus
test and static-quality logs. After any edit, FullAgent reruns deterministic
gates and regenerates all revision-specific acceptance evidence. A stale visual
failure or stale approval can never decide a newer revision.

## Approval Invariant

A run is approved only when all applicable conditions are true for the latest
revision:

- meaningful implementation exists;
- discovered tests passed;
- lint, typecheck, build, compile, and safety checks passed when applicable;
- package manifests are parseable, their selected runners are available, and
  no credential configuration or private-key material is present;
- frontend changes have valid desktop and mobile browser screenshots and an
  exact `VISUAL_APPROVED` line;
- independent review ends with exact `CODEX_REVIEW_CLEAR`;
- Claude review ends with exact `APPROVED`.

No conditional, quoted, or ambiguous token grants approval.
Visual reports must also contain the SHA-256 fingerprint FullAgent calculated
for the exact uncommitted diff. A matching HEAD alone is insufficient because
several repair revisions can share one commit.
FullAgent recomputes the fingerprint after browser capture; if the auditor or
another process changed the worktree during capture, that evidence is invalid.

## Artifacts And Ownership

| Artifact | Producer | Consumer |
|---|---|---|
| `task.md` | FullAgent | every planning and execution role |
| `plan.md` | Claude Planner | Architect, Codex roles, reviewers |
| `architecture.md` | Claude Architect | implementation, sharding, integration, review |
| `test-plan.md` | Codex Test Writer | implementer and reviewers |
| `tester.log` / `quality_gate.log` | deterministic runners | fixers and reviewers |
| `visual_report.md` / screenshots | Codex Visual Auditor | both reviewers and Review Fixer |
| `codex-review.md` | independent Codex reviewer | Claude Reviewer and Review Fixer |
| `review.md` | Claude Reviewer | Review Fixer and approval gate |
| `state.json` / `report.md` | FullAgent | dashboard and operator |

## Extension Rules

- Add deterministic checks to `scripts/run_quality_gates.py`, not agent prompts.
- Add subjective or journey-based checks to the visual/review contracts.
- New repair signals must be supplied to the fixer and refreshed after edits.
- New terminal states must have actionable `completion_blockers` output.
- Keep commands configurable through placeholders and validate new numeric or
  Boolean settings before a run starts.

## Related Notes

- [Knowledge map](DOCUMENTATION.md)
- [README](README.md)
- [Operations](OPERATIONS.md)
- [Codex quality profile](prompts/codex-quality.md)
- [Release gates](skills/fullagent-product-quality/references/release-gates.md)

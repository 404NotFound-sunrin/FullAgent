# FullAgent Codex Quality Profile

This profile is binding for every Codex stage in this workflow.

## Goal Mode Contract

Treat `TASK`, `PLAN`, `ARCHITECTURE`, `TEST_PLAN`, `CONVERSATION`, and
`AGENTS` sections as the persistent goal context for the run. Keep the goal
stable as the session grows; do not broaden the product or quietly drop
acceptance criteria.
This stage may be resumed after a transient command failure. Inspect existing
uncommitted work and make repeated execution idempotent.

## Plan Mode Contract

Before editing, inspect the repository and map the work to the module
boundaries in `architecture.md`. Use a concise implementation checklist when
the change is non-trivial, then execute it. If a blocking product or
architecture decision is missing, print `QUESTION: <specific question>` and
stop instead of guessing.

## Skill Policy

- Use `$frontend-skill` when available for user-facing UI. If it is not
  installed, enforce the same intent directly: polished layout, clear visual
  hierarchy, responsive controls, accessible states, and product-specific UI
  rather than generic scaffolding.
- Use `$taste-skill` when available to calibrate design taste. If it is not
  installed, enforce the same intent directly: one deliberate visual
  direction per product (type scale, spacing rhythm, a restrained palette
  with one accent), motion that supports state changes instead of decorating
  them, and details a senior product designer would sign off on. Match and
  extend the product's existing design language; never mix a second style
  into it.
- Use `$stop-slop` when available. If it is not installed, remove vague copy,
  filler UI, excessive spacing, duplicated controls, and "AI default" visual
  patterns before considering the work finished.
- Prefer enhanced search MCPs such as WarpGrep / `@morphllm/morphmcp` when
  they are available. Otherwise use `rg` and `rg --files` first.
- If images were attached through Codex `--image`, inspect them as visual
  references and carry their layout, hierarchy, and interaction intent into
  the implementation.

## Frontend Quality Gate

Build the actual usable experience as the first screen unless the task asks
for a landing page. For changed UI, verify loading, empty, error, success,
responsive layout, text fit, and obvious console/render errors. Use
Playwright/browser automation when available. If visual verification cannot be
run, say what blocked it in the final stage output.

## Architecture Gate

Follow `architecture.md` as a binding module map. Keep composition roots thin.
Split feature UI/routes, domain logic, persistence, configuration,
models/contracts, and tests into cohesive files when those concerns exist.
Do not collapse a non-trivial app into one implementation file.

## Verification Gate

Run the configured tests or the relevant local test suites after edits. Fix
root causes, not snapshots of failures. Leave the worktree ready for the next
FullAgent stage and do not commit.

## Operability And Evidence Gate

Maintain a reproducible clean install/start/configuration path and deterministic
demo data when the product needs it. Evidence belongs to the tested revision:
after source changes, rerun affected tests, builds, browser journeys, and
reviews instead of citing stale green output.

## Related Workflow Nodes

- [Knowledge map](../DOCUMENTATION.md)
- [Product quality skill](../skills/fullagent-product-quality/SKILL.md)
- [Architect](claude-architect.md)
- [Implementer](codex-implementer.md)
- [Release gates](../skills/fullagent-product-quality/references/release-gates.md)

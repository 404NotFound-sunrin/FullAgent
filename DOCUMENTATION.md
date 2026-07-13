# FullAgent Knowledge Map

This note is the Obsidian map of content for FullAgent. Follow the links by
workflow rather than reading every note linearly.

## Product And Operations

- [README](README.md): setup, commands, modes, and user-facing overview
- [Architecture](ARCHITECTURE.md): control plane, state machine, failure domains, and approval invariant
- [Operations](OPERATIONS.md): preflight, failure diagnosis, retry policy, and morning handoff
- [Product quality skill](skills/fullagent-product-quality/SKILL.md): shared quality contract used by Codex roles

## Input Notes

- [Brief template](templates/brief.md) defines scope, acceptance criteria, runtime contract, and stop conditions.
- [Design template](templates/design.md) defines screens, states, interaction, accessibility, and visual checks.
- [Claude + Codex team workflow](teams/hackathon-claude-codex.md) turns both inputs into a FullAgent run.

## Agent Flow

1. [Skill Detector](prompts/skill-detector.md) identifies domains and risks.
2. [Brainstormer](prompts/claude-brainstormer.md) resolves intent and assumptions.
3. [Planner](prompts/claude-planner.md) creates the acceptance-linked implementation plan.
4. [Architect](prompts/claude-architect.md) defines module ownership and runtime boundaries.
5. [Test Writer](prompts/codex-test-writer.md) creates executable acceptance evidence.
6. [Implementer](prompts/codex-implementer.md) builds the vertical slice.
7. [Fixer](prompts/codex-fixer.md) repairs deterministic failures.
8. [Visual Auditor](prompts/codex-visual-auditor.md) captures revision-bound browser evidence.
9. [Independent Reviewer](prompts/codex-independent-reviewer.md) finds product blockers.
10. [Claude Reviewer](prompts/claude-reviewer.md) makes the final acceptance decision.
11. [Review Fixer](prompts/codex-review-fixer.md) repairs all acceptance findings before fresh evidence is generated.

Shared role contracts: [Codex quality profile](prompts/codex-quality.md) and
[Claude Answerer](prompts/claude-answerer.md).

## Parallel Modes

- Arena: [Claude Judge](prompts/claude-judge.md) compares complete candidate runs.
- Shards: [Claude Splitter](prompts/claude-splitter.md) → [Merge Fixer](prompts/codex-merge-fixer.md) → [Integrator](prompts/codex-integrator.md).
- [Shard integration design record](codex-task-shard-integration.md) preserves the original failure evidence and implementation decisions.

## Quality References

- [Frontend, motion, and accessibility](skills/fullagent-product-quality/references/frontend.md)
- [Backend, data, security, and performance](skills/fullagent-product-quality/references/backend.md)
- [Release gates](skills/fullagent-product-quality/references/release-gates.md)

## Relationship View

```mermaid
flowchart LR
  Inputs["Brief + Design"] --> Discovery["Skill Detection + Brainstorm"]
  Discovery --> Plan["Plan + Architecture"]
  Plan --> Build["Tests + Implementation"]
  Build --> Gates["Tests + Static Gates"]
  Gates --> Accept["Visual + Independent + Claude Review"]
  Accept -->|blocking findings| Repair["Review Fixer"]
  Repair --> Gates
  Accept -->|all clear| Done["Approved Run"]
  Operations["Operations Guide"] --> Gates
  Quality["Product Quality Skill"] --> Build
  Quality --> Accept
```

## Related Notes

- [README](README.md)
- [Architecture](ARCHITECTURE.md)
- [Operations](OPERATIONS.md)

# Hackathon Brief

## Product Goal

What should the demo prove by morning?

## Target User

Who is the demo for?

## Must-Have Flow

1. User does ...
2. App responds with ...
3. Demo succeeds when ...

## Acceptance Criteria

| Criterion | User-visible proof | Automated proof | Blocking failure |
|---|---|---|---|
| Core flow works end to end | | | |
| Main failure state is handled | | | |
| Demo data or seed state exists | | | |
| No obvious secrets or unrelated changes | diff review | safety gate | secret or unrelated scope |

## Runtime Contract

- Clean install command:
- Start command and expected URL:
- Required environment variables (never paste secrets):
- Seed/demo-data command:
- Health/readiness check:
- External dependencies and expected failure behavior:

## Architecture Constraints

- Product capabilities that should become separate modules:
- Required public APIs or contracts between modules:
- Technology or directory conventions to preserve:
- Data ownership and persistence boundaries:

## Non-Goals

- Things we explicitly will not build tonight

## Demo Script

Short script for the person presenting.

## Stop Conditions

- Conditions that must block approval rather than be deferred:

## Related Notes

- [Knowledge map](../DOCUMENTATION.md)
- [Design template](design.md)
- [Planner contract](../prompts/claude-planner.md)
- [Release gates](../skills/fullagent-product-quality/references/release-gates.md)

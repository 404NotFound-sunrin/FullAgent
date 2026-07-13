---
name: fullagent-product-quality
description: Build and audit production-grade full-stack products in FullAgent runs. Use for greenfield apps, substantial features, frontend or motion work, APIs, persistence, authentication, and final release-quality verification where design, accessibility, backend correctness, security, performance, and maintainability must all be considered.
---

# FullAgent Product Quality

Treat the task, plan, architecture, design references, and prior agent decisions as one binding product contract.

## Workflow

1. Inspect the repository, existing design language, and available scripts before editing.
2. Convert acceptance criteria into observable user journeys and failure cases.
3. Follow `architecture.md`; keep domain logic, transport, persistence, UI, and composition separated when the product is non-trivial.
4. Build complete vertical slices. A backend capability is incomplete when the required UI cannot reach it; a UI is incomplete when it is powered by placeholders instead of the required behavior.
5. Verify with the strongest available evidence: tests, lint, typecheck, production build, browser interaction, screenshots, console/network inspection, and focused security checks.
6. Report uncertainty explicitly. Emit `QUESTION: <decision>` when a missing decision would materially alter the product.
7. Treat evidence as revision-specific. After a fix, rerun every affected gate;
   never carry a screenshot, review token, or green claim forward implicitly.
8. Leave an operable product: clean setup, startup, configuration, seed/demo
   state, and the primary journey must be reproducible from repository docs.

## Domain Routing

- For UI, responsive layout, design references, accessibility, or animation, read [references/frontend.md](references/frontend.md).
- For APIs, data, authentication, jobs, or integrations, read [references/backend.md](references/backend.md).
- For final verification and release decisions, read [references/release-gates.md](references/release-gates.md).

## Completion Rule

Do not declare completion from code inspection alone. Demonstrate the changed user journey and run the repository's relevant automated gates. Never hide a skipped or unavailable gate.
Completion requires traceability from each acceptance criterion to source and
evidence. A partial layer, stale report, or undocumented startup path is not a
completed deliverable.

## Related Notes

- [Knowledge map](../../DOCUMENTATION.md)
- [Architecture](../../ARCHITECTURE.md)
- [Frontend quality](references/frontend.md)
- [Backend quality](references/backend.md)
- [Release gates](references/release-gates.md)
- [Codex quality profile](../../prompts/codex-quality.md)

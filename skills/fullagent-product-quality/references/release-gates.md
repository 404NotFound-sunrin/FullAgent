# Release Gates

A product is releasable only when every applicable gate has evidence.

1. Scope: acceptance criteria map to implemented user journeys.
2. Architecture: ownership and dependency direction match `architecture.md`.
3. Correctness: automated tests pass and cover important failures and integration boundaries.
4. Static quality: configured lint and type checks pass.
5. Build: the production build or packaging step succeeds.
6. UX: changed journeys are exercised in a browser at desktop and mobile sizes.
7. Visual quality: no overlap, clipping, broken assets, blank screens, accidental scroll, or inconsistent states.
8. Accessibility: keyboard, focus, labels, reduced motion, and status feedback are usable.
9. Backend: validation, authorization, persistence, errors, and concurrency are appropriate to risk.
10. Security and performance: no obvious secret, injection, unbounded-work, or unsafe-default regression.

Mark a gate `NOT_APPLICABLE` only with a concrete reason. Mark an unavailable gate `BLOCKED`, never passed.

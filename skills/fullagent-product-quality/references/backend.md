# Backend, Data, Security, And Performance

## Contracts And Data

- Validate at the system boundary and return stable, documented error shapes.
- Preserve transactional invariants and concurrency behavior. Test duplicate requests, stale revisions, missing records, malformed input, and partial dependency failure.
- Keep schema migrations reversible where the stack supports it. Never silently discard existing data.
- Make retries idempotent for commands that may be delivered more than once.

## Security

- Enforce authentication and authorization server-side. Do not trust UI visibility as access control.
- Prevent injection with framework-native parameterization and escaping. Avoid logging secrets, tokens, credentials, or sensitive user data.
- Use secure cookie and CSRF protections appropriate to the deployment model. Constrain uploads, redirects, outbound URLs, and filesystem paths.
- Keep development shortcuts and permissive defaults out of production paths.

## Performance And Operations

- Avoid unbounded queries, N+1 access, blocking work in request paths, and loading entire large datasets into memory.
- Add timeouts and bounded retries around network dependencies. Surface actionable failures and preserve useful logs without leaking secrets.
- Test public contracts and module boundaries, not only implementation details.
- Provide a deterministic local startup path, health/readiness signal where
  appropriate, documented configuration keys, and seed or fixture data for the
  primary demo journey.
- Design retryable mutations to be idempotent and test interrupted/partial work;
  orchestration or transport retries must not duplicate user-visible effects.

## Related Notes

- [Product quality skill](../SKILL.md)
- [Architect contract](../../../prompts/claude-architect.md)
- [Test writer contract](../../../prompts/codex-test-writer.md)
- [Release gates](release-gates.md)

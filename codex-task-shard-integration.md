# Historical Design Record: Shard Integration Hardening

> Status: implemented. This record preserves the evidence and original
> acceptance criteria. The current system additionally applies bounded
> transient stage retries and a closed acceptance loop documented in
> [ARCHITECTURE.md](ARCHITECTURE.md); those later system-wide guarantees
> supersede the original “one pass” implementation constraint below.

## Context

`fullagent.py`'s `run_shards()` (currently starts at line 1015) splits a task
into parallel shards, runs each through the full pipeline in its own
worktree, then merges and does one integration test+review pass. This is
already implemented and mostly works — verified today on a real run
(`20260709-095853-shards-user-request-fastapi...`, a FastAPI blog split into
3 shards). Two gaps were found by running it for real, not by inspection.
Both are documented below with the actual evidence from that run.

## Gap 1 — a `review_rejected` shard kills the whole run before integration ever runs

**Current code** (`run_shards`, right after all shard children finish):

```python
failed = [r for r in results if r["status"] != "approved"]
if failed:
    report_shards(ctx, repo, results, None, "shards_failed", base_sha)
    return 1
```

This treats `review_rejected` identically to `failed`/`tests_failed`/
`interrupted`. But a `review_rejected` shard still has fully implemented,
test-green code — its own Codex Reviewer just found something to fix. Today,
if 2 of 3 shards individually pass review and 1 gets `review_rejected` for a
real but fixable finding, the whole shard run stops immediately with
`shards_failed` and the entire integration step (merge, integration tests,
integration review) never executes. In the real run, shards s2 and s3 both
got `review_rejected` for legitimate findings (implicit reflection into
Starlette internals; missing a test dependency in `requirements.txt`) while
s1 was clean — the run should have proceeded to integration and let the
integration review catch and gate on real problems, not stopped cold on
per-shard review nitpicks that don't affect whether the pieces fit together.

**Fix required:**

- Only `failed`, `tests_failed`, and `interrupted` shard statuses should
  abort the run early (`shards_failed`). `review_rejected` shards should
  proceed into the merge step, exactly like `approved` ones — their code is
  complete and tested, it just didn't get an APPROVED stamp yet.
- Log a message (via `add_message`) noting which shards were carried in with
  a rejected review status, so the integration report is honest about it.
- The eventual `run_review_loop` on the *integrated* diff (already present)
  remains the real gate — it will catch anything a rejected shard actually
  got wrong. If the shard's issue was real, it either surfaces again in
  integration review (now visible against the *combined* diff, which is the
  right place to judge it) or the shard's own review fixer already resolved
  it in a later attempt inside its own sub-pipeline (check: does the child
  run's own `run_review_loop`/`max_review_attempts` already retry before
  giving up and returning `review_rejected`? If so this is a legitimate
  terminal state to carry forward, not a bug to "fix" by retrying again here).

## Gap 2 — no automated step wires shard stubs together after merge

**Evidence from the real run:** each shard is written against the *others*
using placeholder stubs, e.g. shard 3 (uploads) had:

```python
async def require_admin(): return None  # TODO(integration): replace with app.auth.dependencies.require_admin
```

and shard 1 (posts) had matching `# TODO(integration)` stubs for
`require_admin`/`verify_csrf`, and `app/main.py` had the real routers
commented out:

```python
# from app.auth.router import router as auth_router
# app.include_router(auth_router)
# from app.uploads.router import router as uploads_router
# app.include_router(uploads_router)
```

This is a *reasonable* pattern for shards to stay independently testable —
but nothing in `run_shards()` ever replaces the stubs with the real
cross-shard imports after the merge. Today a human (or, this session, me by
hand) has to grep for `TODO(integration)`, `# from`, commented-out
`include_router` calls, etc., and wire them manually before the integration
tests can mean anything. On the real run this manual step also surfaced a
genuine cross-shard bug that no shard's own tests could catch (uploads
generated `/api/v1/uploads/...` URLs, posts' publish validation expected
`/uploads/...` — each shard was internally consistent and fully tested, but
they disagreed with each other).

**Fix required:** add a new stage, `integrator`, that runs once after all
shard branches are merged into the integration worktree and before
`run_tests_with_fixes`/`run_review_loop`. Concretely:

1. Add `"integrator": ""` to `DEFAULT_CONFIG["commands"]` and a matching role
   name in `DEFAULT_CONFIG["roles"]` (follow the exact pattern already used
   for `"splitter"`/`"merge_fixer"` a few lines above/below in
   `DEFAULT_CONFIG`).
2. Add `"integrator_prompt"` to `template_values()` (same pattern as
   `"merge_fixer_prompt"`), pointing at a new file
   `prompts/codex-integrator.md`.
3. Write `prompts/codex-integrator.md` — role: Codex Integrator. Its job:
   search the merged worktree for cross-shard integration seams (comments
   containing `TODO(integration)`, commented-out imports/`include_router`
   calls, stub functions that shadow a real implementation now available
   elsewhere in the merged tree) and wire them for real: replace stubs with
   real imports, uncomment the real registrations, and reconcile any
   cross-shard contract mismatches it can find by reading both sides (e.g.
   a URL scheme or field name one shard produces that another shard's
   validation expects in a different shape). It should NOT invent new
   features — only complete wiring that individual shards deliberately left
   as stubs for this step. It must leave the worktree ready for the test
   command, and must not commit (the orchestrator commits after).
4. In `fullagent.example.json` and the user's own `fullagent.json`, add a
   real `integrator` command entry following the exact style of the existing
   `merge_fixer` entry (same `codex exec --cd {worktree} "..."` pattern),
   and a `"integrator": 1800` entry in `stage_timeouts` (match
   `merge_fixer`'s timeout).
5. In `run_shards()`, right after the merge loop completes successfully and
   `snapshot_worktree(integration_ctx, "08-merged")` runs, add:
   ```python
   if config["commands"].get("integrator"):
       update_state(ctx, "running", "integrator")
       run_stage("integrator", integration_ctx, config, required=False)
       snapshot_worktree(integration_ctx, "09-integrated")
   ```
   (required=False because a task with genuinely independent shards may have
   nothing to wire — the stage should be a no-op then, not a hard failure.)
6. Update `pm_dashboard.py`: add an `"integrator"` entry to `AGENTS` (owner
   `"Codex"`, following the exact style of the existing `"merge_fixer"`
   entry), add `"integrator": "tester"` to `ALIAS` (same bucket as
   `merge_fixer`/`merge`), and add a Korean label for it in the
   `STAGE_LABEL` object in the dashboard's embedded JS (e.g. `integrator:
   "통합 배선"`).
7. Update `README.md`'s "Shard Mode" section to mention the integrator step
   between "merges them into a fresh integration worktree" and "re-runs the
   test suite."

## Verification (do all of these, do not skip)

1. `python3 -c "import ast; ast.parse(open('fullagent.py').read())"` and same
   for `pm_dashboard.py` — must not error.
2. `python3 fullagent.py --doctor` — must pass (add `codex-integrator.md` to
   the prompt-file checklist in `doctor()` if it isn't already covered by an
   existing loop over `prompts/*.md`).
3. Write a throwaway stub-command E2E test (own scratch git repo, own
   `fullagent.json` with trivial `true`/`printf` stub commands for every
   stage — follow the exact pattern used for the existing shard-mode E2E
   tests, i.e. a `splitter` stub emitting two `## Shard N: ...` sections that
   deliberately touch the same file, an `implementer` stub, a `reviewer`
   stub that emits `APPROVED` for shard 1 and something that does NOT match
   `approval_pattern` for shard 2, and an `integrator` stub that touches a
   marker file). Confirm:
   - The run reaches the merge step even though shard 2 was
     `review_rejected` (this proves gap 1 is fixed — previously this run
     would have stopped at `shards_failed` before merge).
   - The `integrator` stage actually runs after merge and its marker file
     effect is visible in the integrated worktree (this proves gap 2 is
     wired end to end).
   - A separate stub run where `commands.integrator` is left empty in
     `fullagent.json` still completes normally (this proves the integrator
     step stays optional/backward-compatible for users who haven't set it
     up).
4. Do NOT attempt to re-run the real FastAPI blog shard task from
   `runs/20260709-095853-shards-user-request-fastapi...` — that used live
   `claude`/`codex` CLI calls and real API spend; the stub-command E2E above
   is the required verification, matching how every other mode in this
   codebase (`run_arena`, the original `run_shards`, the Q&A loop) was
   verified when it was built.

## Do not

- Do not touch `run_arena`, the Q&A loop, or the placeholder-task guard —
  out of scope.
- Do not change the `approval_pattern`/`question_pattern` regex behavior.
- Do not add a retry/backoff loop around the new `integrator` stage — one
  pass is enough; the existing test+review loop after it is what re-gates
  the result.

## Related Notes

- [Knowledge map](DOCUMENTATION.md)
- [Architecture](ARCHITECTURE.md)
- [Shard splitter](prompts/claude-splitter.md)
- [Merge fixer](prompts/codex-merge-fixer.md)
- [Integrator](prompts/codex-integrator.md)

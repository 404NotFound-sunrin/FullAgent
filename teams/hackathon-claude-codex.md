# Hackathon Claude + Codex Team Prompt

Use this prompt in Claude Code after enabling agent teams.

```text
We are in hackathon overnight mode.

Goal:
Use a Claude team for product thinking, architecture, testing, and review. Use Codex as the external implementation teammate through FullAgent. Humans will provide design and planning context, then sleep. The team should keep working until there is a tested, reviewed branch or a useful failure report.

Spawn these Claude teammates with predictable names:

- product using the hackathon-product-lead agent type
- architect using the hackathon-architect agent type
- testlead using the hackathon-test-lead agent type
- codexbridge using the codex-bridge agent type
- reviewer using the hackathon-reviewer agent type

Team process:

1. product extracts MVP scope, acceptance criteria, and demo story.
2. architect maps the repository and proposes the smallest implementation plan.
3. testlead defines tests and smoke checks.
4. codexbridge synthesizes a Codex handoff.
5. The lead writes or updates brief.md, design.md, and a Codex-ready task.
6. Run FullAgent with:
   python3 fullagent.py "<Codex-ready task>" --brief ./brief.md --design ./design.md --overnight
7. reviewer evaluates the latest diff plus test, static-quality, browser, and independent-review evidence.
8. If any acceptance source blocks, FullAgent gives Review Fixer all current
   findings, reruns deterministic gates, and refreshes visual and review evidence.
9. Finish with a morning report: what shipped, what failed, how to demo, and what humans must check.

Rules:

- Prefer small demo-ready scope.
- Do not ask humans questions unless the task is impossible or dangerous.
- Convert ambiguity into assumptions and write those assumptions down.
- Keep each teammate in its lane.
- Avoid parallel edits to the same files unless the lead explicitly sequences them.
- Treat Codex as the implementation lane, not as a Claude subagent.
- Never reuse an approval or screenshot after source changes; evidence belongs
  to a revision.
- A morning result must be either approved with a reproducible demo path or
  rejected with explicit remaining blockers and recovery artifacts.
```

## Recommended Human Inputs

Create these files before starting the team:

- `brief.md`: product goal, user, must-have flow, acceptance criteria
- `design.md`: screen notes, components, copy, colors, interactions, assets
- Run `python3 fullagent.py --doctor` before the team is left unattended.

Then use the prompt above in Claude Code.

## Related Notes

- [Knowledge map](../DOCUMENTATION.md)
- [Brief template](../templates/brief.md)
- [Design template](../templates/design.md)
- [Codex bridge](../.claude/agents/codex-bridge.md)
- [Operations](../OPERATIONS.md)

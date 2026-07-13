# Frontend, Motion, And Accessibility

## Product Design

- Extend the product's established visual system. For greenfield work, define one deliberate direction with a readable type scale, spacing rhythm, restrained multi-hue palette, and consistent component states.
- Build the usable product as the first screen. Do not substitute a marketing landing page for the requested tool.
- Implement loading, empty, error, success, disabled, validation, destructive confirmation, and optimistic rollback states where the journey needs them.
- Keep controls ergonomic on laptop and mobile viewports. Prevent text overflow, layout shift, accidental horizontal scrolling, and nested card-heavy composition.
- Use familiar icons for tool actions and visible labels where ambiguity would harm usability.

## Motion

- Animate state and spatial relationships: enter/exit, reorder, progress, feedback, and navigation continuity.
- Respect `prefers-reduced-motion`. Avoid motion that delays input, loops decoratively, or causes layout instability.
- Verify interaction interruption, rapid repeated input, keyboard focus, and final state after animation.

## Accessibility

- Use semantic HTML, programmatic labels, keyboard operation, visible focus, sensible focus transfer, and announced async/error feedback.
- Verify contrast and do not communicate priority or status by color alone.
- Test at minimum one desktop and one mobile viewport in a real browser. Inspect console errors, failed requests, clipping, overlap, and blank regions.
- Regenerate browser evidence after any UI repair. Record the tested revision,
  viewport, URL, interaction, and screenshot path so stale evidence is obvious.
- Verify the documented clean-start journey, not only a development session
  that already contains hidden state, cached data, or a signed-in user.

## Related Notes

- [Product quality skill](../SKILL.md)
- [Design template](../../../templates/design.md)
- [Visual auditor](../../../prompts/codex-visual-auditor.md)
- [Release gates](release-gates.md)

# Verified Super Parrain bumps

> **For agentic workers:** Follow the plan test-first. Use an isolated checkout and do not submit any live forms.

**Goal:** Stop reporting successful promotions from clicks alone and safely use the per-code edit form.

**Architecture:** Read the same offer's dashboard timestamp before and after the single explicit form submission. An unreadable or unchanged date is not a success; stop the batch without resubmitting. Preserve platform and content-approval guards.

- [ ] Reproduce stale timestamp and explicit cooldown from the mobile dashboard format.
- [ ] Implement scoped edit-form selection and before/after verification.
- [ ] Count verified bumps separately from submission attempts in cycle reports.
- [ ] Run offline regression suites and leave the patch unmerged. Validate one eligible item with explicit approval before a live batch.

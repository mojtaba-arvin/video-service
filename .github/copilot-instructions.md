# Copilot instructions

Read the repository-root AGENTS.md before changing code. It defines the
current VOD architecture, correctness and security boundaries, verification
commands, and task-specific skills in .agents/skills/.

Keep changes narrow and evidence-backed. Preserve the legacy Python 3.9
backward-compatibility check while treating it as end-of-life; do not claim the
full service is Python 3.12 compatible from the test-harness job alone. Prefer
generated FFmpeg lavfi fixtures over downloaded media, add
tests in the same PR as behavior changes, and update Issue #54 when acceptance
status changes. Do not turn roadmap items into implemented-feature claims.

Use the specialist profiles under .github/agents/ for focused media-pipeline,
read-only security-review, or orchestration/MCP design tasks when appropriate.

For multi-role work, follow `docs/engineering/agent-engineering-standard.md` and load `.agents/skills/agent-task-orchestration/SKILL.md`. Use `.github/agents/orchestrator.agent.md` to plan and integrate. Assign one writer per shared file/interface and require evidence-based handoffs. Do not claim independent subagents or hooks unless the active runtime supports and verifies them.


Human-authored branches must follow the exact issue-linked contract in `docs/engineering/branch-naming.md`. Create/reuse a real Issue before branch creation, use `<type>/issue-<number>-<lowercase-kebab-slug>`, and run `python3 scripts/validate_branch_name.py "$(git branch --show-current)"` before pushing. `main` is the only human-authored exception. Preserve legacy branches and open PR heads; do not rename them casually.

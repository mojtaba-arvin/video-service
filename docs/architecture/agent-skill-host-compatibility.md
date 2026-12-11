# Agent Skill Host Compatibility

Status: supported-location matrix checked against official documentation on 2026-12-09. Re-check before changing the declared support set.

## Portable package vs host discovery

The open Agent Skills format defines a package as a directory containing a required SKILL.md and optional supporting files such as scripts, references, and assets. It intentionally does not define one universal repository directory. A valid package is not automatically discovered merely because it is stored somewhere in a repository.

Bootstrap keeps one canonical package library in .agents/skills/<skill-id>/. This is the native project location for Codex and is recognized by documented Copilot surfaces. Other hosts may require a host-specific install or copy.

## Verified project locations

| Host / surface | Project location | Evidence and qualification |
|---|---|---|
| OpenAI Codex CLI / IDE | .agents/skills/<skill-id>/SKILL.md | Native repository discovery. Codex scans repository locations from the working directory up to the repository root. |
| GitHub Copilot CLI | .agents/skills/, .github/skills/, or .claude/skills/ | Current CLI documentation lists all three. Prefer the one selected for the repository; duplicate names are not merged. |
| GitHub Copilot cloud/app/code review | Surface-specific; current GitHub docs list .github/skills/, .claude/skills/, and .agents/skills/ as project locations | Verify the exact surface's setup guide and permissions. Do not infer cloud availability from a local IDE setting. |
| GitHub Copilot in VS Code | .github/skills/ | The current VS Code harness matrix documents this as the project location for Copilot. |
| OpenAI Codex integration in VS Code | .agents/skills/; experimental integration also discovers .github/skills/ | The .github/skills path is an integration-specific additional discovery path, not a universal Codex CLI rule. |
| Claude Code | .claude/skills/ | Native project discovery. The folder contains one directory per Skill with SKILL.md. |

Official references:

- OpenAI Codex Build Skills: https://learn.chatgpt.com/docs/build-skills
- VS Code Agent Skills reference: https://code.visualstudio.com/docs/agents/reference/agent-skills-reference
- VS Code Use Agent Skills: https://code.visualstudio.com/docs/agent-customization/agent-skills
- GitHub Copilot Agent Skills: https://docs.github.com/en/copilot/concepts/customizations/agent-skills
- GitHub Copilot CLI Skill locations: https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference
- Claude Agent Skills overview: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview
- Open Agent Skills specification: https://agentskills.io/specification

## Consumer choice

- Codex-first repository: use the Bootstrap-managed .agents/skills/ packages directly. Template updates update the canonical native packages through the ordinary reviewed Bootstrap update PR.
- Copilot VS Code-first repository: install/copy the selected packages to .github/skills/ and ensure only one active copy per Skill name for that Copilot surface.
- Claude Code-first repository: install/copy the selected packages to .claude/skills/.
- Multiple hosts: select a native path per host only after checking how the exact hosts handle duplicate Skill names. Do not populate every possible path by default; Copilot can discover more than one and duplicate names may be shown or resolved by precedence rather than merged.
- Keep local extensions in agent-customizations/skills/<skill-id>.md, not inside the generated package copy.

## Optional GitHub CLI distribution

GitHub CLI gh skill is currently public preview and requires a recent CLI version (GitHub documentation currently specifies 2.90.0 or later). It can search, preview, install, update, and publish Skills; it can select an agent host and install a specific version or commit SHA. It records source provenance in Skill frontmatter and supports gh skill update.

Use it only as an optional host adapter, not as a Bootstrap runtime dependency:

- Preview untrusted Skill content before installing it.
- Pin an immutable commit SHA for controlled installations.
- gh skill update --all skips pinned Skills; reinstall with the new pin to advance a pinned snapshot.
- Do not use both the @VERSION syntax and --pin in one install command.
- Do not install the same Skill twice into two locations discovered by the same host.

See GitHub's official gh skill instructions: https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent/add-skills.

## Routing evaluation

The seed positive, negative, ambiguous, and composition cases are maintained in tests/fixtures/agent-skill-routing.json. CI validates fixture structure and references to existing Skills; running those prompts against a live model/host is a separate evaluation and is not implied by the deterministic tests.

## Update and integrity contract

- Codex-first consumers update .agents/skills/ via the Bootstrap template-update PR. The manifest SHA-256 digest is the integrity source of truth.
- A host-specific copy installed through gh skill is managed by that installer's provenance/update workflow; it is not an independently edited Bootstrap-managed file.
- Never edit a managed Skill copy to customize it. Use the repository-owned extension path.
- If a host-specific install cannot preserve the required source SHA and file integrity, treat it as an optional convenience rather than the authoritative update channel.


---

**Snapshot provenance:** mojtaba-arvin/github-repository-bootstrap@46101c07f463f6e5eaa8025e1da5e6ec7af87b20. This copy is repository-owned supporting documentation, not a Bootstrap-managed path; future updates require a reviewed repository change.

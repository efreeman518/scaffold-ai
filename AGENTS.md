## AI Harness Entry

`AGENTS.md` is the single source of the harness entry rules below; `CLAUDE.md` imports it.
Do not start the scaffold workflow for ordinary coding, review, docs or maintenance.

### Scaffold workflows

**Path rule:** `.instructions/` paths are for an installed app. If that folder is absent, you are in the maintenance repo: the same paths are root-relative, and you do not scaffold here.

- Add an entity or feature slice to a scaffolded app: load `.instructions/support/vertical-slice-checklist.md` (Claude Code: `/vertical-slice`).
- Full scaffold, brownfield adoption or resuming a scaffold phase: load `.instructions/START-AI.md` and follow its phase router, one phase per session (Claude Code: `/scaffold`, `/scaffold-adopt`). Adoption loads `.instructions/ai/adopt-codebase.md` in place of Phase 1.
- Installed `.instructions/` files are read-only during scaffold work. Record gaps in `.scaffold/INSTRUCTION-GAPS.md`; create the folder if absent.

### Agent scratch

Agent worktrees, logs and reports live under the gitignored repo-root `.tmp/`. After the merge is verified, remove only the worktrees your session created. Layout and cleanup commands: `.instructions/support/multi-agent.md` section Agent Scratch.

### Finding code

When `docs/code-map/README.md` exists, open it before searching for how code works or where a change belongs, then read only the one relevant topic file. Skip the map when you already know the file. Name that file in briefs for delegated searches and slices, and update it in the same PR when a change makes it wrong. When map and code disagree, the code is right. Format: `.instructions/support/context-tooling.md`.

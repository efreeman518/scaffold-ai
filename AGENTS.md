## AI Harness Entry

Single source of truth for the harness entry rules below. Agents that read
root `AGENTS.md` (Codex CLI, GitHub Copilot agent surfaces including VS Code,
Copilot CLI, and other agents using the same discovery convention) load this
file directly; Claude Code loads it through the `@AGENTS.md` import in
`CLAUDE.md`. `.github/copilot-instructions.md` remains a thin stub for older
Copilot clients and non-agent surfaces; the scoped scaffold agents live in
`.github/agents/`.

Do not auto-activate the scaffold workflow for ordinary work - normal coding,
review, docs, and maintenance use regular project context.

### Scaffold workflows

**Path rule:** in an installed app the payload lives under `.instructions/`, so the paths below resolve as written. In this maintenance repo there is no `.instructions/` directory - the same paths are root-relative (`START-AI.md`, `support/vertical-slice-checklist.md`, `ai/adopt-codebase.md`). If `.instructions/` is absent, you are in the maintenance repo: resolve root-relative and do not scaffold here.

- Add an entity/feature slice to an existing scaffolded app: load `.instructions/support/vertical-slice-checklist.md` (Claude Code: `/vertical-slice`).
- Full scaffold, brownfield adopt, or resuming an in-progress scaffold phase: load `.instructions/START-AI.md` and follow the phase router and one-phase-per-session rule (Claude Code: `/scaffold` / `/scaffold-adopt`; scoped commands live in `.claude/commands/`). Brownfield adoption loads `.instructions/ai/adopt-codebase.md` in place of Phase 1.
- Treat installed `.instructions/` files as read-only during scaffold work; record gaps in `.scaffold/INSTRUCTION-GAPS.md` (create `.scaffold/` at project root if absent).

### Agent scratch

Worktrees, session logs, and reports from agents and subagents live under the gitignored repo-root `.tmp/`: worktrees in `.tmp/worktrees/<slug>-<6 random hex>` (the suffix also in the branch name), logs and handoffs in `.tmp/sessions/<id>/`, tool-specific reports in their own `.tmp/<tool>/` folder. After the merge is verified, clean up with `.instructions/scripts/clean-tmp.py --apply --worktree <path>`, naming each worktree this session created (`--base <branch>` when the work merged into a branch other than the default, such as the scaffold branch), then delete the merged worker branches (`git branch -d`; after a squash merge see the rules file). A run with `--apply` alone removes old session folders. Other sessions' worktrees are theirs to remove, even when they look merged or stale. Rules: `.instructions/support/multi-agent.md` section Agent Scratch.

### Finding code

When `docs/code-map/README.md` exists, open it before searching for how code works or where a change belongs. Read the one relevant topic file, then the code. Skip the map when the file is already known; never load the whole map folder. Name the relevant map file in briefs for delegated searches and slices. Update the map in the same PR as changes it describes. Format: `.instructions/support/context-tooling.md`.

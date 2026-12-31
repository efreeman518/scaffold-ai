# Multi-Agent Orchestration (optional)

Opt-in, harness-gated guidance for running parts of a phase across multiple agents. It changes **how** a single phase executes; it never changes the phase sequence or the human review gates.

> **Harness-gated, never required.** Spawning subagents and isolating their writes in git worktrees depends on the harness: Claude Code (`.claude/agents/`), GitHub Copilot agent surfaces (custom agents under `.github/agents/` run as subagents), and Codex CLI (multi-agent mode) can; generic assistants and older clients usually cannot. If yours cannot, ignore this file, except section Agent Scratch, which applies to every session, and run every phase sequentially - the workflow is designed to work that way first.

## Who owns the mechanics

This file owns only the scaffold rules: what may fan out, when, and which writes stay with the orchestrator. A fan-out runs as one `orchestrated-dev` run, which owns dispatch, worker prompts, the feedback loop, review rounds and model assignment: use the installed skill when the harness has one, else read [../vendor/orchestrated-dev/SKILL.md](../vendor/orchestrated-dev/SKILL.md) in place (never install the vendored copy as a skill). That skill is written for Claude Code; another harness that can spawn subagents follows its scoping, worker prompt, feedback loop and review rules with its own spawn and model mechanism.

Workers carry, from [../vendor/engineering-criteria/SKILL.md](../vendor/engineering-criteria/SKILL.md), the Design bullet of its Principles (one mechanism per job included) and the Load and measurement bullet, and beside it only [tests.md](../vendor/engineering-criteria/tests.md), [scale.md](../vendor/engineering-criteria/scale.md), [data-access.md](../vendor/engineering-criteria/data-access.md), [resilience.md](../vendor/engineering-criteria/resilience.md) and [operations.md](../vendor/engineering-criteria/operations.md), where their slice touches them - the vendored copy, so writer and `scaffold-reviewer` hold one bar. This list replaces the skill's Packs-table selection for a scaffold run: a worker's CRITERIA line names SKILL.md first (of it, the two bullets above are the bar), then only these five files, and documentation, security and UI follow the scaffold skills and templates. A scaffold skill or template decides which pattern is used, never a lower bar: where one falls short of the criteria, meet the criteria and report the instruction gap.

The rules below override the skill where they differ and bind every run as SCOPE constraints:

- **Git follows [OPERATIONS.md](OPERATIONS.md) section Git Checkpoint Protocol.** The orchestrator works on the scaffold branch (a slice batch: its slice branch). Worker branches start from that branch's HEAD, which holds the frozen shared core (a deliberate stack), not from `origin/<default-branch>`, in the skill's manual worktrees under `.tmp/worktrees/`. The orchestrator integrates the slice branches into its branch locally, which is part of the run the developer approved at dispatch. Pushing that branch and opening its PR follow the protocol's Review, then push and One pull request per branch rules (this run's review round is that review, over `reviewBase..HEAD`, a slice batch over `<branch it started from>...HEAD`, not the skill's default base; the skill's Gate duration baseline and comparison likewise use that branch's HEAD at the start of the run, which holds the frozen shared core, not the default branch) (unattended: section Unattended Runs there). The skill's Ship in increments and rollout-flag rules do not apply: the phase's work ships on the scaffold branch under that protocol, and a phase PR over about 2,000 changed lines still takes the skill's Large PR rule (Review path).
- **The design record is the scaffold's own artifacts.** These sub-rules override the skill's design-record step and Feedback loop:
  - *Record and marks.* The reviewed `.scaffold/` artifacts, plus the scaffold skills and templates that prescribe a pattern, are the skill's design record, and they name the lifecycles. Each shared mechanism the work-items need is marked against the solution's actual code per the vendored `engineering-criteria` One mechanism per job: reuse only where exactly one implementation exists and fits; extend where it falls short or two or more exist; a mechanism a scaffold skill prescribes that the solution has not built yet is new and follows the prescribing skill. Every extend or new mark, and a reuse that no `.scaffold/` artifact or prescribing skill names, is recorded by the orchestrator as a marked `D-###` entry in `.scaffold/DESIGN-DECISIONS.md` before dispatch (GR-01; the mark format is in that template). A consolidation's entry names why, every implementation it retires and the callers it moves; the shared core moves them and deletes the retired ones.
  - *Design lens.* The skill's design lens runs before every dispatch, regardless of the skill's step 2 trigger, reading the `.scaffold/` artifacts, the marks and any new entries; its verdict goes in the `HANDOFF.md` run section.
  - *Shared core.* The skill's slice 0 and mechanism slices are the shared core the orchestrator completes and freezes itself (section The precondition), never a worker slice; before freezing it, the orchestrator adds the architecture tests (the solution's architecture-test project, else plain tests) and one end-to-end path through those mechanisms, and an all-reuse run adds only what the existing tests lack.
  - *CONTRACTS line.* It names the `D-###` ids and the prescribing skill or template paths the slice uses, else `none`.
  - *Needs contract.* A worker's `needs contract` report goes back to the orchestrator, which records a marked `D-###` entry and runs one design-lens pass on it. On its branch it builds or extends the mechanism where it is marked new or extend and adds what the core lacks of its architecture tests and end-to-end path, then merges that commit into each waiting worker branch, where a conflict keeps the frozen core's mechanism code; when nothing is missing (a reuse already covered), it first merges the frozen core's latest commit into each waiting worker branch that lacks that mechanism or its tests (same conflict rule), then sends the worker the contract.
  - *Resumed phase.* A resumed phase or a redesign follows the skill's Run in flight: it updates the marks and `D-###` entries for what remains, marks already-merged mechanisms, reruns the design lens before any further dispatch (verdict in the `HANDOFF.md` run section), and sends the CONTRACTS line to in-flight workers before they integrate.
- **Discovered work stays inside the phase.** The skill folds in only concerns within this phase's scope; anything else follows [OPERATIONS.md](OPERATIONS.md) section Git Checkpoint Protocol, Discovered work.
- **Its tracked handoff is a run section in `HANDOFF.md`**, written by the orchestrator only; the phase's gate evidence stays where [execution-gates.md](execution-gates.md) puts it.
- **One slice per independent work-item.** A host slice's DONE is its standalone gate from [execution-gates.md](execution-gates.md); tests that need the AppHost registration go green in the orchestrator's mesh gate. An entity slice's DONE is the one in the vertical-slice workflow's Several Entities section.
- **Shared writes stay with the orchestrator** (below), so every slice's SCOPE names its disjoint write paths and lists the frozen shared layer as read-only. The one exception is a vertical-slice batch: each worker adds only its own entity's lines to the shared wiring so its gate can run, and the orchestrator reconciles them at integration.
- **Shared-core writes run at the Reasoning tier** ([../README.md](../README.md#model-tier-by-phase)), and so does `scaffold-reviewer`, from a different model family than the writer when the harness offers one. Neither a routing table nor the skill's availability fallback lowers them: if that tier is unavailable, stop and ask the developer (unattended: the loop's question, per [OPERATIONS.md](OPERATIONS.md) section Unattended Runs).

## What does not change

- **Phases stay strictly ordered and human-gated.** 1 -> 2 -> 3 -> 4 -> 5a..5e. Each phase ends at its gate (Phases 1-3: developer review; code phases: the protocol's review). Multi-agent work never crosses a phase boundary, because phase N consumes phase N-1's reviewed artifact.
- **State lives in files, not in an agent.** `HANDOFF.md` + `.scaffold/*` remain the single source of truth. There is no long-lived super-orchestrator holding state in context across phases. The "orchestrator" is just the current phase's main session, re-instantiated each phase from the files.
- **One agent owns all shared writes.** The orchestrator is the only writer of `HANDOFF.md`, `.scaffold/*`, and shared wiring (`RegisterServices`, the two `DbContext`s, `Directory.Packages.props`, the Aspire AppHost). Subagents return structured results; they do not edit the blackboard. (Vertical-slice batch workers add their own entity's wiring lines, reconciled by the orchestrator - see section Who owns the mechanics.)

## The model: orchestrator + work-item workers + independent reviewer

The developer-facing agent is the orchestrator. It dispatches subagents, collects their results, performs the merge and the gate itself, then updates `HANDOFF.md`, commits and finishes per [OPERATIONS.md](OPERATIONS.md) section Git Checkpoint Protocol. Subagents never talk to the developer.

Decompose work **by independent work-item (fan-out), not by role.**

- **Fan-out by work-item** = N workers, same job, different data (one per host, one per entity, one per slice). This is the parallelism that pays.
- **Role pipelines** (separate code agent / test agent / review agent) mostly do not fit here. The specialization is already the *phase + its load-set*, not a persona, and every role handoff pays a context re-brief tax. The one role split that helps is an **independent reviewer** (below).

| Role | Separate agent? | Why |
|---|---|---|
| Orchestrator | Yes - it is the existing phase session | Owns the developer relationship, gate authority, and every shared write |
| Worker (per host / entity / slice) | Yes, by work-item | Independent units; each does its *whole* slice |
| Reviewer / verifier | Yes - ships as `scaffold-reviewer` (`.github/agents/`, `.claude/agents/`) | Independence is the point: a fresh agent that did not write the code is a better adversary for ground-rule and architecture-test compliance. Read-only, so no write conflict. Its findings join the run's review round as an extra lens |
| Separate "test agent" vs "code agent" | No | The workflow is TDD ([../ai/tdd-protocol.md](../ai/tdd-protocol.md)). The same reasoning writes the failing test and makes it pass; splitting them breaks the red-green loop and the shared understanding of intent |

## The precondition: fan out only the leaves, after the shared core is frozen

You can only parallelize the **leaves** of the dependency graph at a given level. Any node the parallel workers share must be **complete and frozen first**, then treated as read-only. Before fanning out, the orchestrator's job is not "split into hosts" - it is "complete every shared dependency, freeze it, then dispatch the consumers that only read it."

The phase ordering already encodes the coarse barrier - the shared backend the UIs consume is built before the host layer:

- shared base types (`EntityBase`, `DbContextBase`, `Result<T>`, `IRepositoryBase`) - from packages/feed, fixed before Phase 4;
- contracts / DTOs / interfaces - Phase 4;
- domain model + repositories - Phase 5a;
- application services + the API endpoints UIs call - Phase 5b.

That is *why* Phase 5c (optional hosts) is the natural fan-out phase and 5a/5b are not.

There is also a **finer barrier inside the host layer**: anything shared *across* the target hosts must be built once before fan-out, or parallel workers will each invent and collide on it -

- a shared contracts assembly or generated/typed API client the UIs reference,
- a shared component / design-token / theme library (if admin and public share UI primitives),
- common client-side wiring (the HTTP/auth client setup pattern they reuse).

The orchestrator completes and freezes these, then dispatches the per-host workers read-only. For each one, it reuses or extends what the earlier phases, the scaffold skills and the `EF.*` packages already provide, and builds a new one only when none fits (section Who owns the mechanics).

### Two consequences

- **Stub shared dependencies rather than block on them.** The live identity provider is Phase 5e - *after* 5c - so UIs are scaffolded against the `Scaffold` fixed principal the hosts register in 5b, and 5e adds the provider. This is the external-dependency-mode pattern (GR-05/GR-06) applied to ordering: freeze a placeholder so consumers can fan out, fill it in later.
- **A fan-out unit is an independent deployable host, not a target or route of one.** Uno "browser and mobile" is multi-*targeting* within a single project (one head, many TFMs) - which is why Uno is already one dedicated session, not splittable. Admin-vs-public is a fan-out unit only if they are separate deployables; if they are role-gated routes in one app, they are not.

## Worked example: Phase 5c with three enabled hosts

1. Orchestrator (the phase session, talking to the developer) reads `HANDOFF.md` + `.scaffold/resource-implementation.yaml`, confirms the 5a/5b gates passed, and enumerates the enabled hosts.
2. It completes and freezes any artifact shared across those hosts (shared contracts/client, shared component lib, common client wiring).
3. It starts one `orchestrated-dev` run with **one slice per host**: SCOPE is that host's disjoint files with the frozen shared layer read-only, DONE is the host's standalone gate (TDD where applicable).
4. Workers finish; the orchestrator integrates the slices, performs the single serialized Aspire AppHost registration pass itself, and runs the mesh gate (`dotnet run` + health) per [execution-gates.md](execution-gates.md).
5. Orchestrator updates `hostGates` in `HANDOFF.md`, records gate evidence per [execution-gates.md](execution-gates.md) section Verification Evidence Rule and commits the gate.
6. The run's review round covers the integrated result, with `scaffold-reviewer` as an extra read-only lens for ground-rule / architecture-test compliance. The orchestrator removes the merged worker worktrees per section Agent Scratch and finishes per the Git Checkpoint Protocol. The next phase is a fresh orchestrator.

## Pre-dispatch checklist

Before the orchestrator spawns any worker:

- [ ] The shared backend phases for this work (5a/5b) passed their gates.
- [ ] Every artifact shared *across* the target work-items is complete, frozen and committed on the orchestrator's branch, so every worker branch contains it (shared contracts/client, shared component/theme library, common wiring).
- [ ] Every shared mechanism the work-items use is marked against the solution's code and reused or extended from an existing one, with every extend, consolidation or new mark, and any reuse no `.scaffold/` artifact or prescribing skill names, recorded as a marked `D-###` decision (section Who owns the mechanics), and the design lens passed with its verdict in the `HANDOFF.md` run section. No worker builds its own.
- [ ] The frozen core has the architecture tests and one end-to-end path through every shared mechanism the work-items use.
- [ ] Each fan-out unit is an independent deployable host (or a genuinely independent entity/slice), not a target or route within one host.
- [ ] Workers are constrained to disjoint write paths; all shared writes are reserved for the orchestrator's serialized merge step (vertical-slice batches: each worker's own entity lines only).
- [ ] `.tmp/` is gitignored, so worker worktrees and run state stay out of every diff.

## Agent Scratch

All agent and subagent scratch lives under the repo-root `.tmp/`, which the app `.gitignore` excludes (see [../skills/solution-structure.md](../skills/solution-structure.md)). Scratch never goes in sibling directories of the repo, the system temp folder, or the repo root. The one exception is a throwaway *app workspace* that must not inherit this repo's instruction files (the maintainer golden-path run): it lives in the system temp folder, its report under `.tmp/` records the path, and cleanup deletes both together.

| What | Where |
|---|---|
| Worker worktree | `.tmp/worktrees/<slug>-<suffix>` on its own branch from the orchestrator's branch HEAD, which holds the frozen shared core: `git worktree add .tmp/worktrees/<slug>-<suffix> -b <type>/<slug>-<suffix> HEAD`, where `<suffix>` is 6 random hex characters so concurrent sessions never collide |
| `orchestrated-dev` run state (slice handoffs, review inputs and reports) | `.tmp/orchestrated-refactor/<run-id>/`, removed by that run after the phase gate (a vertical-slice batch: after its gate rerun is reported), once its worktrees are removed, so the developer can read its review reports at the gate; `clean-tmp.py` does not touch it, so an abandoned run's folder is removed by hand after its worktrees are gone |
| Worker logs, prompts, handoff notes, reports outside a run | `.tmp/sessions/<session-id>/` - outside every worktree, so they never enter a diff |
| Reports of a tool without an owning project | `.tmp/<tool>/` |
| Test results | `tests/TestResults/<project>/` (`<suite>/` for subset scripts), not `.tmp/` - see [../skills/testing-quality.md](../skills/testing-quality.md) |
| Other tool output with an owning project (`StrykerOutput/`, benchmark artifacts) | Under that project, not `.tmp/` |

Cleanup runs after the merge is verified, never before:

1. Confirm the work merged: PR state `MERGED`, or the worktree `HEAD` is an ancestor of the branch it was integrated into (pass that branch to `clean-tmp.py --base` when it is not the default branch).
2. `git worktree remove .tmp/worktrees/<slug>-<suffix>` without `--force`, then delete the branch: `git branch -d <type>/<slug>-<suffix>`, or, after a squash or rebase merge, which `-d` refuses, under the `branch -D` exemption in [OPERATIONS.md](OPERATIONS.md). A worktree with uncommitted or untracked changes stays and is reported; a discarded worker's unmerged branch is deleted only with the developer's approval.
3. `git worktree prune` when no registration with a missing directory holds unmerged work, then delete `.tmp/sessions/<session-id>/` once every worktree it served is gone.

[../scripts/clean-tmp.py](../scripts/clean-tmp.py) applies the worktree rules (it deletes no branch): run it bare for a dry-run report, then with `--apply` and one `--worktree <path>` per worktree this session or run created. With `--worktree` it handles only the named worktrees and exits 1 if one had to stay; old session folders are removed by a run with `--apply` alone, which removes no worktree: a session owns only the worktrees it created, and a fresh worktree another session just made also looks merged.

- A worktree carries its own `global.json`, `Directory.Build.props`, `Directory.Packages.props`, and `.editorconfig`, so .NET lookups stop at the worktree root. NuGet merges every `nuget.config` up the tree, so the main checkout's copy also applies - harmless while both are the same file.
- Harnesses that load instruction files from parent directories also see the main checkout's `AGENTS.md` / `CLAUDE.md`. When a work-item edits those files, tell the worker its worktree copy wins.

## When it is not worth it

For a `lite` / `api-only` app, or a slice with 2-3 entities and one host, the orchestration and merge overhead exceeds the wall-clock saving - run sequentially. One vertical slice always stays in its own session. Fan-out pays off at scale: many entities, several independent optional hosts, or a batch of independent vertical slices. The scaffold is a one-time, high-leverage effort; never trade output confidence for parallelism. Read-only review/research fan-out is the safe default that adds value without write-conflict risk at any size.

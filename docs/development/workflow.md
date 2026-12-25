# Workflow

## Agentic SDLC

This repository is developed with an agentic SDLC: the human acts as
**product owner** — providing the vision, priorities, and domain
understanding of how the system should work — and AI agents act as the
junior developers who implement solutions in priority order. Every change
is reviewed and approved by the product owner before it is merged.

The planning surfaces live in the repository:

- [`MILESTONES.md`](https://github.com/blitz-tools/industry/blob/main/MILESTONES.md)
  — the milestone build-out plan with status and validation steps.
- [`TODO.md`](https://github.com/blitz-tools/industry/blob/main/TODO.md)
  — the shared groundwork plus an index of the
  [GitHub issues](https://github.com/blitz-tools/industry/issues)
  carrying the smaller items and ideas, each with enough context to
  pick up in a fresh session.
- [`reference/`](https://github.com/blitz-tools/industry/tree/main/reference)
  and its [`chains/`](https://github.com/blitz-tools/industry/tree/main/reference/chains)
  chain documents (`TYPHOON-CHAIN.md` holds the golden values) — the
  planner's proof-out scripts and reference data.

## Branch protection

`main` is protected by a ruleset: everything lands through pull requests
passing required status checks — code changes run the test suite and
CodeQL analysis, documentation-only changes run the docs/config lint
job. Nothing merges ungated, and no one (including the owner) bypasses
the rules.

The required checks:

- `Detect changes (CI)` / `Detect changes (CodeQL)` — the PR classifier
  (a failed classifier blocks the merge rather than silently skipping
  everything).
- `Lint docs & config` — markdown lint, YAML lint, strict docs build; on
  every PR.
- `test` — ruff, pytest, migration cycle; on code changes.
- `Analyze (actions)` / `(javascript-typescript)` / `(python)` — CodeQL;
  on code changes.

## The change flow

1. Branch from `main`.
2. Implement, verifying in the dev container (see
   [testing](testing.md)).
3. Open a pull request. CI classifies it and runs the applicable checks.
4. Stage the open work onto the running deployment (owner direction
   2026-12-24): **review happens against the running app, not the
   diff.** Merge the open PR branches onto a local staging branch
   off `main` (the working convention: `blitz-tools/active-review`)
   — the dev container bind-mounts the checkout and auto-reloads, so
   the combined active work serves immediately, no restart needed.
   The staging branch is disposable: the PRs stay the merge
   vehicles, and the branch rebuilds (or dies) at the PRs' merge.
   The boundary: only committed, pushed, PR-open work stages —
   never mid-edit code — so the mid-edit 500 class (issue #311's
   seed) stays off the rendered app; #311 remains the long-term
   parallel-environment ask.
5. Product-owner review — approval is per-change, never standing,
   read against the running deployment.
6. Merge once green. Direct pushes to `main` are not possible; force
   pushes and deletions are blocked.

Commit messages and PR descriptions should explain *why* — the planning
documents carry the what. Evidence in PR and issue comments reads as
text updates — screenshot attachments aren't part of the flow (owner
direction 2026-12-17); describe what the surfaces read, with the
figures and counts inline.

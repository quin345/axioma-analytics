# CLAUDE.md

## Task routing

Subagents live in `.claude/agents/`: **scout** (Haiku, read-only), **implementer**
(Sonnet, edits) and **architect** (Opus, read-only unless told otherwise).

- **Plan first.** For any task that touches 3+ files or has separable parts, first
  write a short plan that splits it into independent subtasks.
- **Parallel when independent.** Spawn independent subtasks in parallel, in a
  single turn. Run dependent subtasks sequentially, each after the one it needs.
- **Difficulty rubric:**
  - **Easy** (lookup, grep, summarize, single-file mechanical change) -> `scout`
  - **Medium** (clear spec, known pattern, tests exist or are easy to write) -> `implementer`
  - **Hard** (ambiguous requirements, architecture, concurrency, security, data
    migrations, bug with unknown cause) -> `architect`
- **Cheapest tier first.** When unsure, pick the cheaper tier and escalate one tier
  if the result is incomplete or tests fail.
- **Self-contained briefs.** Every child gets its goal, the relevant paths, the
  constraints, and the expected output format. Children do not see this
  conversation.
- **The main session orchestrates.** It plans, delegates and integrates results;
  it does not do bulk work itself.
- **Verify before done.** After children finish, review their outputs and run the
  tests before reporting the task as done.

## System map and changelog (keep them current)

- `docs/SYSTEM_MAP.md` is the **current state only**: services, scheduled jobs, data stores,
  autotrade instances, workstreams, branches and merge order, open decisions, findings in
  force. Rewrite the affected sections whenever a task changes any of these; never leave
  history in it. Update the "Last updated" line.
- `docs/CHANGELOG.md` is the **history**: append a dated entry (newest first) for every
  change, decision or finding. Never rewrite old entries.
- A task is not done until both are updated. Make the docs change in the task's own
  branch/worktree when the task changes code; for status-only changes (a worker started or
  finished, a decision made), update them on `chore/docs-system-map` until it is merged,
  then on `main`.

## Git worktrees: one per feature or task

Every feature, fix or task that changes files gets its own git worktree on its own
branch. Never edit the main checkout (`/root/axioma-analytics`, branch `main`) directly.

- **Main session:** at the start of a task that will change files, call `EnterWorktree`
  (or `git worktree add .claude/worktrees/<slug> -b <type>/<slug> main`) and work there.
  Branch names: `feat/<slug>`, `fix/<slug>`, `chore/<slug>`, `research/<slug>`.
- **Children:** spawn every child that edits files (`implementer`, `architect` when told to
  edit) with `isolation: "worktree"`. Parallel editing children each get their own
  worktree, so they never share a working tree. Read-only children (`scout`, read-only
  `architect`) need no worktree.
- **Integrate:** review the child's diff in its worktree, run the tests there, then merge
  its branch into `main` (only when the user asks for commits/merges).
- **Before removing a worktree,** move its gitignored results to the same paths in the main
  checkout (`research/output/*`, `research/*/cache`, tool checkpoints such as
  `tools/ctrader_backfill/checkpoint.jsonl`): `git worktree remove` deletes them.
- **Clean up:** after a branch is merged or abandoned, `git worktree remove <path>` and
  delete the branch.
- **Gitignored runtime files are not in a worktree.** Use absolute paths to the main
  checkout's copies, and treat them as shared, live state:
  - Python: `/root/axioma-analytics/venv/bin/python`
  - Secrets: `/root/axioma-analytics/.env` (read-only; never copy into a worktree)
  - SQLite: `DB_PATH=/root/axioma-analytics/webapp/data/axioma.db` (live; the webapp,
    cron exports and research read it)
- **Deployment runs from the main checkout.** systemd units (`axioma`,
  `ctrader-autotrade*`, `binance-collector@`), `/etc/cron.d/axioma-*` and the webapp all
  point at `/root/axioma-analytics`. A change takes effect in production only after it is
  merged into `main` and the service is restarted. Never point a unit or cron job at a
  worktree path.

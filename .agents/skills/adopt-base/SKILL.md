---
name: adopt-base
description: 'Install or upgrade this agentic template in an app repo by running scripts/agentic_install.py (dry-run first), then fill-stack-overlay. Use when the user says adopt-base, install agentic base, use this as the agentic template for …, apply agentic template to …, upgrade / re-sync agentic base, or points at agentic_base as the template for another project.'
---

# Adopt agentic_base

## Goal

Install (or upgrade) this template into a target app **for the user** with the deterministic installer, then wire the stack overlay. Run commands from the **agentic_base** root (source); never hand-copy the file table.

```
Adopt progress:
- [ ] 1. Resolve target app path
- [ ] 2. Dry-run the installer, show the summary
- [ ] 3. Real run
- [ ] 4. Report the doctor output (missing tools, worktrunk)
- [ ] 5. Resolve "Left for manual review" items with the user
- [ ] 6. fill-stack-overlay on the target (if no overlays/<stack>/)
- [ ] 7. Confirm the AGENTS.md Stack section
- [ ] 8. Tell the user how each client picks it up
```

## 1. Target

- Convention: this repo sits next to the apps (`…/projects/agentic_base` + `…/projects/my-app`), so targets are usually `../my-app`.
- Unclear or missing path → ask **once**.

## 2. Dry-run

```bash
python3 scripts/agentic_install.py --target ../my-app --dry-run
```

Show the user the summary: mode (fresh install / re-sync / upgrade from <= 0.5), files to create / update / delete, migrated models, skipped files, review items. Nothing is written.

## 3. Real run

```bash
python3 scripts/agentic_install.py --target ../my-app --yes
```

What it does (details in the script docstring):

- Copies `AGENTS.md`, `.agents/` (agents, skills, hooks, rules), runtime scripts (`agentic_sync.py`, `herdr_crew.py` + `herdr-crew`, `agentic_worktree.py`, `agentic_doctor.py`), docs (`workflow`, `overlay-guide`, `recommended-skills`, `mcp`, `cloud-and-automations`, `clients`, `herdr`), `overlays/_template/`, `VERSION` + `CHANGELOG.md` → `docs/agentic-base/`, and `.cursor/BUGBOT.md` / `90-stack-placeholder.mdc` only when absent.
- Keeps per-app state: `model_*` in `.agents/agents/<role>.md`, app-only skills and agents, the filled **Stack** section, the `agentic:env` block (the template's own block is never shipped: a new app starts from the placeholder). The **Subagent models** table is regenerated from the role frontmatter.
- Foreign `AGENTS.md` (not ours): ours is written and theirs is kept verbatim under `## Project notes (preserved)` (+ backup in `.agentic/backup/AGENTS.md`). A user-owned `CLAUDE.md` is never overwritten (sync warns if it lacks `@AGENTS.md`). An app doc with the same name but a different title is skipped.
- Upgrade from <= 0.5 (`.cursor/`-only install): `.cursor/agents/<role>.md` `model:` → `model_cursor`; app-only `.cursor/skills/<name>` → `.agents/skills/<name>`; old `00-core` / `10-sdlc` / `15-orchestrator` rules, `.cursor/hooks/*` and `docs/adopt-dry-run.md` deleted only when byte-identical to a shipped version; stale `architect.md` removed. Customized copies the sync now overwrites are saved in `.agentic/legacy/`.
- Runs `scripts/agentic_sync.py --target`, adds `.agentic/` + `__pycache__/` to `.gitignore`, runs `scripts/agentic_doctor.py --target` (fills the app's `agentic:env` block for this machine).
- Idempotent: a second run reports `0 change(s)`.

Not copied: `examples/`, `tests/`, `docs/adopt-dry-run.md`, `docs/chat-handoff*`, `scripts/agentic_install.py`.

## 4. Doctor report

The installer output ends with the doctor's table (also: `python3 ../my-app/scripts/agentic_doctor.py --target ../my-app --no-write`). Tell the user:

- **Missing tools**, required (git, python3 — the doctor exits 1) vs recommended (rg, fd, jq, bat, tree, fzf, curl, tmux, shellcheck, make, cc, unzip) vs optional agent CLIs; Debian aliases (`fdfind`, `batcat`) count as present.
- **Worktrunk**: present (path, version) or missing → suggest installing it (<https://github.com/max-sixty/worktrunk>, see `docs/clients.md`); until then worktrees use plain `git worktree`.
- **herdr** integrations for claude / codex when herdr is installed.

Suggest install commands; **never install packages yourself**. After the user installs something, re-run the doctor to refresh the block.

## 5. Review items

For each "Left for manual review" line, show it and decide with the user — typically: merge the useful part of a modified old rule into the app's `AGENTS.md` (project notes) or `.agents/`, then delete it; compare a `.agentic/legacy/` backup with the new file. Never delete modified files without the user's OK.

## 6. Stack overlay

If the installer says "run skill fill-stack-overlay", follow skill **`fill-stack-overlay`** on the **target** app.

## 7. Stack section

Check the target `AGENTS.md` **Stack** section names the overlay and its paths (fill-stack-overlay sets it).

## 8. Hand-off

Tell the user:

- Keep working in the **app** repo.
- **Claude Code:** open the app; run `/agents` (or restart) to load the roles.
- **Codex CLI:** one-time folder trust + hooks review in the TUI (repeat after `.codex/hooks.json` changes).
- **Cursor:** reads `AGENTS.md` + `.cursor/` (rules, agents, skills, hooks) — nothing to do.

## Models

Never ask about models. Every role installs as `inherit`; apps set per-role models later in `.agents/agents/<role>.md` (`model_claude` / `model_cursor` / `model_codex`) and re-sync. Re-runs preserve them.

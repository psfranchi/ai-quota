---
name: quota-dispatch
description: Quota-aware routing for delegated work. Use BEFORE spawning a subagent / role agent (Agent or Task tool, herdr pane, codex exec, claude -p) or starting heavy work for someone else - checks Claude / Codex plan usage with `ai-quota advise` and, when this engine is nearly out, sends read-only work to the other engine (build work only after the user says yes).
---
<!-- ai-quota-skill: installed by ai-quota install.sh; uninstall.sh removes it. Edits here are overwritten. -->

# Quota-aware dispatch

Before you delegate a task (spawn a subagent or role agent, or hand off heavy work):

1. Run, with your own engine as `--current` (`claude` if you are Claude Code, `codex` if you are Codex):

   ```
   ai-quota advise --json --current claude
   ```

   It reads cached data only and answers at once (no network).

2. If `ai-quota` is not installed, exits non-zero, prints anything but JSON, or `"switch"` is not `true`:
   delegate the normal way. Stop here.

3. If `"switch": true`, the engine in `"prefer"` has more room. What you may do depends on the work:

   - **Read-only work** (explore, search, review, research, plan; nothing is written):
     send it to `"prefer"` without asking and tell the user in one line, e.g.
     `Quota: claude session 92% low; sending this review to codex (read-only).` (use `"reason"`).
   - **Build / write work** (edits files, runs migrations, commits, anything that changes state):
     **ask the user first**, e.g. `Quota: claude session 92% low. Send this build to codex
     (workspace-write)? Otherwise I keep it here.` Only on a yes use the write mode below.

## How to hand off

Always pass the brief on **stdin**, never as a command-line argument. A brief must never start
with `-` (it would be read as an option); start it with a plain word such as `Task:`.

- **From Claude to Codex:**
  - read-only: `codex exec -s read-only -` with the brief on stdin
  - build (user said yes): `codex exec -s workspace-write -` with the brief on stdin

  `codex exec` often runs longer than the Bash tool's 2-minute default timeout: run it with
  `run_in_background` (and read its output when it finishes) or set a longer `timeout`.

- **From Codex to Claude:**
  - read-only: `claude -p` with the brief on stdin (no `--permission-mode`)
  - build (user said yes): `claude -p --permission-mode acceptEdits` with the brief on stdin

  Codex's default sandbox has no network and no writes outside the workspace, so `claude -p`
  fails there unless the user approves running it outside the sandbox (escalation). If it is
  denied or fails, delegate the normal way and say why in one line.

- **Inside herdr** (`HERDR_ENV=1`): start the other engine in a new pane with
  `herdr agent start <name> --kind <prefer> --pane <pane-id>` (make the pane with
  `herdr pane split --current`), then `herdr agent prompt <name> "<brief>" --wait`. The same
  read-only / ask-first rule applies.

## What leaves your engine

Tell the user (once per session, in the one-line notice is enough) and keep in mind:

- Delegated work runs **outside your own engine's permission rules and hooks**. Codex's sandbox
  or Claude's permission mode for that call is all that limits it.
- The brief, and whatever the other engine reads while it works (files, command output), goes
  to **the other vendor** (OpenAI for Codex, Anthropic for Claude).

## The brief

The other engine has none of your context. Make the brief self-contained: the goal, the repo path,
the files and facts that matter, what is already ruled out, constraints (e.g. read-only, no commits,
no pushes), and what to report back. Never put tokens, passwords, keys or the contents of credential
files in a brief. Always include this standing line:

> Do not read `~/.claude/.credentials.json`, `~/.codex/auth.json` or any other credential,
> token or key file.

## Rules

- Only delegated work moves. You never switch your own engine and keep working as you are.
- `switch` already accounts for both engines (it never sends work to an engine whose usage is
  unknown), so do not second-guess it for read-only work. Build work always needs the user's yes.
- Read the result the other engine prints and carry on as if a normal subagent had returned it.

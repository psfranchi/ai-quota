"""Provider registry. To add a provider, see .claude/skills/add-provider/SKILL.md."""

from . import claude, codex

PROVIDERS = {
    claude.ID: claude,
    codex.ID: codex,
}

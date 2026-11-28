---
name: add-provider
description: Add a new AI usage provider (e.g. OpenRouter, Gemini, Copilot) to ai-credits safely — module, allowlist, config, fixture, tests.
---

# Adding a provider

1. **Research the endpoint** (official docs preferred). Note: URL, auth header, where the
   credential lives (file written by the vendor's CLI, or an env var / config key), response shape.
2. **Allowlist** the host in `src/ai_credits/http.py::ALLOWED_HOSTS` with a comment. Only the provider's own API host.
3. **Create `src/ai_credits/providers/<id>.py`** mirroring `codex.py`:
   - constants `ID`, `NAME`, `DEFAULT_CREDENTIALS` (or `None` for env-key providers), `USAGE_PAGE`
   - `parse(data) -> (windows, extras[, plan])` — pure function, no I/O
   - `fetch(cfg) -> ProviderResult` — read creds via `creds.read_json_file` (read-only) or
     `os.environ[cfg["api_key_env"]]`; call `http.get_json`; map 401 → `status="expired"` + hint.
   - Balance-style providers (no reset window): put the balance in `extras`, or use a `Window`
     with `window_seconds=None` and `resets_at=None`.
4. **Register** it in `providers/__init__.py` and add a `[<id>]` section to `config.DEFAULT_TOML`
   (default `enabled = false` for opt-in providers).
5. **Fixture + tests**: `tests/fixtures/<id>_usage.json` (fake values, no real emails/ids) and a
   `ParseTests` case. Run `python3 -m unittest discover -s tests -v`.
6. If it has extras, render them in `render.pretty` and `extension.js::_rebuildMenu`.
7. Run `./bin/ai-credits doctor` and confirm the new host/credential path is listed.

Never read the user's real credential files to "check the format" — ask the user or use docs.

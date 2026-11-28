---
name: sc
description: Use the sc hub to inspect and manage named agent worker sessions on macOS.
---

# Agent Screen Hub

Install `sc` separately, for example via Homebrew; this plugin supplies skills only.

Use `sc --help` and `sc <command> --help` to check available options. `sc` is the hub; `wk` remains a compatibility alias, while worker session names and state may still use `wk`.

- Run `sc setup` after installation to create missing configuration and LaunchAgent files. Use `sc setup --load-agent` only when the user wants the spawner registered.
- Inspect with `sc status`, `sc ls`, `sc launch-log <name>`, or `sc capture <name>` before acting. Treat unknown or stale state as uncertain.
- Start workers with `sc new <name> --agent <claude|codex|gemini|agy> [dir]`; use `sc-req` when the spawner is required. Check the command help for options and prerequisites.
- Use `sc cmd` only on the intended session; check its state and output. Avoid interrupting active work. Ask before stopping or replacing a session unless the user already authorized it.
- For uncertain session IDs or locks, follow the `sc-recovery` skill. Do not infer a session ID from recency alone.

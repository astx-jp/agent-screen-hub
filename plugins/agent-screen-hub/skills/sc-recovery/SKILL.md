---
name: sc-recovery
description: Diagnose and safely recover agent screen hub sessions, IDs, and locks.
---

# Session recovery

Install `sc` separately, for example via Homebrew; this plugin supplies skills only.

1. Inspect `sc status`, `sc orphans`, `sc launch-log <name>`, and, when appropriate, `sc sessions <name> --all --history`. Check the exact name, directory, process and session ID against evidence. These commands are inspection, not proof that a worker is healthy.
2. If a session ID is missing, use `sc sid recover <name>` and its help. Do not select a seemingly recent transcript by guesswork. If the correct ID cannot be established, stop and obtain it from the user or reliable records.
3. If an ID is incorrectly registered, first confirm the intended ID and working directory. `sc-req <name> --resume <id> --replace-sid [dir]` explicitly replaces the binding and preserves a conflict backup. Run it only when the user has authorized that change.
4. For a busy lock, `sc unlock <name>` reports its owner without changing it. Verify the owner has stopped and no operation for the same name is running. Only with authorization use `sc unlock <name> --force`; a live owner is refused. Check the output for partial failure or remaining locks. A small race window remains.
5. For an old launchd job or a generated plist conflict, inspect the existing job and files. `sc setup` does not stop or replace them; resolve a migration manually only with authorization.

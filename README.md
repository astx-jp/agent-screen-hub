# agent-screen-hub

`sc` is a macOS CLI for starting and operating AI agents (Claude Code, Codex, Antigravity, and Gemini CLI) in named
terminal sessions on your Mac.

[日本語](README.ja.md) | [Quick start](#quick-start) | [Installation](#installation) | [GitHub](https://github.com/astx-jp/agent-screen-hub)

In the middle of a conversation, say "do this investigation in a separate conversation." Claude uses `sc` to pick the
project, start a named Claude Code session on your Mac, and hand it the first instruction. The original conversation
carries on, and you can open the new one by name from your everyday Claude app. Codex and Antigravity sessions start
the same way, and `sc run` hands a one-off job to another vendor's CLI and returns JSON. `sc` is the macOS CLI
component behind this.

Install with Homebrew or from source using the steps below. The skills plugin is not published yet.
Linux support comes later.

## What sc adds to Claude Code

Claude Code already supports [parallel delegation through subagents](https://code.claude.com/docs/en/sub-agents).
It can also call external CLIs through the shell, and OpenAI's
[Codex plugin](https://github.com/openai/codex-plugin-cc) already supports reviews and delegation from Claude Code.

| Work | Claude Code alone | With sc |
| --- | --- | --- |
| Parallel work by Claude agents | Built in | No additional tool needed for this alone |
| Jobs for another vendor's CLI | Call that CLI and handle its output | `sc run` with a common JSON result for each supported CLI |
| Collect external CLI jobs later | Arrange job tracking and result storage | Run IDs and `sc result` for detached jobs |

For example, your existing Claude Code conversation can request independent code and documentation reviews,
read both results, and use them to revise its answer. You keep the conversation in the app you already use.
Any agent with permission to execute the local `sc` command can use the same interface, including Codex.
The app's shell access and sandbox permissions still apply.

When `CODEX_SANDBOX` is present, `sc new`, `sc run`, and `sc-req` check whether the sc state directory is writable.
If denied, run outside the caller’s sandbox or configure `sandbox_workspace_write.writable_roots` in Codex.
This check does not verify screen or socket access.
`sc new --agent codex --auto` changes the child sandbox, not the caller’s.

## Quick start

1. **Install sc on your Mac.** Follow [From source](#from-source). For this first test, install and authenticate Codex CLI.
   The app workflow in step 3 also needs Claude Code and Antigravity CLI installed and authenticated.

2. **Try one task in your terminal.** Change to a project directory and run:

   ```sh
   sc run codex --dir . --timeout 120 - <<'TASK'
   Reply with "sc is ready". Do not edit any files.
   TASK
   ```

   This waits for completion without a spawner. Look for `"status": "ok"` and the answer in `result` in the JSON output.

3. **Ask in your everyday Claude app.** First enable the spawner with the optional steps in
   [From source](#from-source) so Claude can use `--detach`. Then, in your project directory, start Claude Code:

   ```sh
   claude remote-control
   ```

   Follow the displayed connection link or QR code to open that session in the Claude app.
   Keep your Mac awake and Claude Code running. See the
   [Remote Control requirements and connection guide](https://code.claude.com/docs/en/remote-control).
   This connects the app to Claude Code on your Mac, where sc runs. Ask it:

   > Use `sc run --detach` to ask Codex to review this project's code and Antigravity (`agy`) to check its README
   > in parallel. Collect both JSON results with `sc result`, check their status, and summarize the findings here.
   > Do not edit files.

## Data and accounts

Job records and session bindings are stored on your Mac. sc is open source and has no account or server of its own.
The vendors provide the models, authentication, and agent features, and their subscriptions, usage limits, and data
handling still apply.

## Installation

The current target is **macOS**, with GNU screen, Python 3.11 or later, and the CLIs you intend to use installed
and authenticated. The supported agent names are `claude`, `codex`, `agy` (Antigravity CLI), and `gemini` (Gemini CLI).
Persistent Codex sessions also require Python's `websockets >= 12` package.

### From source

Git is also required. Clone the public repository and run each installer mode separately:

```sh
git clone https://github.com/astx-jp/agent-screen-hub.git
cd agent-screen-hub
./install.sh
./install.sh --link
export PATH="$HOME/.local/bin:$PATH"
```

Add the same `export PATH` line to your shell startup file (`~/.zshrc` for interactive zsh) for future terminals.
Ensure the Claude Code session that calls sc also has this PATH. Keep the clone in place: the links point into it.

- `./install.sh` copies missing configuration examples to `~/.config/wk/` and `~/.config/sc/sc.conf`,
  and generates review copies of launchd plists in `~/.config/sc/launchagents/`. It does not register a background job.
  Existing configuration is preserved; if only legacy `~/.config/wk/wk.conf` exists, it remains in use.
- `./install.sh --link` links the shipped commands into `~/.local/bin/`. Existing entries are backed up as `.orig`;
  if that backup already exists, the installer refuses to replace the entry. Check its output.
- No project registration is needed for `sc run --dir .`. `~/.config/wk/projects.conf` is for named project shortcuts.
  If Claude is installed outside `~/.local/bin/claude`, set `export WK_CLAUDE_BIN="/absolute/path/to/claude"`
  in `~/.config/sc/sc.conf` (or the legacy configuration already in use).

Optional for the terminal test, **required for `sc run --detach`**: from the cloned repository, enable the spawner:

```sh
mkdir -p "$HOME/.local/share/wk-spawn"
./install.sh --load-agent
```

`--load-agent` writes the spawner plist to `~/Library/LaunchAgents/` and registers it with launchd for your logged-in
user, without sudo. The spawner handles detached job requests; it does not enable Claude Remote Control.
An already running job is left alone. If the installer reports a legacy spawner conflict, resolve it as instructed
before using detached jobs.

The spawner uses a fixed PATH (`~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`),
so CLIs installed through nvm or similar tools may be available in your terminal but unavailable to `--detach`.
Set absolute paths in `~/.config/sc/sc.conf`, for example:

```sh
export WK_CODEX_BIN="/absolute/path/to/codex"
export WK_AGY_BIN="/absolute/path/to/agy"
export WK_GEMINI_BIN="/absolute/path/to/gemini"
```

Use the path to each installed executable; `WK_GEMINI_BIN` also selects Gemini for direct runs.

For an npm CLI whose script uses `#!/usr/bin/env node`, the Node runtime must also be available to the spawner.
If Node is outside its PATH, create an executable wrapper and point `WK_GEMINI_BIN` at it (adjust both paths):

```sh
#!/bin/sh
exec /absolute/path/to/node /absolute/path/to/gemini "$@"
```

Save the wrapper, make it executable with `chmod +x`, and set `WK_GEMINI_BIN` to its absolute path.

### Homebrew

The tap repository is `astx-jp/homebrew-tap`. Current Homebrew requires `brew trust` before it loads formulae from a third-party tap:

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

`sc setup` renders plists in `~/.config/sc/launchagents` for review. Only `sc setup --load-agent` places
the spawner in `~/Library/LaunchAgents` and registers it. These commands are for use after release;
see [the release guide](docs/release-packaging.md).

### Claude Code plugin (planned)

The plugin is not published yet. After release, install sc separately via Homebrew or another method, then run
this command in Claude Code:

```text
/plugin install agent-screen-hub --marketplace astx-jp/agent-screen-hub
```

The plugin supplies skills only; sc injects its session hooks at startup.

The command is `sc`. `wk` remains a compatibility alias.

## Give an agent a task and get the result

Run from the project directory. This example asks Codex for a review without edits:

```sh
sc run codex --dir . - <<'TASK'
Review this project's error handling. Report concrete problems and their file locations. Do not edit files.
TASK
```

`sc run` accepts a prompt through standard input (`-`) or `--prompt-file FILE` and prints one JSON object.
The result includes `id`, `agent`, `status`, `result`, `structured`, and `session_id`.
The `result` field contains the final text. Check `status` and the command's exit code before using it.

Use `--timeout SECONDS` to bound the run (default: 1,800 seconds), or `--model NAME` to pass a model to the chosen CLI.
For structured output, `--schema FILE` accepts a JSON Schema file. Gemini receives the schema as a prompt instruction;
sc parses its response as JSON but does not validate it against the schema.

### Request reviews from two vendors in parallel

Create `tasks/code-review.txt` and `tasks/docs-review.txt` with the review instructions first.
Each command below returns a run ID immediately; the spawner executes the jobs independently.
A running sc spawner with support for `sc run` is required for `--detach`.

```sh
codex_id=$(sc run codex --dir . --prompt-file tasks/code-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
agy_id=$(sc run agy --dir . --prompt-file tasks/docs-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
sc result "$codex_id" "$agy_id" --wait 300
```

`sc result` prints a JSON array. An unfinished job has `status: "running"`; call it again to collect the result later.
Submission (`queued`) and a successful spawner launch do not mean the task has finished.
The caller decides how to combine the answers; sc does not merge conversations between vendors.

Completed runs can report `ok`, `error`, `timeout`, `limit`, or `interrupted`.
`sc run` exits with 0 on success, 1 on failure or interruption, 3 on an admission limit, or 124 on timeout.
`sc result` exits with 0 only when every requested result is `ok`; otherwise it exits with 1, including while jobs run.

## Continue a named session

For an ongoing conversation, create a named session and send follow-up instructions:

```sh
sc new review-1 --agent codex .
sc cmd review-1 "Review the error handling. Do not edit files." --wait 30
sc status review-1 --json
sc capture review-1
sc attach review-1
sc kill review-1
sc restart review-1
```

The explicit numbered name `review-1` is used as written. A base name such as `review` is automatically numbered.
Claude Code, Antigravity, and Gemini sessions use GNU screen; Codex sessions use its native app-server daemon.
`sc restart` resumes the conversation bound to that name within the same agent.

`sc status` observes session state. An idle state or an elapsed `sc cmd --wait` is not proof that a task succeeded;
check the response and deliverable. Use `sc run` / `sc result` when you need a completion result in JSON.

## Schedule from your existing app

Use **Claude Desktop scheduled tasks** or **Codex app Automations** to call `sc run`.
Scheduling belongs to those apps; sc has no built-in scheduler.

For example, create a task in the app with the project as its working directory and an instruction like this:

> Run `sc run codex --dir . --prompt-file tasks/code-review.txt --timeout 300`.
> Read the JSON result, check its status, and summarize the findings with file locations. Do not edit files.

The app must be able to find sc, run the vendor CLI, and access the project, authentication, and sc's local state.

## Limits and local data

- macOS only today. Linux is planned.
- No sc account is needed, but each vendor CLI must be installed and authenticated separately.
- Headless Gemini execution (`sc run gemini`) requires configuring Gemini CLI authentication, for example through
  an environment variable such as `GEMINI_API_KEY` or `~/.gemini/settings.json`.
- Interactive Gemini sessions (`sc new <name> --agent gemini`) also need the authentication method selected; with
  only an environment variable, Gemini CLI stops on its method-selection screen and `sc new` times out. For an API
  key, set `{"security": {"auth": {"selectedType": "gemini-api-key"}}}` in `~/.gemini/settings.json`.
- Permissions differ by CLI. `sc new --agent codex` defaults to workspace-write; `--auto` uses danger-full-access.
  `sc run codex` defaults to read-only; `--auto` uses workspace-write. `sc run gemini` defaults to plan mode and
  `--auto` uses yolo mode. `sc new --agent gemini` leaves the default approval mode to Gemini; `--auto` uses yolo.
  For Claude and Antigravity, `--auto` skips permission prompts.
- Detached jobs require a compatible, running spawner. An older spawner can reject run requests.
- Prompts, raw output, errors, and results are stored under `~/.local/share/wk-spawn/runs/`.
  Local storage does not prevent the vendor CLI from sending task data to its service.

## License

[MIT](LICENSE). Copyright (c) 2026 astx-jp.

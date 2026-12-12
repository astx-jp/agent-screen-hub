# Agent Screen Hub command reference

For agents running `sc` and people configuring or operating it from the shell.

[User guide](guide.md) · [Overview](../README.md) · [日本語](commands.ja.md)

## Installation

The current target is **macOS**, with GNU screen, Python 3.11 or later, and the CLIs you intend to use installed
and authenticated. The supported agent names are `claude`, `codex`, `agy` (Antigravity CLI), and `gemini` (Gemini CLI).

Choose `agy` for a personal Google login with free access or a Google AI Pro or Ultra plan.
Choose `gemini` for a paid Gemini API key. Gemini CLI also supports organizational Code Assist licenses and Vertex AI.
See the [Gemini CLI README](https://github.com/google-gemini/gemini-cli).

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
Ensure the Claude Code session that calls `sc` also has this PATH. Keep the clone in place: the links point into it.

- `./install.sh` copies missing configuration examples to `~/.config/sc/`,
  and generates review copies of launchd plists in `~/.config/sc/launchagents/`. It does not register a background job.
  Existing configuration is preserved.
- `./install.sh --link` links the shipped commands into `~/.local/bin/`. Existing entries are backed up as `.orig`;
  if that backup already exists, the installer refuses to replace the entry. Check its output.
- No project registration is needed for `sc run --dir .`. `~/.config/sc/projects.conf` is for named project shortcuts.
  If Claude is installed outside `~/.local/bin/claude`, set `export WK_CLAUDE_BIN="/absolute/path/to/claude"`
  in `~/.config/sc/sc.conf`.

Not needed when you wait for `sc run` to finish in the terminal, **required for `sc run --detach`**.
From the cloned repository, enable the spawner:

```sh
./install.sh --load-agent
```

`--load-agent` writes the spawner plist to `~/Library/LaunchAgents/` and registers it with launchd for your logged-in
user, without sudo. The spawner handles detached job requests; it does not enable Claude Remote Control.
An already running job is left alone.

#### CLI paths for background jobs

The spawner uses a fixed PATH (`~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`),
so CLIs installed through nvm or similar tools may be available in your terminal but unavailable to `--detach`.
Set absolute paths in `~/.config/sc/sc.conf`, for example:

```sh
export WK_CLAUDE_BIN="/absolute/path/to/claude"
export WK_CODEX_BIN="/absolute/path/to/codex"
export WK_AGY_BIN="/absolute/path/to/agy"
export WK_GEMINI_BIN="/absolute/path/to/gemini"
```

Set the paths for the CLIs you use. All four variables also select the executables for direct runs.

For an npm CLI whose script uses `#!/usr/bin/env node`, the Node runtime must also be available to the spawner.
If Node is outside its PATH, create an executable wrapper and point `WK_GEMINI_BIN` at it (adjust both paths):

```sh
#!/bin/sh
exec /absolute/path/to/node /absolute/path/to/gemini "$@"
```

Save the wrapper, make it executable with `chmod +x`, and set `WK_GEMINI_BIN` to its absolute path.

### Homebrew

Once the `astx-jp/homebrew-tap` repository is published, add and trust the tap before installing its formula.

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

`sc setup` renders plists in `~/.config/sc/launchagents` for review. Only `sc setup --load-agent` places
the spawner in `~/Library/LaunchAgents` and registers it. See [the release guide](release-packaging.md).

### Python for named Codex sessions

Named Codex sessions require `websockets >= 12`. Create a virtual environment with Python 3.11 or later.
For the Homebrew installation, use `"$(brew --prefix python@3.13)/bin/python3.13"` in place of `python3` below.

```sh
python3 -m venv "$HOME/.local/share/sc/venv"
"$HOME/.local/share/sc/venv/bin/python" -m pip install 'websockets>=12'
```

Set `export WK_PYTHON3="$HOME/.local/share/sc/venv/bin/python"` in the configuration file you use
(`~/.config/sc/sc.conf` by default).
If you start sessions with the `sc-req` client, run `source "$HOME/.local/share/sc/venv/bin/activate"` in its
calling shell so it finds the same environment's `python3` on PATH.

## Run a task with sc run and sc result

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
`sc run` parses its response as JSON but does not validate it against the schema.

### Account selection and exit codes

Completed runs can report `ok`, `error`, `timeout`, `limit`, or `interrupted`.
`sc run` uses the same account as the caller by inheriting `CLAUDE_CONFIG_DIR` and `CODEX_HOME`. With `--detach`,
it uses the default account. It has no account-selection option and does not use the account setting in `projects.conf`.

`sc run` exits with 0 on success, 1 on failure or interruption, 3 on an admission limit, or 124 on timeout.
`sc result` exits with 0 only when every requested result is `ok`; otherwise it exits with 1, including while jobs run.

### Check a direct run

From the project directory, this check uses Codex and waits up to two minutes. For Claude Code, use `sc run claude`.

```sh
sc run codex --dir . --timeout 120 - <<'TASK'
Reply with "sc is ready". Do not edit any files.
TASK
```

A successful run returns `status: "ok"` and the answer in `result`. This check runs without a spawner.

### Collect parallel reviews

Create `tasks/code-review.txt` and `tasks/docs-review.txt` with the review instructions first.
Each command below returns a run ID immediately; the spawner executes the jobs independently.
A running spawner with support for `sc run` is required for `--detach`.

```sh
codex_id=$(sc run codex --dir . --prompt-file tasks/code-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
agy_id=$(sc run agy --dir . --prompt-file tasks/docs-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
sc result "$codex_id" "$agy_id" --wait 300
```

`sc result` prints a JSON array. An unfinished job has `status: "running"`; call it again to collect the result later.
Submission (`queued`) and a successful spawner launch do not mean the task has finished.
The caller decides how to combine the answers; each conversation stays with its vendor.

## Multiple accounts

If your usual Claude Code login uses `~/.claude`, you can keep it there and use a separate directory for your
own work account. `--config-dir` and the fourth field of `projects.conf` also select the Codex
configuration. The directory selects that account's settings and session history. The project directory
still determines which files you work on. See the [usage notes](../README.md#usage-notes) before connecting at work.

1. In your terminal, create the work configuration directory and sign in with the official Claude CLI.
   Select your work account in the browser, then check the account shown by `auth status`.

   ```sh
   WORK_CLAUDE_CONFIG_DIR="$HOME/.claude-work"
   mkdir -p "$WORK_CLAUDE_CONFIG_DIR"
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth login --claudeai
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth status
   ```

2. From the work project, start a named Claude session with that configuration. The final `.` selects the project.

   ```sh
   sc new db-check-1 --config-dir "$WORK_CLAUDE_CONFIG_DIR" .
   ```

3. To reuse the configuration by name, add a line to `~/.config/sc/projects.conf`. Replace both absolute paths with
   yours. The fourth field selects the Claude configuration directory. When it is set, the optional fifth field
   checks each directory name in the launch path against comma-separated shell patterns. At least one name must
   match. In this example, one directory must be named `work-db`.

   ```text
   work-db|/path/to/work-db|claude|/path/to/.claude-work|work-db
   ```

   Run `sc new work-db` to use that entry. For your usual account, launch with a name that has no configuration
   directory mapped and omit `--config-dir`.

For Codex, sign in separately with `CODEX_HOME` set to the desired directory, then use
`sc new NAME --agent codex --config-dir DIRECTORY PROJECT`. The same directory is used when resuming the session.

Gemini CLI and `agy` reject an explicit `--config-dir`. When the fourth field of `projects.conf` specifies a
configuration directory, they warn, ignore it, and use the default account. On restart or resume, they warn about
the setting and use the account used at launch. Gemini CLI keeps a saved API key in a fixed Keychain item, so a
separate directory does not switch accounts. `agy` has no documented way to change where it stores credentials.

For Claude and Codex, if a nonempty `projects.conf` configuration directory differs from the launch record when
restarting or resuming, sc warns and uses the recorded account.

## Cloud sessions

Cloud sessions use the default Claude CLI login. `sc cloud` has no `--config-dir` option.

From a repository whose `origin` is on GitHub, push the branch you want Claude Code to test. The cloud VM starts
from the pushed code. Uncommitted changes on your Mac stay local.

```sh
sc cloud new test-1 'Run the tests and report any failing cases.'
sc cloud ls
sc cloud send test-1 'Rerun each failing case on its own.'
```

`sc cloud ls` lists the names and URLs recorded on this Mac. Use the name for follow-up messages. To continue
locally, run `sc cloud pull test-1`. It creates a dedicated Git worktree beside the original repository and starts
a named local Claude session there to resume the conversation. To bring back code changes as well, ask the cloud
session to push its working branch before pulling.
The transfer is one-way. Work you do in the local session does not sync back to the cloud session.

## Continue a named session

For this Codex example, first [set up Python for named sessions](#python-for-named-codex-sessions).
Then create a named session and send follow-up instructions.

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
For a running screen session, `sc rename OLD NEW` moves its screen name and local records and sends
Claude Code `/rename NEW`. The running process keeps its original environment. Restart the session under
`NEW` to update its status reporting.

`sc status` observes session state. An idle state or an elapsed `sc cmd --wait` is not proof that a task succeeded;
check the response and deliverable. Use `sc run` / `sc result` when you need a completion result in JSON.

For a named Claude Code session, use `sc url NAME` to get its Remote Control link when available.
Return the link and session name to the person who requested the work.

## Schedule from your existing app

Use **Claude Desktop scheduled tasks** or **Codex app Automations** to call `sc run`.
The apps manage the schedule. Agent Screen Hub has no built-in scheduler.

For example, create a task in the app with the project as its working directory and an instruction like this:

> Run `sc run codex --dir . --prompt-file tasks/code-review.txt --timeout 300`.
> Read the JSON result, check its status, and summarize the findings with file locations. Do not edit files.

The app must be able to run `sc` and the vendor CLI and access the project, credentials, and local job records.

## Optional Remote Control features

### Archive finished sessions

To archive a session manually, open [Claude Code on the web](https://claude.ai/code) and choose **⋯ → Archive**
beside the session in the sidebar. To preview local candidates, run `sc rc-archive`. This reads local records only.

Automatic archiving is off by default. To enable it, run `export WK_RC_ARCHIVE=1` in the shell that runs `sc`.
With this setting, `sc kill` and `sc archive --apply` also archive eligible Remote Control sessions.
If archiving fails, both commands still finish with the same result. `sc kill` waits up to 25 seconds for it.
It also enables two commands that use your Claude Code OAuth access token from the macOS Keychain to call
the Claude service API directly.

- `sc rc-archive --check-remote` checks the candidates' remote status without changing it.
- `sc rc-archive --apply` archives eligible sessions.

For scheduled archiving, register the stale-sweep LaunchAgent separately. It runs `sc stale --probe --apply`
when loaded and every 15 minutes. With `WK_RC_ARCHIVE=1` it also runs `sc rc-archive --apply`.

1. Find the generated `com.<user>.sc-stale-sweep.plist` in `~/.config/sc/launchagents/`.
2. Create `~/Library/LaunchAgents/` and the log directory `~/.local/state/wk-stale-sweep/` with `mkdir -p`.
   If the plist is missing from `~/Library/LaunchAgents/`, copy it there under the same name. Edit the installed
   file. In its `EnvironmentVariables` dictionary, set `<key>WK_RC_ARCHIVE</key>` to `<string>1</string>`.
3. In a terminal on the logged-in Mac, set `plist` to the full path of the installed file. If the job is already
   registered, run `launchctl bootout "gui/$(id -u)" "$plist"`. Then run `launchctl bootstrap "gui/$(id -u)" "$plist"`.

## MCP server

`sc-mcp` gives MCP clients access to Agent Screen Hub sessions. It starts only when a client launches it or
you explicitly run or register it. Install `uv` and make it available on the launching process's `PATH`.
`sc-mcp` uses it to install its dependencies on first run. The source installer links `sc-mcp` with `--link`,
and Homebrew releases that include the server provide it on `PATH`.

| Tool | Operation | Changes session state |
| --- | --- | --- |
| `wk_guide` | Read the usage rules sent in the server's connection instructions | No |
| `wk_status` | `sc status --json` (`brief=false` includes all fields) | No |
| `wk_ls` | `sc ls` | No |
| `wk_capture` | `sc capture` (screen text) | No |
| `wk_cmd` | `sc cmd` (send text or a slash command) | Yes |
| `wk_select` | `sc select` (choose a numbered option) | Yes |
| `wk_new` | `sc-req` (start a named session with an optional initial `prompt`) | Yes |
| `wk_kill` | `sc kill` (graceful exit, with recovery via `sc restart`) | Yes |

### On the same Mac

For a client that supports stdio, configure the absolute path to `sc-mcp` as the command and `stdio` as its
only argument. Use this mode for a trusted local client. It requires no token and opens no network port.

For a client that uses Streamable HTTP, run the server and connect to `http://127.0.0.1:8765/mcp`.

```sh
sc-mcp init-token
sc-mcp serve
```

The token file defaults to `~/.config/sc/mcp-token`, or `mcp-token` in `WK_CONF_DIR` if set. Set
`WK_MCP_TOKEN_FILE` to use a different absolute path. `init-token` creates the file with mode `600`, preserves
an existing file, and leaves the value out of its output. Configure the client to send `Authorization: Bearer <token>`.

### Within your tailnet

Keep `sc-mcp` listening on loopback. Set `WK_MCP_ALLOWED_HOSTS` for the server to the HTTPS hostname
assigned to your Mac, using just the hostname. Run `tailscale serve 8765` on the Mac and connect to the HTTPS
address shown by Tailscale with `/mcp` appended. The MCP client still sends the Bearer token. [Tailscale Serve setup](https://tailscale.com/docs/features/tailscale-serve)

### Cloud clients outside your tailnet

For a trusted client such as Muse that needs a public endpoint and supports Bearer headers, use Tailscale Funnel
to forward HTTPS to the same loopback port. Set `WK_MCP_ALLOWED_HOSTS` for the server to the Funnel hostname.
Run `tailscale funnel 8765` and use the resulting HTTPS URL with `/mcp` appended. Anyone on the internet can
reach this endpoint. Use Funnel only while you need public access. [Tailscale Funnel setup](https://tailscale.com/docs/features/tailscale-funnel)

Store the token as a client secret. A token holder can read sessions and direct agents to act on your Mac under
your account. Session operations are logged to `~/.local/state/wk-mcp/audit.log` (mode `600` on creation).
The log includes metadata such as session names and directories, and records sent messages and prompts by
length. Rejected authentication attempts are counted and logged at most once every 60 seconds.

### Optional background HTTP server

Run `sc-mcp init-token`, then render the templates into a temporary directory with `./install.sh --render-only DIR`
from the source checkout. With Homebrew, run `bash "$hub_dir/install.sh" --render-only DIR` with
`hub_dir="$(brew --prefix agent-screen-hub)/libexec"` and `WK_INSTALL_BIN_DIR="$hub_dir/bin"` set for that command.

Review the generated `com.<user>.sc-mcp.plist`. Set `EnvironmentVariables.WK_MCP_TOKEN_FILE` to the absolute
token path if you use a custom location. Set `EnvironmentVariables.WK_MCP_ALLOWED_HOSTS` if you use an HTTPS
proxy. Make sure the plist's `PATH` includes `uv`. Copy the reviewed plist into `~/Library/LaunchAgents`,
then run `launchctl bootstrap "gui/$(id -u)" "$plist"` with `plist` set to the destination's absolute path.
If you already run this MCP service as a LaunchAgent, continue using that service. Run only one job per port.

Rejected inputs, failed commands, and timeouts are returned as MCP errors (`isError`). Calls to `wk_cmd`,
`wk_select`, and `wk_kill` for the same session run serially.

## Limits and local data

When `CODEX_SANDBOX` is present, `sc new`, `sc run`, and `sc-req` check whether the local state directory is writable.
If denied, run outside the caller's sandbox or configure `sandbox_workspace_write.writable_roots` in Codex.
This check does not verify screen or socket access.
`sc new --agent codex --auto` sets the sandbox for the new Codex session only.

- macOS only today. Linux is planned.
- Install and authenticate each vendor CLI separately. Agent Screen Hub requires no additional account.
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

## What Agent Screen Hub adds to Claude Code

Claude Code already supports [parallel delegation through subagents](https://code.claude.com/docs/en/sub-agents).
It can also call external CLIs through the shell, and the
[Codex plugin](https://github.com/openai/codex-plugin-cc) already supports reviews and delegation from Claude Code.

| Work | Claude Code alone | With Agent Screen Hub |
| --- | --- | --- |
| Use your own personal and work accounts | Select a Claude configuration directory at launch | [Save the account choice with a project name](#multiple-accounts) |
| Continue a cloud task on your Mac | Start a cloud session and resume it locally with Claude Code | [Send follow-ups by name and pull the session into a dedicated worktree](#cloud-sessions) |
| Run Claude tasks in parallel | Split the work inside the original session with subagents or Agent Teams | [Start an independent named session for each task. It stays running after the original session closes, and you can open it by name from the Claude apps](#continue-a-named-session) |
| Jobs for another vendor's CLI | Call that CLI and handle its output | `sc run` with a common JSON result for each supported CLI |
| Collect external CLI jobs later | Arrange job tracking and result storage | Run IDs and `sc result` for detached jobs |

For example, your existing Claude Code conversation can request independent code and documentation reviews,
read both results, and use them to revise its answer. You keep the conversation in the app you already use.
Any agent with permission to execute the local `sc` command can use the same interface, including Codex.
The app's shell access and sandbox permissions still apply.

## License

[MIT](../LICENSE). Copyright (c) 2026 astx-jp.
